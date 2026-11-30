from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from tests.helpers import auth_header, register_and_login


def test_list_tasks_without_token_returns_401(client: TestClient) -> None:
    response = client.get("/tasks")
    assert response.status_code == 401
    assert response.headers.get("www-authenticate", "").lower().startswith("bearer")


def test_create_task_without_token_returns_401(client: TestClient) -> None:
    response = client.post("/tasks", json={"title": "Buy milk"})
    assert response.status_code == 401


def test_create_task_with_malformed_token_returns_401(client: TestClient) -> None:
    response = client.post(
        "/tasks",
        json={"title": "Buy milk"},
        headers=auth_header("not-a-jwt"),
    )
    assert response.status_code == 401


@pytest.mark.integration
def test_create_task_authenticated(db_client: TestClient) -> None:
    _user, token = register_and_login(db_client)
    response = db_client.post(
        "/tasks",
        json={"title": "Buy milk", "description": "2 liters"},
        headers=auth_header(token),
    )
    assert response.status_code == 201
    payload = response.json()
    assert payload["title"] == "Buy milk"
    assert payload["description"] == "2 liters"
    assert payload["completed"] is False
    assert "id" in payload
    assert "user_id" not in payload
    assert "created_at" in payload
    assert "updated_at" in payload


@pytest.mark.integration
def test_list_tasks_is_limited_to_current_user(db_client: TestClient) -> None:
    _owner, owner_token = register_and_login(db_client)
    _other, other_token = register_and_login(db_client)
    created = db_client.post(
        "/tasks",
        json={"title": "Owner task"},
        headers=auth_header(owner_token),
    ).json()
    db_client.post(
        "/tasks",
        json={"title": "Other task"},
        headers=auth_header(other_token),
    )
    listed = db_client.get("/tasks", headers=auth_header(owner_token))
    assert listed.status_code == 200
    titles = [task["title"] for task in listed.json()]
    ids = [task["id"] for task in listed.json()]
    assert titles == ["Owner task"]
    assert ids == [created["id"]]


@pytest.mark.integration
def test_get_existing_task_and_unknown_id(db_client: TestClient) -> None:
    _user, token = register_and_login(db_client)
    created = db_client.post(
        "/tasks",
        json={"title": "Read docs"},
        headers=auth_header(token),
    ).json()
    found = db_client.get(f"/tasks/{created['id']}", headers=auth_header(token))
    assert found.status_code == 200
    assert found.json()["title"] == "Read docs"
    missing = db_client.get(f"/tasks/{uuid4()}", headers=auth_header(token))
    assert missing.status_code == 404
    assert missing.json()["detail"] == "Task not found"


@pytest.mark.integration
def test_patch_persists_partial_update(db_client: TestClient) -> None:
    _user, token = register_and_login(db_client)
    created = db_client.post(
        "/tasks",
        json={"title": "Draft", "description": "v1", "completed": False},
        headers=auth_header(token),
    ).json()
    patched = db_client.patch(
        f"/tasks/{created['id']}",
        json={"completed": True},
        headers=auth_header(token),
    )
    assert patched.status_code == 200
    payload = patched.json()
    assert payload["title"] == "Draft"
    assert payload["description"] == "v1"
    assert payload["completed"] is True
    fetched = db_client.get(
        f"/tasks/{created['id']}",
        headers=auth_header(token),
    )
    assert fetched.json()["completed"] is True
    assert fetched.json()["title"] == "Draft"


@pytest.mark.integration
def test_patch_without_updatable_fields_keeps_values(db_client: TestClient) -> None:
    _user, token = register_and_login(db_client)
    created = db_client.post(
        "/tasks",
        json={"title": "Unchanged", "description": "keep me"},
        headers=auth_header(token),
    ).json()
    patched = db_client.patch(
        f"/tasks/{created['id']}",
        json={},
        headers=auth_header(token),
    )
    assert patched.status_code == 200
    payload = patched.json()
    assert payload["title"] == "Unchanged"
    assert payload["description"] == "keep me"
    assert payload["completed"] is False
    assert payload["id"] == created["id"]


