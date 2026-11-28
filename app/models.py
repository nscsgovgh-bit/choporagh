from datetime import datetime, timezone

from . import db


def utcnow():
    """Naive UTC datetime (Accra is UTC+0, so this is also local time)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ---- order statuses -------------------------------------------------------
PENDING = "PENDING_PAYMENT"
AWAITING = "AWAITING_VERIFICATION"
PAID = "PAID"
PREPARING = "PREPARING"
OUT = "OUT_FOR_DELIVERY"
DELIVERED = "DELIVERED"
CANCELLED = "CANCELLED"
EXPIRED = "EXPIRED"

STATUS_LABELS = {
    PENDING: "Waiting for payment",
    AWAITING: "Payment being checked",
    PAID: "Paid - order confirmed",
    PREPARING: "Being prepared",
    OUT: "Out for delivery",
    DELIVERED: "Delivered",
    CANCELLED: "Cancelled",
    EXPIRED: "Expired (not paid)",
}
PAID_STATES = (PAID, PREPARING, OUT, DELIVERED)


class Setting(db.Model):
    key = db.Column(db.String(50), primary_key=True)
    value = db.Column(db.String(300), nullable=False, default="")


class MenuItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(80), nullable=False)
    description = db.Column(db.String(200), nullable=False, default="")
    category = db.Column(db.String(40), nullable=False, default="Meals")
    base_price = db.Column(db.Integer, nullable=False)  # pesewas (GH₵1 = 100)
    from_price = db.Column(db.Boolean, nullable=False, default=True)  # show "From GH₵.."
    image = db.Column(db.String(120))  # path inside /static
    available = db.Column(db.Boolean, nullable=False, default=True)
    sort = db.Column(db.Integer, nullable=False, default=100)
    options = db.relationship(
        "ItemOption", backref="item", cascade="all, delete-orphan", order_by="ItemOption.id"
    )


class ItemOption(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    item_id = db.Column(db.Integer, db.ForeignKey("menu_item.id"), nullable=False)
    label = db.Column(db.String(60), nullable=False)
    extra_price = db.Column(db.Integer, nullable=False, default=0)  # pesewas


class Order(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    ref = db.Column(db.String(12), unique=True, nullable=False, index=True)
    customer_name = db.Column(db.String(60), nullable=False)
    phone = db.Column(db.String(10), nullable=False, index=True)
    location = db.Column(db.String(200), nullable=False)
    landmark = db.Column(db.String(120), nullable=False, default="")
    lat = db.Column(db.Float)
    lng = db.Column(db.Float)
    note = db.Column(db.String(300), nullable=False, default="")
    subtotal = db.Column(db.Integer, nullable=False)
    delivery_fee = db.Column(db.Integer, nullable=False)
    total = db.Column(db.Integer, nullable=False)
    status = db.Column(db.String(30), nullable=False, default=PENDING, index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    pay_deadline = db.Column(db.DateTime, nullable=False)
    paid_at = db.Column(db.DateTime)
    ip = db.Column(db.String(45))
    items = db.relationship("OrderItem", backref="order", cascade="all, delete-orphan")
    payments = db.relationship(
        "Payment", backref="order", cascade="all, delete-orphan", order_by="Payment.id"
    )

    @property
    def status_label(self):
        return STATUS_LABELS.get(self.status, self.status)

    @property
    def latest_payment(self):
        return self.payments[-1] if self.payments else None


class OrderItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey("order.id"), nullable=False)
    item_name = db.Column(db.String(80), nullable=False)  # snapshot
    option_label = db.Column(db.String(60), nullable=False, default="")
    unit_price = db.Column(db.Integer, nullable=False)  # snapshot, pesewas
    qty = db.Column(db.Integer, nullable=False)

    @property
    def line_total(self):
        return self.unit_price * self.qty


class Payment(db.Model):
    """A MoMo transaction ID submitted by the customer for an order."""

    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey("order.id"), nullable=False)
    txn_id = db.Column(db.String(20), nullable=False)
    sender_phone = db.Column(db.String(10), nullable=False)
    status = db.Column(db.String(10), nullable=False, default="SUBMITTED")  # SUBMITTED/CONFIRMED/REJECTED
    submitted_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    reviewed_by = db.Column(db.String(40))
    reviewed_at = db.Column(db.DateTime)

    # One transaction ID can only back ONE live (non-rejected) payment.
    __table_args__ = (
        db.Index(
            "uq_payment_txn_live",
            "txn_id",
            unique=True,
            sqlite_where=db.text("status != 'REJECTED'"),
            postgresql_where=db.text("status != 'REJECTED'"),
        ),
    )


class AdminUser(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(40), unique=True, nullable=False)
    password_hash = db.Column(db.String(200), nullable=False)
    totp_secret = db.Column(db.String(40), nullable=False)
    last_totp_step = db.Column(db.BigInteger, nullable=False, default=0)
    failed_attempts = db.Column(db.Integer, nullable=False, default=0)
    locked_until = db.Column(db.DateTime)
    session_version = db.Column(db.Integer, nullable=False, default=1)
    is_active = db.Column(db.Boolean, nullable=False, default=True)


class AuditLog(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)
    who = db.Column(db.String(40), nullable=False)
    action = db.Column(db.String(60), nullable=False)
    detail = db.Column(db.String(300), nullable=False, default="")
    ip = db.Column(db.String(45))
