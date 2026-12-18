"""SQLAlchemy tables. Import every new table here.

Base.metadata only knows tables imported here, so create_all and alembic autogenerate would miss
the rest. tests/unit/database/test_metadata_registration.py checks this in a separate process.
"""

from studio.database.tables.agent import Agent, ExperimentAgent
from studio.database.tables.api_key import ApiKey
from studio.database.tables.api_token import ApiToken
from studio.database.tables.compare_report import CompareReport
from studio.database.tables.dataset_profile import DatasetProfile, DatasetPublication
from studio.database.tables.deleted_account import DeletedAccount
from studio.database.tables.experiment import (
    Experiment,
    ExperimentEditor,
    RunVariant,
    Visibility,
)
from studio.database.tables.inbox import InboxItem, InboxSeen
from studio.database.tables.install_mark import InstallMark
from studio.database.tables.rollout import Rollout, RolloutStatus
from studio.database.tables.run import KeySource, Run, RunKind, RunStatus
from studio.database.tables.run_alert import AlertReason, RunAlert
from studio.database.tables.task_set import TaskSet
from studio.database.tables.task_toml import TaskToml
from studio.database.tables.user import Role, User
from studio.password_auth.tables import PasswordCredential, PasswordLoginAttempt

__all__ = [
    "Agent",
    "AlertReason",
    "ApiKey",
    "ApiToken",
    "CompareReport",
    "DatasetProfile",
    "DatasetPublication",
    "DeletedAccount",
    "Experiment",
    "ExperimentEditor",
    "ExperimentAgent",
    "InboxItem",
    "InboxSeen",
    "InstallMark",
    "PasswordCredential",
    "PasswordLoginAttempt",
    "Role",
    "KeySource",
    "Rollout",
    "RolloutStatus",
    "Run",
    "RunAlert",
    "RunKind",
    "RunStatus",
    "RunVariant",
    "TaskSet",
    "TaskToml",
    "User",
    "Visibility",
]
