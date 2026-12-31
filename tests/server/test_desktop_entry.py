"""Keep desktop API routes when the browser chat UI is retired."""

from unittest.mock import MagicMock

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from igris.server.app import create_app  # noqa: E402


def test_api_root_directs_users_to_desktop():
    engine = MagicMock()
    engine.engine_id = "mock"
    engine.list_models.return_value = ["test-model"]
    client = TestClient(create_app(engine, "test-model"))

    response = client.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert "Igris Desktop" in response.text
    assert client.get("/sw.js").status_code == 404
    assert client.get("/assets/app.js").status_code == 404
    assert client.get("/v1/models").json()["object"] == "list"
    assert client.get("/companion").status_code == 200
