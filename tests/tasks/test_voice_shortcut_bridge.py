import asyncio

import pytest
from fastapi import HTTPException, Request

from igris.server.tasks_routes import create_tasks_router


def _request(*headers):
    async def receive():
        return await asyncio.Future()

    return Request(
        {
            "type": "http",
            "path": "/",
            "scheme": "http",
            "server": ("127.0.0.1", 8000),
            "client": ("127.0.0.1", 41001),
            "headers": [(b"host", b"127.0.0.1:8000"), *headers],
        },
        receive,
    )


@pytest.mark.asyncio
async def test_windows_shortcut_delivers_once_to_latest_browser_listener():
    routes = {route.name: route.endpoint for route in create_tasks_router().routes}
    native = _request((b"x-igris-hotkey", b"windows"))
    old = (
        await routes["voice_shortcut_events"](_request(), "Ctrl+Alt+O")
    ).body_iterator
    new = (
        await routes["voice_shortcut_events"](_request(), "Ctrl+Alt+I")
    ).body_iterator
    try:
        await anext(old)
        await anext(new)
        assert await routes["configured_voice_shortcut"](native) == {
            "shortcut": "Ctrl+Alt+I"
        }
        assert await routes["trigger_voice_shortcut"](native, "Ctrl+Alt+O") == {
            "delivered": False
        }
        assert await routes["trigger_voice_shortcut"](native, "Ctrl+Alt+I") == {
            "delivered": True
        }
        assert await routes["trigger_voice_shortcut"](native, "Ctrl+Alt+I") == {
            "delivered": False
        }
        event = await asyncio.wait_for(anext(new), 1)
        assert event.startswith("data: ") and event[6:].strip().isdigit()
        with pytest.raises(HTTPException) as error:
            await routes["trigger_voice_shortcut"](
                _request(
                    (b"x-igris-hotkey", b"windows"),
                    (b"origin", b"http://127.0.0.1:5173"),
                ),
                "Ctrl+Alt+I",
            )
        assert error.value.status_code == 403
    finally:
        await new.aclose()
        await old.aclose()
    assert await routes["configured_voice_shortcut"](native) == {"shortcut": None}
