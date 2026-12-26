from fastapi.testclient import TestClient
import pytest
from admin.app import create_app
from core.config import Settings


@pytest.fixture
def client(tmp_path):
    settings = Settings(
        _env_file=None, database_url="sqlite+aiosqlite:///" + str(tmp_path / "app.db")
    )
    with TestClient(create_app(settings)) as client:
        yield client


def login(client):
    assert client.post("/login", json={"password": "demo-password"}).status_code == 200


def test_auth_csrf_and_demo_pipeline(client):
    assert client.get("/health").json()["status"] == "ok"
    assert client.get("/api/state").status_code == 401
    assert client.post("/login", json={"password": "wrong"}).status_code == 401
    login(client)
    assert client.get("/").status_code == 200
    assert (
        client.post(
            "/api/run", json={}, headers={"Origin": "https://other.example"}
        ).status_code
        == 403
    )
    assert client.post("/api/run", json={}).json()["sent"] == 23
    assert client.post("/api/run", json={}).json()["sent"] == 1
    assert client.get("/api/state").json()["counts"] == {"sent": 24}
    assert client.post("/api/demo/reset", json={}).status_code == 200
    assert client.get("/api/state").json()["counts"] == {}


def test_create_source_route_and_toggle(client):
    login(client)
    source = client.post(
        "/api/sources", json={"name": "Пример", "sheet_id": "demo-input"}
    ).json()["id"]
    route = client.post(
        "/api/routes",
        json={
            "source_id": source,
            "name": "Выгрузка",
            "kind": "google_sheet",
            "config": {"sheet_id": "demo-output"},
        },
    )
    assert route.status_code == 200
    assert client.post(f"/api/routes/{route.json()['id']}/toggle", json={}).json() == {
        "active": False
    }
    assert (
        client.post(
            "/api/routes",
            json={
                "source_id": source,
                "name": "Wrong",
                "kind": "bitrix",
                "config": {"api_key": "must-not-store"},
            },
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/routes",
            json={
                "source_id": source,
                "name": "Loop",
                "kind": "google_sheet",
                "config": {"sheet_id": "demo-input"},
            },
        ).status_code
        == 422
    )


def test_live_requires_explicit_credentials():
    with pytest.raises(ValueError):
        Settings(_env_file=None, demo_mode=False).validate_runtime()


def test_uncertain_delivery_requires_explicit_resolution(client):
    from database.models import Delivery

    login(client)

    async def insert():
        async with client.app.state.database.sessions() as session:
            item = Delivery(
                source_id=1,
                route_id=1,
                lead_key="unknown-outcome",
                phone_mask="7•••001",
                status="uncertain",
                attempts=1,
            )
            session.add(item)
            await session.commit()
            return item.id

    delivery_id = client.portal.call(insert)
    url = f"/api/deliveries/{delivery_id}/resolve"
    assert client.post(url, json={"action": "retry"}).status_code == 422
    assert client.post(url, json={"action": "confirmed_absent"}).json() == {
        "status": "failed"
    }
    assert client.post(url, json={"action": "confirmed_sent"}).status_code == 409


def test_settings_cannot_change_during_run(client):
    login(client)
    client.portal.call(client.app.state.runner.lock.acquire)
    try:
        assert client.post("/api/routes/1/toggle", json={}).status_code == 409
        assert client.post("/api/demo/reset", json={}).status_code == 409
    finally:
        client.portal.call(client.app.state.runner.lock.release)
