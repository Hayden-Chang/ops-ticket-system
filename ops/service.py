from ops.catalog import CatalogMixin
from ops.core import utcnow
from ops.evidence import EvidenceMixin
from ops.incidents import IncidentMixin
from ops.injections import InjectionMixin
from ops.notifications import NotificationMixin
from ops.reviews import ReviewMixin
from ops.tasks import TaskMixin
from ops.tools import ToolMixin


class OpsService(CatalogMixin, IncidentMixin, TaskMixin, EvidenceMixin, ToolMixin, ReviewMixin, NotificationMixin, InjectionMixin):
    def __init__(self, db, clock=utcnow):
        self.db, self.now = db, clock
