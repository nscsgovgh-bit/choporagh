import re
import secrets
from decimal import Decimal, InvalidOperation

from flask import g, request, session

from . import db
from .models import EXPIRED, PENDING, AuditLog, Order, Setting, utcnow

REF_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O/1/I/L confusion
PHONE_RE = re.compile(r"^0[235]\d{8}$")  # Ghana mobile: 02x / 03x / 05x
TXN_RE = re.compile(r"^[A-Z0-9]{6,20}$")

DEFAULT_SETTINGS = {
    "momo_number": "",          # MUST be set by admin before ordering opens
    "momo_name": "",            # name registered on the MoMo account
    "delivery_mode": "none",    # "none" = no delivery charge shown; "rider" = pay rider on arrival; "fixed" = fee added to MoMo
    "delivery_fee": "1000",     # pesewas, only used when delivery_mode == "fixed"
    "pay_window_min": "20",
    "shop_open": "1",
    "contact_phone": "0592954994",
}


def new_ref():
    return "CHP-" + "".join(secrets.choice(REF_ALPHABET) for _ in range(6))


def normalize_phone(raw):
    s = re.sub(r"[\s\-().]", "", raw or "")
    if s.startswith("+233"):
        s = "0" + s[4:]
    elif s.startswith("233") and len(s) == 12:
        s = "0" + s[3:]
    return s if PHONE_RE.match(s) else None


def pesewas(raw, max_cedis=5000):
    """'12.50' -> 1250.  Returns None when invalid."""
    try:
        d = Decimal((raw or "").strip().replace(",", ""))
    except InvalidOperation:
        return None
    if not d.is_finite() or d < 0 or d > max_cedis:
        return None
    return int((d * 100).quantize(Decimal("1")))


def cedis(p):
    return f"{(p or 0) / 100:,.2f}"


# ---- settings -------------------------------------------------------------
def all_settings():
    if "settings" not in g:
        rows = {s.key: s.value for s in Setting.query.all()}
        g.settings = {**DEFAULT_SETTINGS, **rows}
    return g.settings


def get_setting(key):
    return all_settings()[key]


def set_setting(key, value):
    row = db.session.get(Setting, key)
    if row:
        row.value = str(value)
    else:
        db.session.add(Setting(key=key, value=str(value)))
    g.pop("settings", None)


def shop_ready():
    """Customers can order only when the shop is open AND MoMo details are set."""
    s = all_settings()
    return (
        s["shop_open"] == "1"
        and normalize_phone(s["momo_number"]) is not None
        and bool(s["momo_name"].strip())
    )


# ---- orders ---------------------------------------------------------------
def expire_orders():
    n = Order.query.filter(Order.status == PENDING, Order.pay_deadline < utcnow()).update(
        {"status": EXPIRED}
    )
    if n:
        db.session.commit()


def client_ip():
    return (request.remote_addr or "")[:45]


def audit(who, action, detail=""):
    db.session.add(AuditLog(who=who, action=action[:60], detail=detail[:300], ip=client_ip()))
