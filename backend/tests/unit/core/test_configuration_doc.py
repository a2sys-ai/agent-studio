import re
from pathlib import Path

import pytest

from studio.core.config import Settings
from studio.password_auth.settings import PasswordAuthSettings

CONFIGURATION_DOC = Path(__file__).parents[4] / "docs" / "configuration.md"


def documented_variables(section: str) -> list[str]:
    """Variables in the first column of the tables under a `## ` heading, up to the next one."""
    text = CONFIGURATION_DOC.read_text()
    body = text.split(f"\n## {section}\n", 1)[1].split("\n## ", 1)[0]
    return re.findall(r"^\| `([A-Z0-9_]+)` \|", body, flags=re.MULTILINE)


@pytest.mark.parametrize(
    ("section", "settings"),
    [("Server settings", Settings), ("Password sign-in settings", PasswordAuthSettings)],
)
def test_configuration_doc_lists_every_setting_once(section, settings):
    documented = documented_variables(section)
    fields = [name.upper() for name in settings.model_fields]

    assert len(documented) == len(fields)
    assert sorted(documented) == sorted(fields)
