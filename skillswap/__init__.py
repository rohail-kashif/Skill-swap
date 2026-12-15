"""SkillSwap application factory."""
from flask import Flask, abort, request, session
from sqlalchemy import event
from sqlalchemy.engine import Engine

from . import utils
from .config import Config
from .models import ACCEPTED, COMPLETED, PENDING, REJECTED, Student, db


@event.listens_for(Engine, "connect")
def _sqlite_foreign_keys(dbapi_connection, _):
    # SQLite ignores foreign keys unless asked; PostgreSQL always enforces them.
    if dbapi_connection.__class__.__module__.startswith("sqlite3"):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


def create_app(config_object=Config) -> Flask:
    app = Flask(__name__)
    app.config.from_object(config_object)
    db.init_app(app)

    from .routes import api, web
    app.register_blueprint(web)
    app.register_blueprint(api)

    # ---- CSRF for form posts (the JSON API uses an explicit header, not cookies) ----
    @app.before_request
    def _csrf_protect():
        if (app.config["CSRF_ENABLED"] and request.method in ("POST", "PUT", "PATCH", "DELETE")
                and not request.path.startswith("/api/")
                and not utils.csrf_is_valid(request.form.get("_csrf"))):
            abort(400, "Missing or invalid CSRF token. Reload the page and try again.")

    # ---- template helpers ----
    app.jinja_env.filters["ago"] = utils.time_ago
    app.jinja_env.filters["stars"] = utils.stars
    app.jinja_env.globals["csrf_token"] = utils.csrf_token

    @app.context_processor
    def _globals():
        me = utils.current_student()
        return {
            "viewer": me,
            "all_students": Student.query.order_by(Student.name).all() if me else [],
            "incoming": utils.incoming_pending_count(me.id) if me else 0,
            "demo_mode": app.config["DEMO_MODE"],
            "guide_hidden": session.get("guide_hidden", False),
            "status_label": {PENDING: ("want", "Pending"), ACCEPTED: ("teal", "Accepted"),
                             COMPLETED: ("good", "Completed"), REJECTED: ("bad", "Declined")},
        }

    # ---- database bootstrap + CLI ----
    with app.app_context():
        db.create_all()
        utils.ensure_catalog()
        if app.config["DEMO_MODE"] and not Student.query.first():
            utils.seed_demo_data()

    @app.cli.command("init-db")
    def init_db():
        """Create tables and the skill catalogue (safe to re-run)."""
        db.create_all()
        utils.ensure_catalog()
        print("Database ready.")

    @app.cli.command("reset-demo")
    def reset_demo():
        """DROP everything and reload the sample campus."""
        utils.reset_demo_data()
        print("Demo data restored.")

    return app
