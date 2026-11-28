import os
import re
import secrets
import time
from datetime import timedelta
from functools import wraps

import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, InvalidHashError
from flask import (Blueprint, abort, current_app, flash, g, jsonify, redirect,
                   render_template, request, session, url_for)
from PIL import Image, UnidentifiedImageError
from sqlalchemy import func

from . import db, limiter
from .models import (AWAITING, CANCELLED, DELIVERED, OUT, PAID, PAID_STATES,
                     PENDING, PREPARING, AdminUser, AuditLog, ItemOption,
                     MenuItem, Order, Payment, utcnow)
from .utils import (DEFAULT_SETTINGS, audit, expire_orders, normalize_phone,
                    pesewas, set_setting)

admin_bp = Blueprint("admin", __name__)
ph = PasswordHasher()
DUMMY_HASH = ph.hash("dummy-password-for-timing")

IDLE_SECONDS = 30 * 60        # auto-logout after 30 min idle
MAX_SESSION_SECONDS = 12 * 3600
MAX_FAILS = 5
LOCK_MINUTES = 15


@admin_bp.after_request
def _noindex(resp):
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    return resp


# ---- auth helpers --------------------------------------------------------------
def _clear_admin():
    for k in ("admin_id", "admin_sv", "admin_seen", "admin_since"):
        session.pop(k, None)


def current_admin():
    uid = session.get("admin_id")
    if not uid:
        return None
    now = time.time()
    if now - session.get("admin_seen", 0) > IDLE_SECONDS or now - session.get("admin_since", 0) > MAX_SESSION_SECONDS:
        _clear_admin()
        return None
    user = db.session.get(AdminUser, uid)
    if not user or not user.is_active or user.session_version != session.get("admin_sv"):
        _clear_admin()
        return None
    session["admin_seen"] = now
    return user


def admin_required(view):
    @wraps(view)
    def wrapped(*a, **kw):
        user = current_admin()
        if not user:
            return redirect(url_for("admin.login"))
        g.admin = user
        expire_orders()
        return view(*a, **kw)

    return wrapped


