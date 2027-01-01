"""Native Windows toast delivery using Igris's own Desktop AppUserModelId.

Replaces the disabled ``Windows.SystemToast.StartupApp`` sender with a valid
per-user desktop identity (``Igris.Desktop``) registered ONLY under
``HKCU\\Software\\Classes\\AppUserModelId\\Igris.Desktop`` (display metadata
only — never changes Windows notification permissions, Focus Assist, DND, or
privacy settings).

Honors Windows DND / Focus Assist / presentation state via
``shell32.SHQueryUserNotificationState``, checks ``ToastNotifier.Setting``,
deduplicates per notification key to avoid double popups, and returns the
honest dispatch outcome or blocker.
"""

from __future__ import annotations

import base64
import ctypes
import logging
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict

logger = logging.getLogger(__name__)

IGRIS_AUMID = "Igris.Desktop"
IGRIS_DISPLAY_NAME = "Igris"
IGRIS_NOTIFICATION_SCHEME = "igris-notification"
_DEDUP_TTL_SECONDS = 300.0
_DEDUP_LOCK = threading.Lock()
_RECENT_KEYS: Dict[str, float] = {}

# shell32.SHQueryUserNotificationState values
_QUNS_NAMES = {
    1: "QUNS_NOT_PRESENT",
    2: "QUNS_BUSY",
    3: "QUNS_RUNNING_D3D_FULL_SCREEN",
    4: "QUNS_PRESENTATION_MODE",
    5: "QUNS_ACCEPTS_NOTIFICATIONS",
    6: "QUNS_QUIET_TIME",
    7: "QUNS_APP",
}
_QUNS_DND_STATES = frozenset({3, 4, 6})


def ensure_desktop_app_identity(
    *, aumid: str = IGRIS_AUMID, display_name: str = IGRIS_DISPLAY_NAME
) -> Dict[str, Any]:
    """Register Igris's per-user AppUserModelId display metadata in HKCU only.

    Never touches ``Notifications\\Settings``, DND, or Windows privacy settings.
    """
    if sys.platform != "win32":
        return {"registered": False, "status": "skipped_non_windows"}
    try:
        import winreg

        key_path = rf"Software\Classes\AppUserModelId\{aumid}"
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key_path) as key:
            winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, display_name)
            winreg.SetValueEx(key, "ShowInSettings", 0, winreg.REG_DWORD, 1)
        return {"registered": True, "aumid": aumid, "key": rf"HKCU\{key_path}"}
    except OSError as exc:
        return {
            "registered": False,
            "aumid": aumid,
            "error": f"{type(exc).__name__}: {exc}",
        }


def query_user_notification_state() -> Dict[str, Any]:
    """Read Windows notification/DND state via ``SHQueryUserNotificationState``."""
    if sys.platform != "win32":
        return {"code": 0, "name": "non_windows", "dnd_active": False}
    try:
        state = ctypes.c_int(0)
        hr = ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state))
        if hr != 0:
            return {"code": -1, "name": f"hresult_{hr}", "dnd_active": False}
        code = int(state.value)
        return {
            "code": code,
            "name": _QUNS_NAMES.get(code, f"QUNS_{code}"),
            "dnd_active": code in _QUNS_DND_STATES,
        }
    except Exception as exc:
        return {"code": -1, "name": type(exc).__name__, "dnd_active": False}


def _should_skip_duplicate(dedup_key: str) -> bool:
    if not dedup_key:
        return False
    now = time.monotonic()
    with _DEDUP_LOCK:
        expired = [k for k, ts in _RECENT_KEYS.items() if now - ts > _DEDUP_TTL_SECONDS]
        for k in expired:
            _RECENT_KEYS.pop(k, None)
        if dedup_key in _RECENT_KEYS:
            return True
        _RECENT_KEYS[dedup_key] = now
        return False


def clear_toast_dedup_cache() -> None:
    with _DEDUP_LOCK:
        _RECENT_KEYS.clear()


def _notification_url(notification_id: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{12}|[0-9a-f]{32}", notification_id):
        return ""
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, rf"Software\Classes\{IGRIS_NOTIFICATION_SCHEME}"
        ) as key:
            winreg.QueryValueEx(key, "URL Protocol")
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            rf"Software\Classes\{IGRIS_NOTIFICATION_SCHEME}\shell\open\command",
        ) as key:
            command, _ = winreg.QueryValueEx(key, "")
        executable = re.fullmatch(
            r'"([^"\r\n]+\.exe)" "%1"', str(command), re.IGNORECASE
        )
        if executable and Path(executable[1]).is_file():
            return f"{IGRIS_NOTIFICATION_SCHEME}://open/{notification_id}"
    except (ImportError, OSError):
        pass
    return f"http://127.0.0.1:8000/?notification={notification_id}"


def _escape_xml(value: str) -> str:
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", value)
    return (
        cleaned.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&apos;")
    )


