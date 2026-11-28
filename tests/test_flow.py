import io
import os
import re

import pyotp
import pytest
from argon2 import PasswordHasher
from PIL import Image

from app import create_app, db
from app.models import (AWAITING, PAID, PENDING, AdminUser, MenuItem, Order,
                        Payment)
from app.utils import set_setting

PW = "Correct-Horse-Battery-9"


def make_app(tmp_path, csrf=False):
    os.environ.setdefault("SECRET_KEY", "x")
    app = create_app({
        "TESTING": True, "SECRET_KEY": "test-secret",
        "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path/'t.db'}",
        "WTF_CSRF_ENABLED": csrf, "RATELIMIT_ENABLED": False,
        "UPLOAD_DIR": str(tmp_path), "ADMIN_PATH": "staff-test",
    })
    with app.app_context():
        set_setting("momo_number", "0551234567")
        set_setting("momo_name", "Chopora Foods")
        db.session.add(AdminUser(username="boss", password_hash=PasswordHasher().hash(PW),
                                 totp_secret=pyotp.random_base32()))
        db.session.commit()
    return app


@pytest.fixture
def app(tmp_path):
    return make_app(tmp_path)


def secret(app):
    with app.app_context():
        return AdminUser.query.filter_by(username="boss").one().totp_secret


def admin_login(c, app, code=None, pw=PW):
    return c.post("/staff-test/login", data={
        "username": "boss", "password": pw, "code": code or pyotp.TOTP(secret(app)).now()})


def order_one(c, item_name="Jollof Rice", phone="0551112222", **extra):
    with c.application.app_context():
        item = MenuItem.query.filter_by(name=item_name).one()
        item_id = item.id
        opt = item.options[0].id if item.options else ""
    c.post("/cart/add", data={"item_id": item_id, "option_id": opt, "qty": 1})
    data = {"name": "Ama", "phone": phone, "location": "Ahodwo, Kumasi", "landmark": "near the junction"}
    data.update(extra)
    r = c.post("/checkout", data=data)
    return r


def ref_of(r):
    return re.search(r"/pay/(CHP-[A-Z0-9]{6})", r.headers["Location"]).group(1)


# ---------------------------------------------------------------- basics / headers
def test_menu_and_security_headers(app):
    r = app.test_client().get("/")
    assert r.status_code == 200 and b"Jollof Rice" in r.data and b"Fufu" in r.data
    assert "script-src 'self'" in r.headers["Content-Security-Policy"]
    assert "unsafe-inline" not in r.headers["Content-Security-Policy"]
    assert r.headers["X-Frame-Options"] == "DENY"
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert "geolocation" in r.headers["Permissions-Policy"]


def test_no_inline_styles_or_scripts_in_pages(app):
    c = app.test_client()
    for url in ("/", "/cart", "/track", "/staff-test/login"):
        html = c.get(url).get_data(as_text=True)
        assert 'style="' not in html and "<script>" not in html, url


def test_shop_blocked_until_momo_configured(tmp_path):
    app = make_app(tmp_path)
    with app.app_context():
        set_setting("momo_number", ""); db.session.commit()
    c = app.test_client()
    r = order_one(c)
    assert r.status_code == 400 and b"temporarily closed" in r.data


# ---------------------------------------------------------------- full order flow
def test_full_flow_and_server_side_pricing(app):
    c = app.test_client()
    r = order_one(c, price="1", total="1", subtotal="1")  # tampered fields must be ignored
    assert r.status_code == 302
    ref = ref_of(r)
    with app.app_context():
        o = Order.query.filter_by(ref=ref).one()
        assert o.total == 5000 + 1000 and o.status == PENDING

    page = c.get(f"/pay/{ref}").get_data(as_text=True)
    assert "0551234567" in page and "Chopora Foods" in page and "60.00" in page

    # bad txn id rejected, good one accepted
    assert b"Transaction ID" in c.post(f"/pay/{ref}", data={"txn_id": "!!", "sender_phone": "0551112222"}).data
    r = c.post(f"/pay/{ref}", data={"txn_id": "mp 2611 abc123", "sender_phone": "0551112222"})
    assert r.status_code == 302
    with app.app_context():
        assert Order.query.filter_by(ref=ref).one().status == AWAITING
        assert Payment.query.one().txn_id == "MP2611ABC123"

    # admin confirms (needs the checkbox) ...
    a = app.test_client()
    assert admin_login(a, app).status_code == 302
    a.post(f"/staff-test/order/{ref}/action", data={"action": "confirm"})
    with app.app_context():
        assert Order.query.filter_by(ref=ref).one().status == AWAITING  # not confirmed w/o tick
    a.post(f"/staff-test/order/{ref}/action", data={"action": "confirm", "seen_sms": "1"})
    with app.app_context():
        assert Order.query.filter_by(ref=ref).one().status == PAID
    for act in ("prepare", "dispatch", "deliver"):
        a.post(f"/staff-test/order/{ref}/action", data={"action": act})
    # cannot skip / repeat steps
    a.post(f"/staff-test/order/{ref}/action", data={"action": "confirm", "seen_sms": "1"})
    assert b"Delivered" in c.get(f"/order/{ref}").data


def test_duplicate_txn_id_rejected_across_orders(app):
    c1, c2 = app.test_client(), app.test_client()
    ref1 = ref_of(order_one(c1, phone="0551110001"))
    ref2 = ref_of(order_one(c2, phone="0551110002"))
    c1.post(f"/pay/{ref1}", data={"txn_id": "ABC123XYZ9", "sender_phone": "0551110001"})
    r = c2.post(f"/pay/{ref2}", data={"txn_id": "abc123xyz9", "sender_phone": "0551110002"})
    assert b"already been used" in r.data
    with app.app_context():
        assert Order.query.filter_by(ref=ref2).one().status == PENDING
        assert Payment.query.count() == 1