@pytest.mark.integration
def test_delete_task_and_confirm_absence(db_client: TestClient) -> None:
    _user, token = register_and_login(db_client)
    created = db_client.post(
        "/tasks",
        json={"title": "Temp"},
        headers=auth_header(token),
    ).json()
    deleted = db_client.delete(
        f"/tasks/{created['id']}",
        headers=auth_header(token),
    )
    assert deleted.status_code == 204
    assert deleted.content == b""
    missing = db_client.get(
        f"/tasks/{created['id']}",
        headers=auth_header(token),
    )
    assert missing.status_code == 404
    listed = db_client.get("/tasks", headers=auth_header(token))
    assert listed.json() == []


@pytest.mark.integration
def test_cannot_access_update_or_delete_another_users_task(
    db_client: TestClient,
) -> None:
    _owner, owner_token = register_and_login(db_client)
    _intruder, intruder_token = register_and_login(db_client)
    created = db_client.post(
        "/tasks",
        json={"title": "Secret"},
        headers=auth_header(owner_token),
    ).json()
    task_id = created["id"]
    headers = auth_header(intruder_token)
    listed = db_client.get("/tasks", headers=headers)
    assert listed.json() == []
    assert db_client.get(f"/tasks/{task_id}", headers=headers).status_code == 404
    assert (
        db_client.patch(
            f"/tasks/{task_id}",
            json={"title": "Hijacked"},
            headers=headers,
        ).status_code
        == 404
    )
    assert db_client.delete(f"/tasks/{task_id}", headers=headers).status_code == 404
    still_there = db_client.get(
        f"/tasks/{task_id}",
        headers=auth_header(owner_token),
    )
    assert still_there.status_code == 200
    assert still_there.json()["title"] == "Secret"


@pytest.mark.integration
def test_cannot_assign_task_to_another_user_via_body(db_client: TestClient) -> None:
    owner, owner_token = register_and_login(db_client)
    other, _other_token = register_and_login(db_client)
    created = db_client.post(
        "/tasks",
        json={"title": "Mine", "user_id": other["id"]},
        headers=auth_header(owner_token),
    )
    assert created.status_code == 422
    patched = db_client.post(
        "/tasks",
        json={"title": "Mine"},
        headers=auth_header(owner_token),
    )
    assert patched.status_code == 201
    forbidden_patch = db_client.patch(
        f"/tasks/{patched.json()['id']}",
        json={"user_id": other["id"]},
        headers=auth_header(owner_token),
    )
    assert forbidden_patch.status_code == 422
    listed_by_other = db_client.get("/tasks", headers=auth_header(_other_token))
    assert listed_by_other.json() == []
    listed_by_owner = db_client.get("/tasks", headers=auth_header(owner_token))
    assert [task["title"] for task in listed_by_owner.json()] == ["Mine"]
    assert owner["id"] != other["id"]


@pytest.mark.integration
def test_rejects_invalid_title_and_description(db_client: TestClient) -> None:
    _user, token = register_and_login(db_client)
    headers = auth_header(token)
    blank = db_client.post("/tasks", json={"title": "   "}, headers=headers)
    assert blank.status_code == 422
    missing = db_client.post(
        "/tasks",
        json={"description": "no title"},
        headers=headers,
    )
    assert missing.status_code == 422
    long_title = db_client.post(
        "/tasks",
        json={"title": "t" * 201},
        headers=headers,
    )
    assert long_title.status_code == 422
    long_description = db_client.post(
        "/tasks",
        json={"title": "Ok", "description": "d" * 2001},
        headers=headers,
    )
    assert long_description.status_code == 422
    created = db_client.post(
        "/tasks",
        json={"title": "Valid"},
        headers=headers,
    ).json()
    blank_patch = db_client.patch(
        f"/tasks/{created['id']}",
        json={"title": " "},
        headers=headers,
    )
    assert blank_patch.status_code == 422


@pytest.mark.integration
def test_create_strips_title_whitespace(db_client: TestClient) -> None:
    _user, token = register_and_login(db_client)
    response = db_client.post(
        "/tasks",
        json={"title": "  Trimmed title  "},
        headers=auth_header(token),
    )
    assert response.status_code == 201
    assert response.json()["title"] == "Trimmed title"
