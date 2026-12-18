import pytest


@pytest.fixture
def schema_from_template():
    """These tests exercise bootstrap, so create_schema at app startup runs for real."""
