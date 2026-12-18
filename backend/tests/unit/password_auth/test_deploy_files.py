from pathlib import Path

import yaml

COMPOSE = Path(__file__).parents[4] / "deploy" / "compose"


def test_compose_passes_the_password_switch_to_the_server():
    compose = yaml.safe_load((COMPOSE / "compose.yaml").read_text())

    environment = compose["services"]["server"]["environment"]

    assert environment["PASSWORD_AUTH_ENABLED"] == "${PASSWORD_AUTH_ENABLED:-true}"


def test_the_env_example_names_the_password_switch():
    assert "PASSWORD_AUTH_ENABLED" in (COMPOSE / ".env.example").read_text()


def test_compose_passes_the_sign_up_switch_to_the_server():
    compose = yaml.safe_load((COMPOSE / "compose.yaml").read_text())

    environment = compose["services"]["server"]["environment"]

    assert environment["PASSWORD_SIGNUP_ENABLED"] == "${PASSWORD_SIGNUP_ENABLED:-true}"


def test_the_env_example_and_the_helm_values_name_the_sign_up_switch():
    helm_values = COMPOSE.parent / "helm" / "agent-studio" / "values.yaml"

    assert "PASSWORD_SIGNUP_ENABLED" in (COMPOSE / ".env.example").read_text()
    assert "PASSWORD_SIGNUP_ENABLED" in helm_values.read_text()
