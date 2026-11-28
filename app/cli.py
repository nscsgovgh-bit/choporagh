import click
import pyotp
import qrcode
from argon2 import PasswordHasher
from flask.cli import with_appcontext

from . import db
from .models import AdminUser

ph = PasswordHasher()


def password_ok(pw):
    return len(pw) >= 12 and len(set(pw)) >= 5


def register_cli(app):
    @app.cli.command("create-admin")
    @click.argument("username")
    @click.option("--reset", is_flag=True, help="Reset password + 2FA of an existing admin.")
    @with_appcontext
    def create_admin(username, reset):
        """Create the admin account (password + authenticator-app 2FA)."""
        username = username.strip().lower()
        user = AdminUser.query.filter_by(username=username).first()
        if user and not reset:
            raise click.ClickException("User exists. Use --reset to change password/2FA.")
        pw = click.prompt("Password (min 12 characters)", hide_input=True, confirmation_prompt=True)
        if not password_ok(pw):
            raise click.ClickException("Password too weak: use at least 12 characters, not repetitive.")
        secret = pyotp.random_base32()
        if user:
            user.password_hash = ph.hash(pw)
            user.totp_secret = secret
            user.failed_attempts = 0
            user.locked_until = None
            user.session_version += 1  # logs out every old session
            user.last_totp_step = 0
        else:
            db.session.add(AdminUser(username=username, password_hash=ph.hash(pw), totp_secret=secret))
        db.session.commit()
        uri = pyotp.TOTP(secret).provisioning_uri(name=username, issuer_name="Chopora Admin")
        click.echo("\nScan this QR code with Google Authenticator / Microsoft Authenticator / Authy:\n")
        qr = qrcode.QRCode(border=1)
        qr.add_data(uri)
        qr.print_ascii(invert=True)
        click.echo(f"\nOr type this key manually: {secret}\n")
        click.echo("Admin saved. Keep the key private - it is shown only once.")
