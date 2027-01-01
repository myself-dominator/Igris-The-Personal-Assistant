from fastapi import FastAPI
from fastapi.testclient import TestClient

from igris.server import chat_history


def test_shared_chats_merge_across_sessions_and_respect_deletion(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_history, "get_config_dir", lambda: tmp_path)
    invalidations = []
    monkeypatch.setattr(
        chat_history, "_notify_chat_history_changed", lambda: invalidations.append(True)
    )
    app = FastAPI()
    app.include_router(chat_history.router)

    route = "/v1/chat-history"
    kwargs = {
        "base_url": "http://127.0.0.1:8000",
        "client": ("127.0.0.1", 49152),
    }
    browser = {"X-Igris-Client": "web", "Origin": "http://127.0.0.1:5173"}
    desktop = {
        "X-Igris-Client": "desktop",
        "Origin": "http://tauri.localhost",
        "Sec-Fetch-Site": "cross-site",
    }
    original = {
        "title": "First test chat",
        "model": "test-model",
        "createdAt": 1,
        "updatedAt": 2,
        "messages": [
            {"id": "question", "role": "user", "content": "Question", "timestamp": 1}
        ],
    }

    with (
        TestClient(app, headers=browser, **kwargs) as first,
        TestClient(app, headers=desktop, **kwargs) as second,
    ):
        assert first.put(route + "/example", json=original).status_code == 200
        changes = second.get(route).json()["changes"]
        revision = changes[0]["revision"]
        assert changes[0]["conversation"]["messages"][0]["content"] == "Question"

        answer = {
            **original,
            "updatedAt": 3,
            "messages": [
                {
                    "id": "answer",
                    "role": "assistant",
                    "content": "Answer",
                    "timestamp": 2,
                    "audio": {"url": "blob:browser-only"},
                }
            ],
        }
        assert second.put(route + "/example", json=answer).status_code == 200
        stale = {**original, "import_only": True}
        assert first.put(route + "/example", json=stale).status_code == 200
        changed = first.get(route, params={"after": revision}).json()["changes"]
        messages = changed[0]["conversation"]["messages"]
        assert [message["content"] for message in messages] == ["Question", "Answer"]
        assert "audio" not in messages[1]
        renamed = {
            **original,
            "title": "Renamed in desktop",
            "updatedAt": 10,
            "messages": [],
        }
        assert second.put(route + "/example", json=renamed).status_code == 200
        assert first.put(route + "/example", json=original).status_code == 200
        revised = first.get(route).json()["changes"][0]["conversation"]
        assert revised["title"] == "Renamed in desktop"
        assert len(revised["messages"]) == 2
        assert len(invalidations) == 3
        assert second.delete(route + "/example").status_code == 200
        assert first.put(route + "/example", json=stale).json()["ignored"]
        assert first.get(route).json()["changes"][0]["conversation"] is None

        assert first.put(route + "/other", json=original).status_code == 200
        assert second.delete(route).status_code == 200
        assert first.put(route + "/unseen-old-chat", json=stale).json()["ignored"]
        assert all(
            row["conversation"] is None for row in first.get(route).json()["changes"]
        )


def test_name_is_shared_and_history_rejects_untrusted_clients(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_history, "get_config_dir", lambda: tmp_path)
    app = FastAPI()
    app.include_router(chat_history.router)
    route = "/v1/chat-history"
    rename = route + "/profile/rename"
    safe = {"X-Igris-Client": "web", "Origin": "http://127.0.0.1:5173"}
    kwargs = {"base_url": "http://127.0.0.1:8000", "client": ("127.0.0.1", 49152)}

    with TestClient(app, **kwargs) as client:
        assert client.get(route).status_code == 403
        assert (
            client.get(
                route, headers={**safe, "Origin": "http://localhost:3000"}
            ).status_code
            == 403
        )
        assert (
            client.get(
                route, headers={**safe, "Origin": "https://wrong.invalid"}
            ).status_code
            == 403
        )
        assert client.get(route, headers=safe).json()["assistant_name"] == "Igris"
        assert client.post(
            rename, headers=safe, json={"text": "Rename yourself to Nova."}
        ).json() == {
            "assistant_name": "Nova",
        }
        assert (
            client.post(
                rename, headers=safe, json={"text": "Rename yourself to A\nSecond line"}
            ).status_code
            == 422
        )
        assert client.get(route, headers=safe).json()["assistant_name"] == "Nova"

    with TestClient(
        app, base_url=kwargs["base_url"], client=("192.0.2.5", 12345)
    ) as remote:
        assert remote.get(route, headers=safe).status_code == 403
