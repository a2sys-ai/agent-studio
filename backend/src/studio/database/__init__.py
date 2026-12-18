# Registers the tables on the metadata. Importing base runs this package first,
# so the app and alembic see the same metadata.
from studio.database import tables  # noqa: F401
