import subprocess
import sys
from pathlib import Path

EXPECTED = {
    "users",
    "api_keys",
    "api_tokens",
    "agents",
    "experiment_agents",
    "experiments",
    "experiment_editors",
    "run_variants",
    "task_sets",
    "task_tomls",
    "dataset_profiles",
    "dataset_publications",
    "runs",
    "run_alerts",
    "compare_reports",
    "inbox_items",
    "inbox_seen",
    "rollouts",
    "install_marks",
    "deleted_accounts",
}


def test_importing_the_app_registers_exactly_the_first_release_tables():
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import studio.main; from studio.database.base import Base; "
                "print(','.join(Base.metadata.tables))"
            ),
        ],
        capture_output=True,
        text=True,
    )

    assert result.returncode == 0, result.stderr
    # Tables of the password sign-in module exist only while the module is installed.
    registered = set(result.stdout.strip().split(",")) - {
        "password_credentials",
        "password_login_attempts",
    }
    assert registered == EXPECTED


def test_there_are_fifteen_table_modules():
    modules = Path("src/studio/database/tables").glob("*.py")
    assert len([path for path in modules if path.name != "__init__.py"]) == 15
