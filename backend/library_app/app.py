from pathlib import Path
from contextlib import closing

from flask import Flask, g

from .config import default_config
from .database import connect_db
from .branding import get_branding
from .errors import register_error_handlers
from .observability.logging import register_request_logging
from .observability.metrics import MetricsRegistry
from .security_headers import register_security_headers
from .security import RateLimitRegistry
from .routes.core import core
from .routes.acquisitions import acquisitions
from .routes.audit import audit
from .routes.branching import branches
from .routes.catalog import catalog
from .routes.circulation import circulation
from .routes.finance import finance
from .routes.imports import imports
from .routes.integration import register_integration
from .routes.labels import labels
from .routes.members import members
from .routes.portal import portal
from .routes.reminders import reminders
from .routes.reports import reports
from .routes.reservations import holds
from .routes.semesters import semesters
from .routes.staff import register_staff
from .routes.stocktaking import stock
from .routes.ops import ops
from .routes.docs import docs
from .routes.api_v1 import api_v1
from .routes.branding import branding
from .routes.webhooks import webhooks
from .routes.alerts import alerts
from .routes.authorities import authority
from .routes.backup import backup
from .routes.tenants import tenants
from .routes.tasks import tasks
from .routes.bulk_actions import bulk_actions

PROJECT_ROOT = Path(__file__).resolve().parents[2]

def create_app(config=None):
    """Create and configure an application instance.

    ``config`` is intended for tests and deployments that need to override
    environment defaults without mutating the module-level application.
    """
    application = Flask(
        __name__,
        static_folder=str(PROJECT_ROOT / "frontend" / "static"),
        template_folder=str(PROJECT_ROOT / "frontend" / "templates"),
    )
    application.config.from_mapping(default_config())
    if config:
        application.config.from_mapping(config)
    application.extensions["library_metrics"] = MetricsRegistry()
    application.extensions["api_rate_limiter"] = RateLimitRegistry(
        application.config["API_RATE_LIMIT"], application.config["API_RATE_WINDOW_SECONDS"]
    )
    register_request_logging(application)
    register_security_headers(application)
    register_error_handlers(application)

    register_staff(application)
    register_integration(application)
    for blueprint in (
        catalog, audit, branches, acquisitions, finance, circulation, imports,
        labels, members, portal, reminders, reports, holds, stock, semesters, core, ops, docs, api_v1, branding, webhooks, alerts, authority, backup, tenants, tasks, bulk_actions,
    ):
        application.register_blueprint(blueprint)
    @application.context_processor
    def institution_branding():
        return {"branding": get_branding(application.config["DATABASE"])}

    @application.context_processor
    def staff_notification_center():
        staff = getattr(g, "staff", None)
        member = getattr(g, "member", None)
        if not staff and not member:
            return {"open_alert_count": 0, "login_alert_count": 0}
        with closing(connect_db(application.config["DATABASE"])) as conn:
            open_alert_count = 0
            login_alert_count = 0
            task_count = 0
            if staff and staff["role"] == "admin":
                open_alert_count = conn.execute(
                    "SELECT COUNT(*) FROM system_alerts WHERE acknowledged_at IS NULL"
                ).fetchone()[0]
            if staff:
                login_alert_count = conn.execute(
                    """SELECT COUNT(*) FROM suspicious_login_alerts
                       WHERE principal_type = 'staff' AND staff_id = ? AND acknowledged_at IS NULL""",
                    (staff["user_id"],),
                ).fetchone()[0]
                task_count = conn.execute(
                    """SELECT COUNT(*) FROM staff_tasks
                       WHERE status IN ('open', 'in_progress')
                         AND (assigned_staff_id IS NULL OR assigned_staff_id = ?)""",
                    (staff["user_id"],),
                ).fetchone()[0]
            elif member:
                login_alert_count = conn.execute(
                    """SELECT COUNT(*) FROM suspicious_login_alerts
                       WHERE principal_type = 'member' AND member_id = ? AND acknowledged_at IS NULL""",
                    (member["member_id"],),
                ).fetchone()[0]
        return {"open_alert_count": open_alert_count, "login_alert_count": login_alert_count, "task_count": task_count}
    return application


app = create_app()


if __name__ == "__main__":
    app.run()
