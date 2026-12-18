from fastapi.testclient import TestClient

from studio.core.errors import Unauthorized
from studio.main import create_app

HEADER = "X-Request-Id"


def test_unauthorized_uses_the_shared_error_body():
    app = create_app()

    @app.get("/_locked", include_in_schema=False)
    def locked() -> None:
        raise Unauthorized("Sign-in required.")

    with TestClient(app) as client:
        response = client.get("/_locked", headers={HEADER: "auth-1"})

    assert response.status_code == 401
    assert response.json() == {
        "code": "unauthorized",
        "message": "Sign-in required.",
        "request_id": "auth-1",
    }
