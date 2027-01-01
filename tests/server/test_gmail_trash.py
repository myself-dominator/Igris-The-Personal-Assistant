"""Trash requests bind a single message and consume one local approval."""

from unittest.mock import Mock

import pytest

pytest.importorskip("fastapi")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from igris.connectors import gmail, store  # noqa: E402
from igris.server import connectors_router  # noqa: E402
from igris.server.approval_routes import router as approval_router  # noqa: E402
from igris.tools.approval_store import ApprovalStore  # noqa: E402

_DESKTOP = {
    "X-Igris-Client": "desktop",
    "Origin": "http://tauri.localhost",
    "Sec-Fetch-Site": "cross-site",
}


def test_gmail_trash_requires_one_approval(tmp_path, monkeypatch):
    mailbox = Mock()
    mailbox.is_connected.return_value = True
    mailbox.prepare_trash.return_value = ("mail@example.com", "123abc", "Receipt")
    monkeypatch.setattr(
        connectors_router, "_ensure_connectors_registered", lambda: None
    )
    monkeypatch.setitem(connectors_router._instances, "gmail", mailbox)
    monkeypatch.setattr(gmail, "GmailConnector", lambda: mailbox)
    index = Mock()
    index.return_value.__enter__.return_value = Mock()
    monkeypatch.setattr(store, "KnowledgeStore", index)

    approval_store = ApprovalStore(tmp_path / "approvals.db")
    try:
        app = FastAPI()
        app.state.task_approval_store = approval_store
        app.include_router(connectors_router.create_connectors_router())
        app.include_router(approval_router)
        client = TestClient(
            app,
            base_url="http://127.0.0.1:8000",
            client=("127.0.0.1", 50000),
        )
        path = "/v1/connectors/gmail/trash-request"
        body = {"query": "from:sender@example.com subject:receipt"}
        assert client.post(path, json=body).status_code == 403
        mailbox.prepare_trash.assert_not_called()

        queued = client.post(path, headers=_DESKTOP, json=body)
        assert queued.status_code == 200
        mailbox.trash_confirmed.assert_not_called()

        approve = f"/v1/approvals/{queued.json()['approval_id']}/approve"
        assert client.post(approve, headers=_DESKTOP).status_code == 200
        assert client.post(approve, headers=_DESKTOP).status_code == 409
        mailbox.trash_confirmed.assert_called_once_with("mail@example.com", "123abc")
        index.return_value.__enter__.return_value.delete.assert_called_once_with(
            "gmail:123abc"
        )
    finally:
        approval_store.close()


def test_gmail_trash_checks_account_with_the_same_token(monkeypatch):
    get_address = Mock(return_value="different@example.com")
    trash = Mock()
    monkeypatch.setattr(gmail, "_gmail_mailbox_address", get_address)
    monkeypatch.setattr(gmail, "_gmail_api_trash_message", trash)

    with pytest.raises(ValueError, match="account changed"):
        gmail._trash_on_confirmed_mailbox("synthetic", "original@example.com", "a1")
    trash.assert_not_called()

    get_address.return_value = "original@example.com"
    gmail._trash_on_confirmed_mailbox("synthetic", "original@example.com", "a1")
    trash.assert_called_once_with("synthetic", "a1")


def test_gmail_trash_rejects_multiple_matches(monkeypatch):
    response = Mock()
    response.json.return_value = {"messages": [{"id": "a1"}], "nextPageToken": "next"}
    monkeypatch.setattr(gmail, "_gmail_get", Mock(return_value=response))
    monkeypatch.setattr(
        gmail, "_gmail_mailbox_address", lambda _token: "mail@example.com"
    )

    with pytest.raises(ValueError, match="Several Gmail messages"):
        gmail._trash_message_candidate("synthetic", "subject:receipt", "")
