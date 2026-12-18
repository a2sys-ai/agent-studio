import pytest

from .workflow_helpers import MEMBER, OTHER, OWNER, VIEWER, register, signed_in

THIRD = {**MEMBER, "email": "third@example.com", "name": "Third"}
READER = {**VIEWER, "email": "reader@example.com", "name": "Reader"}


@pytest.fixture
def client():
    client = signed_in(MEMBER)
    register(client.app, MEMBER, OTHER, OWNER, THIRD, READER)
    yield client
    client.__exit__(None, None, None)


def _create(client, name="router-lab", **extra):
    return client.post("/api/experiments", json={"name": name} | extra)


def _names(client) -> set[str]:
    return {row["name"] for row in client.get("/api/experiments").json()}


def test_a_new_experiment_is_public_and_says_what_each_person_can_do(client):
    made = _create(client).json()
    other = signed_in(OTHER, client.app).get(f"/api/experiments/{made['id']}").json()

    assert (made["visibility"], made["owner_email"], made["owner"]) == (
        "public",
        MEMBER["email"],
        MEMBER["email"],
    )
    assert {"edit", "run", "delete", "manage_access", "transfer"} <= set(made["can"])
    assert other["can"] == ["view"]


def test_a_viewer_cannot_create_an_experiment(client):
    refused = _create(signed_in(READER, client.app))

    assert refused.status_code == 403


def test_a_private_experiment_is_hidden_from_everyone_but_its_people_and_admins(client):
    made = _create(client).json()
    url = f"/api/experiments/{made['id']}"
    assert client.patch(url, json={"visibility": "private"}).json()["visibility"] == "private"
    client.put(f"{url}/editors", json={"emails": [OTHER["email"]]})
    other, third, admin = (signed_in(who, client.app) for who in (OTHER, THIRD, OWNER))

    assert "router-lab" in _names(other) and "router-lab" in _names(admin)
    assert "router-lab" not in _names(third)
    assert third.get(url).status_code == 404
    assert third.patch(url, json={"description": "x"}).status_code == 404
    assert other.get(url).json()["can"] == [
        "view",
        "view_private_runs",
        "run",
        "edit",
        "delete_run",
    ]


def test_editors_change_settings_but_not_access_or_deletion(client):
    made = _create(client).json()
    url = f"/api/experiments/{made['id']}"
    client.put(f"{url}/editors", json={"emails": [OTHER["email"]]})
    other, third = signed_in(OTHER, client.app), signed_in(THIRD, client.app)

    assert other.patch(url, json={"description": "theirs"}).json()["description"] == "theirs"
    assert other.patch(url, json={"visibility": "private"}).status_code == 403
    assert other.put(f"{url}/editors", json={"emails": []}).status_code == 403
    assert other.delete(url).status_code == 403
    assert third.patch(url, json={"description": "x"}).status_code == 403
    assert third.delete(url).status_code == 403
    assert client.get(url).json()["visibility"] == "public"


def test_an_admin_deletes_anyones_experiment(client):
    made = _create(client).json()

    assert signed_in(OWNER, client.app).delete(f"/api/experiments/{made['id']}").status_code == 204
    assert client.get(f"/api/experiments/{made['id']}").status_code == 404


def test_a_transfer_keeps_the_old_owner_as_an_editor(client):
    made = _create(client).json()
    url = f"/api/experiments/{made['id']}"

    moved = client.put(f"{url}/owner", json={"email": OTHER["email"]})
    again = client.put(f"{url}/owner", json={"email": MEMBER["email"]})
    viewer = client.put(f"{url}/owner", json={"email": READER["email"]})

    assert moved.json()["owner_email"] == OTHER["email"]
    assert [e["email"] for e in moved.json()["editors"]] == [MEMBER["email"]]
    assert (again.status_code, viewer.status_code) == (403, 403)
    assert (
        signed_in(OTHER, client.app)
        .put(f"{url}/owner", json={"email": READER["email"]})
        .status_code
        == 422
    )
