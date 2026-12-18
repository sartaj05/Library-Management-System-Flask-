from flask import Flask

from .config import default_config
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

app = Flask(__name__)
app.config.from_mapping(default_config())
register_staff(app)
register_integration(app)
app.register_blueprint(catalog)
app.register_blueprint(audit)
app.register_blueprint(branches)
app.register_blueprint(acquisitions)
app.register_blueprint(finance)
app.register_blueprint(circulation)
app.register_blueprint(imports)
app.register_blueprint(labels)
app.register_blueprint(members)
app.register_blueprint(portal)
app.register_blueprint(reminders)
app.register_blueprint(reports)
app.register_blueprint(holds)
app.register_blueprint(stock)
app.register_blueprint(semesters)
app.register_blueprint(core)


if __name__ == "__main__":
    app.run()
