import importlib.metadata
import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[3] / "scripts" / "third_party_licenses.py"
spec = importlib.util.spec_from_file_location("third_party_licenses", SCRIPT)
licenses = importlib.util.module_from_spec(spec)
spec.loader.exec_module(licenses)


@pytest.mark.parametrize(
    ("expression", "status"),
    [
        ("MIT", licenses.PERMISSIVE_STATUS),
        ("Apache-2.0 AND BSD-2-Clause", licenses.PERMISSIVE_STATUS),
        ("MPL-2.0 AND MIT", licenses.WEAK_STATUS),
        ("GPL-3.0-only", licenses.REVIEW_STATUS),
        ("AGPL-3.0-or-later", licenses.REVIEW_STATUS),
        ("MIT AND GPL-2.0-only", licenses.REVIEW_STATUS),
        ("(MIT OR GPL-3.0-only)", licenses.PERMISSIVE_STATUS),
        ("(MIT OR BSD-3-Clause) AND GPL-3.0-only", licenses.REVIEW_STATUS),
        ("MIT OR BSD-3-Clause AND GPL-3.0-only", licenses.PERMISSIVE_STATUS),
        ("Apache-2.0 WITH LLVM-exception", licenses.REVIEW_STATUS),
        ("MIT OR (Apache-2.0 WITH LLVM-exception)", licenses.REVIEW_STATUS),
        ("MIT AND", licenses.REVIEW_STATUS),
        ("UNKNOWN", licenses.REVIEW_STATUS),
    ],
)
def test_classify_flags_licenses_that_may_not_fit_apache(expression, status):
    assert licenses.classify(expression) == status


def test_image_requirements_keep_packages_of_either_image_architecture():
    exported = "\n".join(
        [
            "    # via studio",
            "anyio==4.14.2",
            "arm-only==1.0 ; platform_machine == 'aarch64'",
            "colorama==0.4.6 ; sys_platform == 'win32'",
        ]
    )

    assert licenses.image_requirements(exported) == [("anyio", "4.14.2"), ("arm-only", "1.0")]


def test_image_requirements_refuse_a_package_without_a_pinned_version():
    with pytest.raises(ValueError, match="git-only"):
        licenses.image_requirements("git-only @ git+https://example.com/git-only.git")


def test_image_requirements_refuse_an_editable_package_from_elsewhere():
    with pytest.raises(ValueError, match="vendor"):
        licenses.image_requirements("-e ./vendor/foo")


def test_installed_license_needs_the_locked_version_installed():
    installed = importlib.metadata.version("anyio")

    assert licenses.installed_license("anyio", installed) == "MIT"
    assert licenses.installed_license("anyio", "0.0.1") == "UNKNOWN"
    assert licenses.installed_license("no-such-package-for-this-test", "1.0") == "UNKNOWN"


@pytest.mark.parametrize(
    ("installed", "locked", "same"),
    [
        ("1.0", "1.0.0", True),
        ("2.9.0.post0", "2.9.0.post0", True),
        ("1.0", "1.1", False),
        (None, "1.0", False),
    ],
)
def test_same_version_compares_versions_not_spellings(installed, locked, same):
    assert licenses.same_version(installed, locked) is same
