import hmac
import re
from datetime import timedelta

from flask import (Blueprint, abort, current_app, flash, jsonify, redirect,
                   render_template, request, send_from_directory, session, url_for)
from sqlalchemy.exc import IntegrityError

from . import db, limiter
from .models import (AWAITING, EXPIRED, PENDING, MenuItem, Order, OrderItem,
                     Payment, utcnow)
from .utils import (TXN_RE, client_ip, expire_orders, get_setting, new_ref,
                    normalize_phone, shop_ready)

shop_bp = Blueprint("shop", __name__)

MAX_QTY = 20
MAX_LINES = 20


# ---- cart (kept in the signed session cookie; only IDs + qty, never prices) --
def cart_lines():
    cart = session.get("cart", [])
    ids = {c["i"] for c in cart}
    items = {}
    if ids:
        items = {
            i.id: i
            for i in MenuItem.query.filter(MenuItem.id.in_(ids), MenuItem.available.is_(True))
        }
    lines = []
    for idx, c in enumerate(cart):
        item = items.get(c["i"])
        if not item:
            continue
        opt = None
        if c["o"]:
            opt = next((o for o in item.options if o.id == c["o"]), None)
            if not opt:
                continue
        unit = item.base_price + (opt.extra_price if opt else 0)
        lines.append({"idx": idx, "item": item, "option": opt, "qty": c["q"],
                      "unit": unit, "total": unit * c["q"]})
    return lines, sum(l["total"] for l in lines)


def delivery_fee():
    return 0


def my_order(ref):
    """Order is only reachable by the browser that created it / proved its phone."""
    if ref not in session.get("orders", []):
        abort(404)
    order = Order.query.filter_by(ref=ref).first_or_404()
    return order


# ---- menu -------------------------------------------------------------------
@shop_bp.route("/")
def menu():
    items = MenuItem.query.order_by(MenuItem.sort, MenuItem.id).all()
    groups = {}
    for it in items:
        groups.setdefault(it.category, []).append(it)
    return render_template("menu.html", groups=groups)


@shop_bp.post("/cart/add")
@limiter.limit("60 per minute")
def cart_add():
    item = db.session.get(MenuItem, request.form.get("item_id", type=int) or 0)
    if not item or not item.available:
        flash("Sorry, that item is not available right now.", "error")
        return redirect(url_for("shop.menu"))
    opt_id = request.form.get("option_id", type=int) or 0
    if item.options:
        if opt_id not in {o.id for o in item.options}:
            flash(f"Please choose an option for {item.name}.", "error")
            return redirect(url_for("shop.menu") + f"#item-{item.id}")
    else:
        opt_id = 0
    qty = max(1, min(MAX_QTY, request.form.get("qty", 1, type=int) or 1))

    cart = session.get("cart", [])
    for c in cart:
        if c["i"] == item.id and c["o"] == opt_id:
            c["q"] = min(MAX_QTY, c["q"] + qty)
            break
    else:
        if len(cart) >= MAX_LINES:
            flash("Your cart is full. Please check out first.", "error")
            return redirect(url_for("shop.cart"))
        cart.append({"i": item.id, "o": opt_id, "q": qty})
    session["cart"] = cart
    session.permanent = True
    flash(f"Added {item.name} to your cart.", "ok")
    return redirect(url_for("shop.menu") + f"#item-{item.id}")


@shop_bp.route("/cart")
def cart():
    lines, subtotal = cart_lines()
    return render_template("cart.html", lines=lines, subtotal=subtotal, fee=delivery_fee())


@shop_bp.post("/cart/update")
@limiter.limit("60 per minute")
def cart_update():
    idx = request.form.get("idx", type=int)
    qty = request.form.get("qty", type=int)
    cart = session.get("cart", [])
    if idx is not None and 0 <= idx < len(cart) and qty is not None:
        if qty <= 0:
            cart.pop(idx)
        else:
            cart[idx]["q"] = min(MAX_QTY, qty)
        session["cart"] = cart
    return redirect(url_for("shop.cart"))