def totp_step_if_valid(user, code):
    """Return the matched 30-second step, or None. Rejects replayed codes."""
    if not re.fullmatch(r"\d{6}", code or ""):
        return None
    totp = pyotp.TOTP(user.totp_secret)
    now = int(time.time())
    for step in (now // 30 - 1, now // 30, now // 30 + 1):
        if secrets.compare_digest(totp.at(step * 30), code) and step > user.last_totp_step:
            return step
    return None


@admin_bp.route("/login", methods=["GET", "POST"])
@limiter.limit("10 per 15 minutes", methods=["POST"])
def login():
    if request.method == "POST":
        username = (request.form.get("username") or "").strip().lower()[:40]
        password = request.form.get("password") or ""
        code = (request.form.get("code") or "").strip().replace(" ", "")
        user = AdminUser.query.filter_by(username=username).first()
        generic = "Wrong username, password or code."
        now = utcnow()

        if user and user.locked_until and user.locked_until > now:
            flash("Too many failed attempts. Try again in a few minutes.", "error")
            return render_template("admin/login.html"), 429

        pw_ok = False
        try:
            ph.verify(user.password_hash if user else DUMMY_HASH, password)
            pw_ok = user is not None
        except (VerifyMismatchError, InvalidHashError):
            pw_ok = False
        step = totp_step_if_valid(user, code) if user else None

        if user and pw_ok and step:
            user.failed_attempts = 0
            user.locked_until = None
            user.last_totp_step = step
            if ph.check_needs_rehash(user.password_hash):
                user.password_hash = ph.hash(password)
            audit(user.username, "login")
            db.session.commit()
            session.clear()  # new session on login (prevents fixation)
            session.update(admin_id=user.id, admin_sv=user.session_version,
                           admin_seen=time.time(), admin_since=time.time())
            return redirect(url_for("admin.board"))

        if user:
            user.failed_attempts += 1
            if user.failed_attempts >= MAX_FAILS:
                user.locked_until = now + timedelta(minutes=LOCK_MINUTES)
                user.failed_attempts = 0
                audit(user.username, "account_locked")
            else:
                audit(user.username, "login_failed")
            db.session.commit()
        flash(generic, "error")
        return render_template("admin/login.html"), 401
    return render_template("admin/login.html")


@admin_bp.post("/logout")
@admin_required
def logout():
    g.admin.session_version += 1  # kills any copy of this session cookie
    audit(g.admin.username, "logout")
    db.session.commit()
    session.clear()
    return redirect(url_for("admin.login"))


# ---- orders ----------------------------------------------------------------------
SECTIONS = [
    ("Check payment", AWAITING, "pay"),
    ("Paid - start cooking", PAID, "paid"),
    ("Preparing", PREPARING, "prep"),
    ("Out for delivery", OUT, "out"),
    ("Waiting for customer to pay", PENDING, "wait"),
]

# action -> (allowed current statuses, new status)
TRANSITIONS = {
    "confirm": ({AWAITING}, PAID),
    "reject": ({AWAITING}, PENDING),
    "prepare": ({PAID}, PREPARING),
    "dispatch": ({PREPARING}, OUT),
    "deliver": ({OUT}, DELIVERED),
    "cancel": ({PENDING, AWAITING, PAID, PREPARING}, CANCELLED),
}


def _counts():
    rows = dict(db.session.query(Order.status, func.count()).group_by(Order.status).all())
    return {"awaiting": rows.get(AWAITING, 0), "paid": rows.get(PAID, 0)}


@admin_bp.route("/")
@admin_required
def board():
    sections = []
    for title, status, css in SECTIONS:
        orders = Order.query.filter_by(status=status).order_by(Order.created_at).all()
        sections.append((title, css, orders))
    return render_template("admin/board.html", sections=sections, counts=_counts())


@admin_bp.route("/api/counts")
@admin_required
def api_counts():
    return jsonify(_counts())


@admin_bp.route("/history")
@admin_required
def history():
    page = max(1, request.args.get("page", 1, type=int))
    q = Order.query.filter(Order.status.notin_([AWAITING, PAID, PREPARING, OUT, PENDING]))
    total = q.count()
    orders = q.order_by(Order.created_at.desc()).offset((page - 1) * 30).limit(30).all()
    return render_template("admin/history.html", orders=orders, page=page, pages=(total + 29) // 30)


@admin_bp.route("/order/<ref>")
@admin_required
def order(ref):
    o = Order.query.filter_by(ref=ref).first_or_404()
    return render_template("admin/order.html", o=o)


@admin_bp.post("/order/<ref>/action")
@admin_required
def order_action(ref):
    o = Order.query.filter_by(ref=ref).first_or_404()
    action = request.form.get("action", "")
    if action not in TRANSITIONS:
        abort(400)
    allowed, new_status = TRANSITIONS[action]
    if o.status not in allowed:
        flash("That order has already changed. Refresh and check again.", "error")
        return redirect(url_for("admin.order", ref=ref))

    pay = o.latest_payment
    if action == "confirm":
        if request.form.get("seen_sms") != "1":
            flash("Tick the box to confirm you saw this payment in your MoMo SMS/statement.", "error")
            return redirect(url_for("admin.order", ref=ref))
        pay.status, pay.reviewed_by, pay.reviewed_at = "CONFIRMED", g.admin.username, utcnow()
        o.paid_at = utcnow()
    elif action == "reject":
        pay.status, pay.reviewed_by, pay.reviewed_at = "REJECTED", g.admin.username, utcnow()
        o.pay_deadline = utcnow() + timedelta(minutes=15)  # let customer retry
    elif action == "cancel" and pay and pay.status == "SUBMITTED":
        pay.status, pay.reviewed_by, pay.reviewed_at = "REJECTED", g.admin.username, utcnow()
    o.status = new_status
    audit(g.admin.username, f"order_{action}", f"{o.ref} total={o.total} txn={pay.txn_id if pay else '-'}")
    db.session.commit()
    flash(f"{o.ref}: {action} done.", "ok")
    return redirect(url_for("admin.board"))


@admin_bp.post("/order/<ref>/rider-fee")
@admin_required
def rider_fee(ref):
    """Set (or clear) the delivery fee the customer pays the rider for this order."""
    o = Order.query.filter_by(ref=ref).first_or_404()
    raw = (request.form.get("fee") or "").strip()
    if request.form.get("clear") == "1" or raw == "":
        o.rider_fee = None
        msg = "Delivery fee removed."
    else:
        fee = pesewas(raw, max_cedis=500)
        if fee is None:
            flash("Enter a valid amount, e.g. 15 or 20.50.", "error")
            return redirect(url_for("admin.order", ref=ref))
        o.rider_fee = fee
        msg = "Delivery fee saved - the customer can see it on their order page."
    audit(g.admin.username, "rider_fee", f"{o.ref} fee={o.rider_fee}")
    db.session.commit()
    flash(msg, "ok")
    return redirect(url_for("admin.order", ref=ref))


# ---- menu ----------------------------------------------------------------------
@admin_bp.route("/menu")
@admin_required
def menu():
    items = MenuItem.query.order_by(MenuItem.sort, MenuItem.id).all()
    return render_template("admin/menu.html", items=items)


def save_image(file):
    """Validate + re-encode an uploaded photo so only a clean JPEG ever hits disk."""
    try:
        img = Image.open(file.stream)
        img.verify()
        file.stream.seek(0)
        img = Image.open(file.stream)
        if img.format not in ("JPEG", "PNG", "WEBP") or img.width * img.height > 25_000_000:
            return None
        img = img.convert("RGB")
        img.thumbnail((900, 900))
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, ValueError):
        return None
    name = secrets.token_hex(16) + ".jpg"
    img.save(os.path.join(current_app.config["UPLOAD_DIR"], name), "JPEG", quality=84, optimize=True)
    return "uploads/" + name


def delete_image(path):
    if path and re.fullmatch(r"uploads/[a-f0-9]{32}\.jpg", path):
        try:
            os.remove(os.path.join(current_app.config["UPLOAD_DIR"], os.path.basename(path)))
        except OSError:
            pass


def _fill_item(item):
    name = (request.form.get("name") or "").strip()
    price = pesewas(request.form.get("price"))
    if not 2 <= len(name) <= 80 or price is None:
        flash("Enter a name and a valid price (e.g. 50 or 62.50).", "error")
        return False
    item.name = name
    item.description = (request.form.get("description") or "").strip()[:200]
    item.category = (request.form.get("category") or "Meals").strip()[:40] or "Meals"
    item.base_price = price
    item.from_price = request.form.get("from_price") == "1"
    item.available = request.form.get("available") == "1"
    item.sort = request.form.get("sort", 100, type=int)
    f = request.files.get("image")
    if f and f.filename:
        new = save_image(f)
        if not new:
            flash("That photo could not be used. Upload a JPG, PNG or WEBP image.", "error")
            return False
        delete_image(item.image)
        item.image = new
    return True


@admin_bp.route("/menu/new", methods=["GET", "POST"])
@admin_required
def menu_new():
    item = MenuItem(base_price=0)
    if request.method == "POST":
        if _fill_item(item):
            db.session.add(item)
            audit(g.admin.username, "menu_add", item.name)
            db.session.commit()
            flash("Item added. Now add its options (if any).", "ok")
            return redirect(url_for("admin.menu_edit", item_id=item.id))
    return render_template("admin/menu_form.html", item=item, is_new=True)


@admin_bp.route("/menu/<int:item_id>", methods=["GET", "POST"])
@admin_required
def menu_edit(item_id):
    item = db.get_or_404(MenuItem, item_id)
    if request.method == "POST" and _fill_item(item):
        audit(g.admin.username, "menu_edit", f"{item.name} {item.base_price}")
        db.session.commit()
        flash("Saved.", "ok")
        return redirect(url_for("admin.menu_edit", item_id=item.id))
    return render_template("admin/menu_form.html", item=item, is_new=False)


@admin_bp.post("/menu/<int:item_id>/toggle")
@admin_required
def menu_toggle(item_id):
    item = db.get_or_404(MenuItem, item_id)
    item.available = not item.available
    audit(g.admin.username, "menu_toggle", f"{item.name} available={item.available}")
    db.session.commit()
    return redirect(url_for("admin.menu"))


@admin_bp.post("/menu/<int:item_id>/delete")
@admin_required
def menu_delete(item_id):
    item = db.get_or_404(MenuItem, item_id)
    delete_image(item.image)
    audit(g.admin.username, "menu_delete", item.name)
    db.session.delete(item)
    db.session.commit()
    flash("Item deleted.", "ok")
    return redirect(url_for("admin.menu"))


@admin_bp.post("/menu/<int:item_id>/options")
@admin_required
def option_add(item_id):
    item = db.get_or_404(MenuItem, item_id)
    label = (request.form.get("label") or "").strip()
    extra = pesewas(request.form.get("extra") or "0", max_cedis=1000)
    if not 1 <= len(label) <= 60 or extra is None or len(item.options) >= 20:
        flash("Enter an option name and a valid extra price (0 if none).", "error")
    else:
        item.options.append(ItemOption(label=label, extra_price=extra))
        audit(g.admin.username, "option_add", f"{item.name}: {label} +{extra}")
        db.session.commit()
    return redirect(url_for("admin.menu_edit", item_id=item.id))


@admin_bp.post("/menu/<int:item_id>/options/<int:opt_id>/delete")
@admin_required
def option_delete(item_id, opt_id):
    opt = ItemOption.query.filter_by(id=opt_id, item_id=item_id).first_or_404()
    audit(g.admin.username, "option_delete", f"{opt.item.name}: {opt.label}")
    db.session.delete(opt)
    db.session.commit()
    return redirect(url_for("admin.menu_edit", item_id=item_id))


# ---- settings / report / audit ---------------------------------------------------------
@admin_bp.route("/settings", methods=["GET", "POST"])
@admin_required
def settings():
    if request.method == "POST":
        number = normalize_phone(request.form.get("momo_number", ""))
        name = (request.form.get("momo_name") or "").strip()
        fee = pesewas(request.form.get("delivery_fee") or "0", max_cedis=500)
        mode = request.form.get("delivery_mode")
        mode = mode if mode in ("none", "rider", "fixed") else "none"
        window = request.form.get("pay_window_min", type=int)
        contact = normalize_phone(request.form.get("contact_phone", ""))
        if not number or not 2 <= len(name) <= 60 or fee is None or not window or not 5 <= window <= 120 or not contact:
            flash("Check the form: valid MoMo number, name, delivery fee, minutes (5-120) and contact phone.", "error")
        else:
            set_setting("momo_number", number)
            set_setting("momo_name", name)
            set_setting("delivery_fee", fee)
            set_setting("delivery_mode", mode)
            set_setting("pay_window_min", window)
            set_setting("contact_phone", contact)
            set_setting("shop_open", "1" if request.form.get("shop_open") == "1" else "0")
            audit(g.admin.username, "settings", f"momo={number} name={name} mode={mode} fee={fee}")
            db.session.commit()
            flash("Settings saved.", "ok")
            return redirect(url_for("admin.settings"))
    return render_template("admin/settings.html")


@admin_bp.route("/report")
@admin_required
def report():
    since = utcnow() - timedelta(days=14)
    rows = (
        db.session.query(func.date(Order.paid_at), func.count(), func.sum(Order.total))
        .filter(Order.status.in_(PAID_STATES), Order.paid_at >= since)
        .group_by(func.date(Order.paid_at))
        .order_by(func.date(Order.paid_at).desc())
        .all()
    )
    return render_template("admin/report.html", rows=rows)


@admin_bp.route("/audit")
@admin_required
def audit_log():
    logs = AuditLog.query.order_by(AuditLog.id.desc()).limit(200).all()
    return render_template("admin/audit.html", logs=logs)
