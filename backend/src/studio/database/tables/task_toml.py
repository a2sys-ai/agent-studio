from sqlalchemy import String, Text
from sqlalchemy.orm import Mapped, mapped_column

from studio.database.base import Base


class TaskToml(Base):
    """The task.toml of one task on GitHub or Hugging Face. The Datasets screen and submission
    checks read this instead of those repositories.

    Content at a (repo, commit, task path) never changes, so a stored row is never re-read or
    deleted. `TaskTomlSync` in `services/task_tomls.py` fills it.
    """

    __tablename__ = "task_tomls"

    # `owner/name` on GitHub and the git URL on Hugging Face, the same git repository the run gets
    # its tasks from.
    repo: Mapped[str] = mapped_column(String(200), primary_key=True)
    commit_sha: Mapped[str] = mapped_column(String(40), primary_key=True)
    # Task folder path, as in registry.json's `path`. task.toml sits under it.
    path: Mapped[str] = mapped_column(String(500), primary_key=True)
    content: Mapped[str] = mapped_column(Text)
