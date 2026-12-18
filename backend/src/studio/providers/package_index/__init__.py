"""npm and PyPI lookup boundary. The names re-exported here are the whole provider surface."""

from studio.providers.package_index.client import PackageIndexClient, PackageIndexError

__all__ = ["PackageIndexClient", "PackageIndexError"]
