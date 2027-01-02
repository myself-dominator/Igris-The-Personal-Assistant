from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from igris.server import chat_history, companion, open_sessions


def app_for_test():
    app = FastAPI()
    app.include_router(open_sessions.router)
    app.include_router(chat_history.router)
    app.include_router(companion.router)
    app.add_middleware(open_sessions.SharedChanges)
    return app


def local(app):
    return TestClient(
        app,
        base_url="http://127.0.0.1:8000",
        client=("127.0.0.1", 45000),
        headers={"X-Igris-Client": "web", "Origin": "http://127.0.0.1:5173"},
    )


ROUTE = "/v1/open-sessions"


def window():
    return {"window": str(uuid4()), "platform": "Windows", "visible": True}


def test_two_clients_disconnect_timeout_and_private_changes(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_history, "get_config_dir", lambda: tmp_path)
    app = app_for_test()
    a, b = window(), window()
    with local(app) as web, local(app) as desktop:
        desktop.headers.update(
            {"X-Igris-Client": "desktop", "Origin": "http://tauri.localhost"}
        )
        first = web.post(ROUTE, json=a).json()
        other = desktop.post(ROUTE, json={**b, "busy": True}).json()
        assert first["version"] == other["version"]
        assert len(other["sessions"]) == 2
        assert other["sessions"][0]["current"]
        assert other["sessions"][0]["kind"] == "desktop"
        assert not other["sessions"][1]["current"]
        assert web.post(ROUTE, json=a).json()["sessions"][1]["busy"]
        assert web.post(
            "/v1/chat-history/profile/rename",
            json={"text": "Rename yourself to Sample"},
        ).is_success
        changed = desktop.post(ROUTE, json=b)
        assert changed.json()["version"] != first["version"]
        assert changed.headers["cache-control"] == "no-store"
        assert all(
            value not in changed.text
            for value in (a["window"], b["window"], "Sample", "127.0.0.1")
        )
        assert desktop.get("/v1/chat-history").json()["assistant_name"] == "Sample"
        desktop.post(ROUTE, json={**b, "leaving": True})
        assert len(web.post(ROUTE, json=a).json()["sessions"]) == 1
        desktop.post(ROUTE, json=b)
        key = ("desktop", UUID(b["window"]))
        open_sessions.registry(app).rows[key]["seen"] -= 16
        assert len(web.post(ROUTE, json=a).json()["sessions"]) == 1
        desktop.post(ROUTE, json={**b, "visible": False})
        open_sessions.registry(app).rows[key]["seen"] -= 35
        assert len(web.post(ROUTE, json=a).json()["sessions"]) == 2
        open_sessions.registry(app).rows[key]["seen"] -= 56
        assert len(web.post(ROUTE, json=a).json()["sessions"]) == 1


def test_session_access_and_backend_isolation():
    app = app_for_test()
    with local(app) as web, local(app_for_test()) as other:
        web.post(ROUTE, json=window())
        assert len(other.post(ROUTE, json=window()).json()["sessions"]) == 1
        assert (
            web.post(
                ROUTE, json=window(), headers={"Origin": "https://external.example"}
            ).status_code
            == 403
        )
        assert (
            web.post(ROUTE, json={**window(), "platform": "secret"}).status_code == 422
        )
    with TestClient(app, client=("192.0.2.15", 5163)) as foreign:
        assert foreign.post(ROUTE, json=window()).status_code == 403


def test_pairing_and_revocation_remove_phone(tmp_path, monkeypatch):
    monkeypatch.setattr(companion, "get_config_dir", lambda: tmp_path)
    app = app_for_test()
    with (
        local(app) as pc,
        TestClient(
            app,
            base_url="https://example.test",
            client=("192.0.2.10", 1234),
            headers={"Origin": "https://example.test"},
        ) as phone,
    ):
        pc.headers.update({"Origin": "http://127.0.0.1:8000"})
        desktop = window()
        mobile = {**window(), "platform": "Android"}
        pc.post(ROUTE, json=desktop)
        assert phone.post("/companion/presence", json=mobile).status_code == 401
        code = pc.post("/companion/code").json()["code"]
        assert phone.post("/companion/redeem", json={"code": code}).is_success
        assert (
            len(phone.post("/companion/presence", json=mobile).json()["sessions"]) == 2
        )
        assert pc.post(ROUTE, json=desktop).json()["sessions"][1]["kind"] == "companion"
        assert pc.post("/companion/revoke").is_success
        assert phone.post("/companion/presence", json=mobile).status_code == 401
        assert len(pc.post(ROUTE, json=desktop).json()["sessions"]) == 1
