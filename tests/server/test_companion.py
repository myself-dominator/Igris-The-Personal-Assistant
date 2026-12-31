from __future__ import annotations

from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from igris.server.companion import router
from igris.tasks.store import TaskStore


def test_pairing_shares_activity_without_giving_remote_owner_access(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("IGRIS_HOME", str(tmp_path))
    app = FastAPI()
    app.include_router(router)
    store = app.state.task_store = TaskStore(tmp_path / "tasks.db")
    store.add_task("Sample reminder", notes="Private notes")
    store.record_notification(
        kind="activity",
        title="Sample notification",
        body="Private message body",
        speak_text="Sample notification",
        channels={},
    )
    app.state.job_manager = SimpleNamespace(
        list_jobs=lambda **_: [
            {"title": "Sample job", "status": "completed", "output": "Private output"}
        ],
    )
    app.state.api_key = "test-owner-credential"
    owner = {
        "Origin": "http://127.0.0.1:8000",
        "Authorization": "Bearer test-owner-credential",
    }
    phone_origin = {"Origin": "https://igris.example.test"}

    try:
        with (
            TestClient(
                app, base_url="http://127.0.0.1:8000", client=("127.0.0.1", 10001)
            ) as pc,
            TestClient(
                app, base_url="https://igris.example.test", client=("192.0.2.20", 10002)
            ) as phone,
            TestClient(
                app, base_url="http://igris.example.test", client=("192.0.2.20", 10002)
            ) as insecure,
        ):
            assert "Create pairing code" in pc.get("/companion").text
            assert pc.get("/companion/client.js").status_code == 200
            assert pc.get("/companion/activity").status_code == 401
            assert phone.get("/companion/activity").status_code == 401
            assert (
                phone.post("/companion/code", headers=phone_origin).status_code == 403
            )
            assert (
                phone.post("/companion/revoke", headers=phone_origin).status_code == 403
            )
            assert (
                pc.post(
                    "/companion/code",
                    headers={**owner, "Origin": "https://foreign.test"},
                ).status_code
                == 403
            )
            assert (
                pc.post(
                    "/companion/code", headers={"Origin": owner["Origin"]}
                ).status_code
                == 401
            )

            code = pc.post("/companion/code", headers=owner).json()["code"]
            assert (
                insecure.post(
                    "/companion/redeem",
                    json={"code": code},
                    headers={"Origin": "http://igris.example.test"},
                ).status_code
                == 403
            )
            paired = phone.post(
                "/companion/redeem", json={"code": code}, headers=phone_origin
            )
            assert paired.status_code == 200
            cookies = paired.headers["set-cookie"]
            assert all(
                flag in cookies
                for flag in ("HttpOnly", "Secure", "Path=/companion", "SameSite=strict")
            )
            assert (
                phone.post(
                    "/companion/redeem", json={"code": code}, headers=phone_origin
                ).status_code
                == 401
            )
            assert phone.get("/companion/session").json()["paired"] is True

            visible = phone.get("/companion/activity")
            assert visible.json() == pc.get("/companion/activity", headers=owner).json()
            assert visible.json()["jobs"] == [
                {"title": "Sample job", "status": "completed"}
            ]
            assert visible.json()["tasks"][0]["title"] == "Sample reminder"
            assert visible.json()["notifications"][0]["title"] == "Sample notification"
            assert "Private" not in visible.text
            assert visible.headers["cache-control"] == "no-store"
            assert pc.post("/companion/revoke", headers=owner).status_code == 200
            assert phone.get("/companion/activity").status_code == 401
    finally:
        store.close()
