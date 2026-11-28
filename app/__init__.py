import os
import re
from datetime import timedelta

from dotenv import load_dotenv
from flask import Flask, render_template, request
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_sqlalchemy import SQLAlchemy
from flask_talisman import Talisman
from flask_wtf.csrf import CSRFError, CSRFProtect
from werkzeug.middleware.proxy_fix import ProxyFix

db = SQLAlchemy()
csrf = CSRFProtect()
limiter = Limiter(get_remote_address, default_limits=["300 per hour"])
talisman = Talisman()

CSP = {
    "default-src": "'self'",
    "script-src": "'self'",
    "style-src": "'self'",
    "img-src": ["'self'", "data:"],
    "font-src": "'self'",
    "connect-src": "'self'",
    "object-src": "'none'",
    "base-uri": "'self'",
    "form-action": "'self'",
    "frame-ancestors": "'none'",
}


def create_app(test_config=None):
    load_dotenv()
    app = Flask(__name__, instance_relative_config=True)
    os.makedirs(app.instance_path, exist_ok=True)

    force_https = os.environ.get("FORCE_HTTPS", "0") == "1"
    db_url = os.environ.get("DATABASE_URL", "")
    for prefix in ("postgres://", "postgresql://"):
        if db_url.startswith(prefix):
            db_url = "postgresql+psycopg2://" + db_url[len(prefix):]
            break
    app.config.update(
        SECRET_KEY=os.environ.get("SECRET_KEY"),
        SQLALCHEMY_DATABASE_URI=db_url,
        ADMIN_PATH=os.environ.get("ADMIN_PATH", "staff"),
        RATELIMIT_STORAGE_URI=os.environ.get("RATELIMIT_STORAGE_URI", "memory://"),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=timedelta(days=7),
        WTF_CSRF_TIME_LIMIT=7200,
        MAX_CONTENT_LENGTH=6 * 1024 * 1024,
        UPLOAD_DIR=os.path.join(app.root_path, "static", "uploads"),
        FORCE_HTTPS=force_https,
    )

    if test_config:
        app.config.update(test_config)
    if not app.config["SECRET_KEY"]:
        raise RuntimeError("SECRET_KEY is not set. Copy .env.example to .env and set it.")
    if not app.config["SQLALCHEMY_DATABASE_URI"]:
        raise RuntimeError("DATABASE_URL is not set. Add your PostgreSQL address to .env.")
    if not re.fullmatch(r"[A-Za-z0-9_-]{4,60}", app.config["ADMIN_PATH"]):
        raise RuntimeError("ADMIN_PATH may only contain letters, digits, - and _ (4-60 chars).")
    if os.environ.get("BEHIND_PROXY", "0") == "1":
        # trust exactly one proxy (Nginx) for client IP / scheme / host
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    db.init_app(app)
    csrf.init_app(app)
    limiter.init_app(app)
    force = app.config["FORCE_HTTPS"]
    talisman.init_app(
        app,
        content_security_policy=CSP,
        force_https=force,
        strict_transport_security=force,
        strict_transport_security_max_age=31536000,
        strict_transport_security_include_subdomains=True,
        session_cookie_secure=force,
        frame_options="DENY",
        referrer_policy="strict-origin-when-cross-origin",
        permissions_policy={"geolocation": "(self)", "camera": "()", "microphone": "()", "payment": "()"},
    )

    @limiter.request_filter
    def _skip_static():
        return request.endpoint == "static"

    from . import models
    from .admin import admin_bp
    from .shop import shop_bp
    from .utils import all_settings, cedis, shop_ready

    app.register_blueprint(shop_bp)
    app.register_blueprint(admin_bp, url_prefix="/" + app.config["ADMIN_PATH"])

    # ---- template helpers -------------------------------------------------
    app.jinja_env.filters["cedis"] = cedis
    app.jinja_env.filters["dt"] = lambda d: d.strftime("%d %b, %H:%M") if d else ""

    @app.context_processor
    def _inject():
        from flask import session

        return {
            "settings": all_settings(),
            "shop_ready": shop_ready(),
            "cart_count": sum(c.get("q", 0) for c in session.get("cart", [])),
            "S": models,
        }

    @app.after_request
    def _private_pages(resp):
        private = request.blueprint == "admin" or request.endpoint in (
            "shop.checkout", "shop.pay", "shop.order_status", "shop.track", "shop.cart",
        )
        if private:
            resp.headers["Cache-Control"] = "no-store"
            resp.headers["X-Robots-Tag"] = "noindex, nofollow"
        return resp

    # ---- errors (never leak internals) -------------------------------------
    def _err(code, msg):
        return render_template("error.html", code=code, msg=msg), code

    app.register_error_handler(404, lambda e: _err(404, "We couldn't find that page."))
    app.register_error_handler(403, lambda e: _err(403, "You don't have access to that."))
    app.register_error_handler(413, lambda e: _err(413, "That file is too large."))
    app.register_error_handler(429, lambda e: _err(429, "Too many attempts. Please wait a few minutes and try again."))
    app.register_error_handler(500, lambda e: _err(500, "Something went wrong on our side. Please try again."))
    app.register_error_handler(CSRFError, lambda e: _err(400, "Your session expired. Go back, refresh the page and try again."))

    from .cli import register_cli

    register_cli(app)

    with app.app_context():
        db.create_all()
        from .seed import seed_menu

        seed_menu()

    return app
