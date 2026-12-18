from pathlib import Path

from alembic_commands import offline_sql


def test_one_baseline_creates_only_the_first_release_tables():
    versions = Path("src/studio/database/migrations/versions")
    assert len(list(versions.glob("*_0001_*.py"))) == 1
    sql = offline_sql("0001")

    assert sql.count("CREATE TABLE ") == 19
    assert "CREATE TABLE users" in sql
    assert "CREATE TABLE run_alerts" in sql
    assert "CREATE TABLE inbox_items" in sql
    assert "CREATE TABLE inbox_seen" in sql
    assert "CREATE TABLE notification_settings" not in sql
    assert "CREATE TABLE rollouts" not in sql


def test_the_rollouts_migration_adds_only_the_rollouts_table():
    sql = offline_sql("0001:0002")

    assert sql.count("CREATE TABLE ") == 1
    assert "CREATE TABLE rollouts" in sql
    # The sandbox MetaData has its own naming convention; both must name constraints the same way.
    assert "CONSTRAINT ck_rollouts_rollout_status CHECK" in sql


def test_the_password_sign_in_migration_adds_the_password_tables():
    sql = offline_sql("0002:0003")

    assert sql.count("CREATE TABLE ") == 2
    assert "CREATE TABLE password_credentials" in sql
    assert "CREATE TABLE password_login_attempts" in sql
    assert "sessions_valid_after" in sql


def test_the_install_marks_migration_adds_only_that_table():
    sql = offline_sql("0003:0004")

    assert sql.count("CREATE TABLE ") == 1
    assert "CREATE TABLE install_marks" in sql


def test_the_runner_failure_migration_adds_two_nullable_run_columns():
    sql = offline_sql("0004:0005")

    assert "CREATE TABLE " not in sql
    assert "ALTER TABLE runs ADD COLUMN runner_pod_log TEXT" in sql
    assert "ALTER TABLE runs ADD COLUMN runner_exit_reason TEXT" in sql
    assert "NOT NULL" not in sql


def test_the_existing_publications_migration_only_marks_a_database_with_users():
    sql = offline_sql("0005:0006")

    assert "CREATE TABLE " not in sql
    assert "INSERT INTO install_marks" in sql
    assert "WHERE EXISTS (SELECT 1 FROM users) OR EXISTS (SELECT 1 FROM install_marks)" in sql


def test_the_global_api_keys_migration_only_drops_that_table():
    sql = offline_sql("0006:0007")

    assert "CREATE TABLE " not in sql
    assert sql.count("DROP TABLE ") == 1
    assert "DROP TABLE global_api_keys" in sql


def test_the_deleted_accounts_migration_adds_only_that_table():
    sql = offline_sql("0007:0008")

    assert sql.count("CREATE TABLE ") == 1
    assert "CREATE TABLE deleted_accounts" in sql