def _toast_xml(title: str, body: str, launch: str) -> bytes:
    attrs = (
        f' activationType="protocol" launch="{_escape_xml(launch)}"' if launch else ""
    )
    xml = (
        f"<toast{attrs}>"
        '<visual><binding template="ToastGeneric">'
        f"<text>{_escape_xml(title)}</text>"
        f"<text>{_escape_xml(body)}</text>"
        "</binding></visual>"
        '<audio silent="true" />'
        "</toast>"
    )
    return xml.encode("utf-8")


def send_native_toast(
    title: str,
    body: str,
    *,
    dedup_key: str = "",
    notification_id: str = "",
    aumid: str = IGRIS_AUMID,
    respect_dnd: bool = True,
    timeout_seconds: float = 8.0,
) -> Dict[str, Any]:
    """Dispatch a native Windows toast via Igris's Desktop AppUserModelId.

    Captures the actual ``ToastNotifier.Setting`` result synchronously (bounded
    timeout, ``CREATE_NO_WINDOW``) so callers know whether Windows actually
    accepted the toast, suppressed it for DND, or blocked it by app setting.
    """
    if sys.platform != "win32":
        return {"enabled": False, "status": "skipped_non_windows", "aumid": aumid}

    if dedup_key and _should_skip_duplicate(dedup_key):
        return {"enabled": True, "status": "suppressed_duplicate", "aumid": aumid}

    identity = ensure_desktop_app_identity(aumid=aumid)
    quns = query_user_notification_state()
    if respect_dnd and quns.get("dnd_active"):
        return {
            "enabled": True,
            "status": "suppressed_dnd",
            "aumid": aumid,
            "quns": quns["name"],
            "identity_registered": bool(identity.get("registered")),
        }

    launch = _notification_url(notification_id)
    payload = base64.b64encode(
        _toast_xml(
            (title or IGRIS_DISPLAY_NAME)[:120],
            re.sub(r"\s+", " ", body or "")[:240],
            launch,
        )
    ).decode("ascii")
    safe_aumid = aumid.replace("'", "''")
    ps_script = (
        "$ErrorActionPreference='Stop';"
        "try {"
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, "
        "ContentType = WindowsRuntime] > $null;"
        "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, "
        "ContentType = WindowsRuntime] > $null;"
        "$notifier = [Windows.UI.Notifications.ToastNotificationManager]::"
        f"CreateToastNotifier('{safe_aumid}');"
        "$setting = 'Unknown';"
        "if ($null -ne $notifier.Setting) { $setting = $notifier.Setting.ToString() }"
        "if ($setting -like 'Disabled*') { Write-Output ('SETTING=' + $setting); exit "
        "0 }"
        "$xml = New-Object Windows.Data.Xml.Dom.XmlDocument;"
        f"$xml.LoadXml([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{payload}')));"
        "$toast = [Windows.UI.Notifications.ToastNotification]::new($xml);"
        "$notifier.Show($toast);"
        "Write-Output ('SETTING=' + $setting + ';SHOWN=1');"
        "} catch { Write-Output ('ERROR=' + $_.Exception.GetType().Name + ':' + "
        "$_.Exception.Message); exit 1 }"
    )
    kwargs: Dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

    try:
        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-WindowStyle",
                "Hidden",
                "-Command",
                ps_script,
            ],
            timeout=timeout_seconds,
            **kwargs,
        )
        out = (proc.stdout or "").strip()
        if "SHOWN=1" in out:
            m_s = re.search(r"SETTING=([A-Za-z0-9_]+)", out)
            return {
                "enabled": True,
                "status": "delivered_native",
                "aumid": aumid,
                "setting": m_s.group(1) if m_s else "Unknown",
                "quns": quns["name"],
                "identity_registered": bool(identity.get("registered")),
            }
        m_setting = re.search(r"SETTING=([A-Za-z0-9_]+)", out)
        if m_setting:
            setting = m_setting.group(1)
            return {
                "enabled": True,
                "status": "blocked_by_windows_setting",
                "aumid": aumid,
                "setting": setting,
                "quns": quns["name"],
                "identity_registered": bool(identity.get("registered")),
            }
        return {
            "enabled": True,
            "status": "error",
            "aumid": aumid,
            "error": (out or (proc.stderr or "").strip() or f"exit_{proc.returncode}")[
                :200
            ],
            "quns": quns["name"],
        }
    except subprocess.TimeoutExpired:
        return {
            "enabled": True,
            "status": "timeout",
            "aumid": aumid,
            "quns": quns["name"],
        }
    except Exception as exc:
        logger.debug("Native Windows toast failed: %s", exc)
        return {
            "enabled": True,
            "status": "error",
            "aumid": aumid,
            "error": type(exc).__name__,
        }


__all__ = [
    "IGRIS_AUMID",
    "IGRIS_DISPLAY_NAME",
    "clear_toast_dedup_cache",
    "ensure_desktop_app_identity",
    "query_user_notification_state",
    "send_native_toast",
]