# ---- checkout ---------------------------------------------------------------
@shop_bp.route("/checkout", methods=["GET", "POST"])
@limiter.limit("10 per hour", methods=["POST"])
def checkout():
    lines, subtotal = cart_lines()
    if not lines:
        flash("Your cart is empty.", "error")
        return redirect(url_for("shop.menu"))
    fee = delivery_fee()
    form = {k: (request.form.get(k) or "").strip() for k in
            ("name", "phone", "location", "landmark", "note", "lat", "lng")}
    if request.method == "POST":
        errors = []
        if request.form.get("website"):  # honeypot - real people never fill this
            abort(400)
        if not shop_ready():
            errors.append("Ordering is temporarily closed. Please try again later.")
        if not 2 <= len(form["name"]) <= 60:
            errors.append("Please enter your name (2-60 letters).")
        phone = normalize_phone(form["phone"])
        if not phone:
            errors.append("Enter a valid Ghana phone number, e.g. 0551234567.")
        if not 5 <= len(form["location"]) <= 200:
            errors.append("Enter your delivery location (area, street, house number).")
        if len(form["landmark"]) > 120 or len(form["note"]) > 300:
            errors.append("Landmark or note is too long.")
        lat = lng = None
        if form["lat"] and form["lng"]:
            try:
                lat, lng = float(form["lat"]), float(form["lng"])
                if not (-90 <= lat <= 90 and -180 <= lng <= 180):
                    raise ValueError
            except ValueError:
                lat = lng = None  # ignore bad GPS silently

        expire_orders()
        if phone and not errors:
            open_by_phone = Order.query.filter_by(phone=phone, status=PENDING).count()
            open_by_ip = Order.query.filter(
                Order.ip == client_ip(), Order.status == PENDING,
                Order.created_at > utcnow() - timedelta(hours=1)).count()
            if open_by_phone >= 2 or open_by_ip >= 5:
                errors.append("You already have unpaid orders. Please pay or wait for them to expire.")
        if errors:
            for e in errors:
                flash(e, "error")
            return render_template("checkout.html", lines=lines, subtotal=subtotal, fee=fee, form=form), 400

        window = int(get_setting("pay_window_min"))
        for _ in range(5):  # retry on the (very unlikely) ref collision
            order = Order(
                ref=new_ref(), customer_name=form["name"], phone=phone,
                location=form["location"], landmark=form["landmark"], note=form["note"],
                lat=lat, lng=lng, subtotal=subtotal, delivery_fee=fee, total=subtotal + fee,
                status=PENDING, pay_deadline=utcnow() + timedelta(minutes=window), ip=client_ip(),
            )
            order.items = [
                OrderItem(item_name=l["item"].name, option_label=l["option"].label if l["option"] else "",
                          unit_price=l["unit"], qty=l["qty"]) for l in lines]
            db.session.add(order)
            try:
                db.session.commit()
                break
            except IntegrityError:
                db.session.rollback()
        else:
            abort(500)
        session["cart"] = []
        session["orders"] = (session.get("orders", []) + [order.ref])[-5:]
        session.permanent = True
        return redirect(url_for("shop.pay", ref=order.ref))
    return render_template("checkout.html", lines=lines, subtotal=subtotal, fee=fee, form=form)


# ---- payment ----------------------------------------------------------------
@shop_bp.route("/pay/<ref>", methods=["GET", "POST"])
@limiter.limit("20 per hour", methods=["POST"])
def pay(ref):
    order = my_order(ref)
    expire_orders()
    db.session.refresh(order)
    late_ok = order.status == EXPIRED and order.created_at > utcnow() - timedelta(hours=6)
    if order.status not in (PENDING,) and not late_ok:
        return redirect(url_for("shop.order_status", ref=ref))
    if not shop_ready():
        abort(404)

    if request.method == "POST":
        txn = re.sub(r"\s", "", request.form.get("txn_id", "")).upper()
        sender = normalize_phone(request.form.get("sender_phone", ""))
        if not TXN_RE.match(txn):
            flash("Enter the Transaction ID from your MoMo confirmation SMS (letters/numbers, 6-20 characters).", "error")
        elif not sender:
            flash("Enter the MoMo number you paid from, e.g. 0551234567.", "error")
        else:
            pay_row = Payment(order_id=order.id, txn_id=txn, sender_phone=sender)
            order.status = AWAITING
            db.session.add(pay_row)
            try:
                db.session.commit()
                flash("Thank you! We are checking your payment. This page updates automatically.", "ok")
                return redirect(url_for("shop.order_status", ref=ref))
            except IntegrityError:
                db.session.rollback()
                flash("That Transaction ID has already been used. Check the ID in your MoMo SMS.", "error")
    return render_template("pay.html", order=order, late=late_ok)


# ---- status / tracking ----------------------------------------------------------
@shop_bp.route("/order/<ref>")
def order_status(ref):
    order = my_order(ref)
    expire_orders()
    db.session.refresh(order)
    return render_template("order_status.html", order=order)


@shop_bp.route("/track", methods=["GET", "POST"])
@limiter.limit("10 per 10 minutes", methods=["POST"])
def track():
    if request.method == "POST":
        ref = (request.form.get("ref") or "").strip().upper()
        phone = normalize_phone(request.form.get("phone", "")) or ""
        order = Order.query.filter_by(ref=ref).first() if re.fullmatch(r"CHP-[A-Z0-9]{6}", ref) else None
        if order and phone and hmac.compare_digest(order.phone, phone):
            session["orders"] = list(dict.fromkeys(session.get("orders", []) + [order.ref]))[-5:]
            session.permanent = True
            return redirect(url_for("shop.order_status", ref=order.ref))
        flash("We couldn't find an order with that reference and phone number.", "error")
    return render_template("track.html")

# ---- PWA ----
@shop_bp.route("/manifest.webmanifest")
def manifest():
    resp = jsonify({
        "name": "Chopora - Good Food. Great Mood.",
        "short_name": "Chopora",
        "start_url": "/",
        "scope": "/",
        "display": "standalone",
        "background_color": "#fff8ec",
        "theme_color": "#9a0c0c",
        "icons": [
            {"src": "/static/icons/icon-192.png", "sizes": "192x192", "type": "image/png"},
            {"src": "/static/icons/icon-512.png", "sizes": "512x512", "type": "image/png"},
            {"src": "/static/icons/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
    })
    resp.mimetype = "application/manifest+json"
    return resp


@shop_bp.route("/sw.js")
def service_worker():
    # must be served from "/" so it controls the whole site
    resp = send_from_directory(current_app.static_folder, "sw.js", mimetype="application/javascript")
    resp.headers["Cache-Control"] = "no-cache"
    return resp


@shop_bp.route("/offline")
def offline():
    return render_template("offline.html")