def test_rejected_payment_lets_customer_retry_same_id(app):
    c = app.test_client(); ref = ref_of(order_one(c))
    c.post(f"/pay/{ref}", data={"txn_id": "TYPO123456", "sender_phone": "0551112222"})
    a = app.test_client(); admin_login(a, app)
    a.post(f"/staff-test/order/{ref}/action", data={"action": "reject"})
    r = c.post(f"/pay/{ref}", data={"txn_id": "TYPO123456", "sender_phone": "0551112222"})
    assert r.status_code == 302


def test_fufu_requires_option_and_validation(app):
    c = app.test_client()
    with app.app_context():
        fid = MenuItem.query.filter_by(name="Fufu").one().id
    c.post("/cart/add", data={"item_id": fid, "qty": 1})
    assert b"Your cart is empty" in c.get("/cart").data  # option is required
    r = c.post("/cart/add", data={"item_id": fid, "option_id": 99999, "qty": 1})
    assert b"Your cart is empty" in c.get("/cart").data


def test_checkout_validation_and_honeypot(app):
    c = app.test_client()
    r = order_one(c, phone="12345")
    assert r.status_code == 400 and b"valid Ghana phone" in r.data
    assert c.post("/checkout", data={"name": "Bot", "phone": "0551112222", "location": "xxxxxx",
                                      "website": "http://spam"}).status_code == 400


def test_unpaid_order_cap_per_phone(app):
    c = app.test_client()
    codes = [order_one(c).status_code for _ in range(3)]
    assert codes == [302, 302, 400]


# ---------------------------------------------------------------- privacy / access
def test_orders_private_to_owner_and_tracking(app):
    c = app.test_client(); ref = ref_of(order_one(c))
    stranger = app.test_client()
    assert stranger.get(f"/order/{ref}").status_code == 404
    assert stranger.get(f"/pay/{ref}").status_code == 404
    assert b"couldn" in stranger.post("/track", data={"ref": ref, "phone": "0559999999"}).data
    assert stranger.post("/track", data={"ref": ref, "phone": "0551112222"}).status_code == 302
    assert stranger.get(f"/order/{ref}").status_code == 200


# ---------------------------------------------------------------- admin security
def test_admin_requires_login(app):
    c = app.test_client()
    for url in ("/staff-test/", "/staff-test/menu", "/staff-test/settings", "/staff-test/audit"):
        assert c.get(url).status_code == 302 and "login" in c.get(url).headers["Location"]
    assert c.post("/staff-test/order/CHP-AAAAAA/action", data={"action": "confirm"}).status_code == 302
    assert app.test_client().get("/admin/").status_code == 404  # real path is not /admin


def test_admin_needs_password_and_valid_totp_and_replay_blocked(app):
    c = app.test_client()
    assert admin_login(c, app, code="000000").status_code == 401
    assert admin_login(c, app, pw="wrong-password-123").status_code == 401
    code = pyotp.TOTP(secret(app)).now()
    assert admin_login(c, app, code=code).status_code == 302
    c.post("/staff-test/logout")
    assert admin_login(c, app, code=code).status_code == 401  # same code can't be replayed
    assert c.get("/staff-test/").status_code == 302


def test_admin_lockout_after_failures(app):
    c = app.test_client()
    for _ in range(5):
        admin_login(c, app, code="111111")
    r = admin_login(c, app)  # even correct credentials are now locked out
    assert r.status_code == 429


def test_logout_invalidates_stolen_cookie(app):
    c = app.test_client(); admin_login(c, app)
    c.get("/staff-test/")
    cookie = c.get_cookie("session").value
    c.post("/staff-test/logout")
    thief = app.test_client(); thief.set_cookie("session", cookie)
    assert thief.get("/staff-test/").status_code == 302


def test_csrf_enforced(tmp_path):
    app = make_app(tmp_path, csrf=True)
    c = app.test_client()
    assert c.post("/cart/add", data={"item_id": 1, "qty": 1}).status_code == 400
    assert c.post("/staff-test/login", data={}).status_code == 400


def test_upload_must_be_a_real_image_and_is_reencoded(app, tmp_path):
    a = app.test_client(); admin_login(a, app)
    base = {"name": "Test Dish", "price": "12.5", "category": "Rice", "available": "1"}
    bad = a.post("/staff-test/menu/new", data={**base, "image": (io.BytesIO(b"<?php evil ?>"), "x.jpg")},
                 content_type="multipart/form-data")
    assert b"could not be used" in bad.data
    buf = io.BytesIO(); Image.new("RGB", (50, 40), "red").save(buf, "PNG"); buf.seek(0)
    ok = a.post("/staff-test/menu/new", data={**base, "image": (buf, "pic.png")}, content_type="multipart/form-data")
    assert ok.status_code == 302
    with app.app_context():
        it = MenuItem.query.filter_by(name="Test Dish").one()
        assert it.base_price == 1250 and re.fullmatch(r"uploads/[a-f0-9]{32}\.jpg", it.image)
        assert os.path.exists(tmp_path / os.path.basename(it.image))


def test_xss_is_escaped(app):
    c = app.test_client()
    ref = ref_of(order_one(c, name="<script>alert(1)</script>", location="<img src=x onerror=alert(1)> Kumasi"))
    a = app.test_client(); admin_login(a, app)
    html = a.get(f"/staff-test/order/{ref}").get_data(as_text=True)
    assert "<script>alert(1)</script>" not in html and "<img src=x" not in html
