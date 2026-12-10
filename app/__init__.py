import os
import secrets

from dotenv import load_dotenv
from flask import Flask, session, request, abort

from .models import db, User
from .i18n import translate

load_dotenv()


def database_url():
    """SQLite locally; Postgres (e.g. Neon) when DATABASE_URL is set. Always uses the psycopg 3 driver."""
    url = os.environ.get("DATABASE_URL", "").strip() or "sqlite:///studyspark.db"
    for prefix in ("postgres://", "postgresql://", "postgresql+psycopg2://"):
        if url.startswith(prefix):
            url = "postgresql+psycopg://" + url[len(prefix):]
    return url


def create_app(test_config=None):
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=os.environ.get("SECRET_KEY", "dev-change-me"),
        SQLALCHEMY_DATABASE_URI=database_url(),
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        MAX_CONTENT_LENGTH=20 * 1024 * 1024,  # 20 MB uploads
        # free cloud databases (Neon) sleep when idle: check connections before using them
        SQLALCHEMY_ENGINE_OPTIONS={"pool_pre_ping": True, "pool_recycle": 280},
        PREFERRED_URL_SCHEME="https",
    )
    if os.environ.get("RENDER") or os.environ.get("BEHIND_PROXY"):
        from werkzeug.middleware.proxy_fix import ProxyFix
        app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)  # correct https links behind the host's proxy
        app.config.update(SESSION_COOKIE_SECURE=True, REMEMBER_COOKIE_SECURE=True)
    if test_config:
        app.config.update(test_config)

    db.init_app(app)

    from flask_login import LoginManager
    login_manager = LoginManager(app)
    login_manager.login_view = "main.login"

    @login_manager.user_loader
    def load_user(uid):
        return db.session.get(User, int(uid))

    # ---- language ----
    def current_lang():
        return session.get("lang", "ar")

    # ---- CSRF (simple session token) ----
    def csrf_token():
        if "_csrf" not in session:
            session["_csrf"] = secrets.token_hex(16)
        return session["_csrf"]

    @app.before_request
    def check_csrf():
        if app.config.get("TESTING_NO_CSRF"):
            return
        if request.method == "POST":
            token = request.form.get("_csrf") or request.headers.get("X-CSRF-Token")
            if not token or token != session.get("_csrf"):
                abort(400, "Invalid CSRF token")

    @app.context_processor
    def inject_helpers():
        lang = current_lang()
        return {
            "t": lambda key: translate(key, lang),
            "lang": lang,
            "dir": "rtl" if lang == "ar" else "ltr",
            "csrf_token": csrf_token,
        }

    from .routes import bp
    from .live import live_bp
    app.register_blueprint(bp)
    app.register_blueprint(live_bp)

    @app.context_processor
    def inject_user_extras():
        from flask_login import current_user
        from .routes import ai_left
        if current_user.is_authenticated:
            return {"ai_left_count": ai_left(current_user)}
        return {}

    with app.app_context():
        db.create_all()
        _add_missing_columns()

    return app


def _add_missing_columns():
    """Tiny auto-migration: add new columns to tables created by an older version of the app."""
    from sqlalchemy import inspect, text
    insp = inspect(db.engine)
    for table in db.metadata.sorted_tables:
        if not insp.has_table(table.name):
            continue
        existing = {c["name"] for c in insp.get_columns(table.name)}
        for col in table.columns:
            if col.name in existing:
                continue
            col_type = col.type.compile(db.engine.dialect)
            default = ""
            if col.default is not None and not callable(col.default.arg):
                val = col.default.arg
                default = f" DEFAULT {('TRUE' if val else 'FALSE') if isinstance(val, bool) else repr(val)}"
            null = "" if col.nullable or default else " NULL"
            with db.engine.begin() as conn:
                conn.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN "{col.name}" {col_type}{default}{null}'))
