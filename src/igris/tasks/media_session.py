"""Opt-in media session pause/resume for important spoken alerts.

Only pauses uniquely identified, explicitly whitelisted standalone media
players when no call, conferencing, or browser session is active. Resumes only
the exact sessions Igris paused, and only while they remain paused with the
same identity. Global device mute and volume are never touched.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
from typing import Any, Callable, Dict, List, Literal, Optional, Sequence

logger = logging.getLogger(__name__)

MediaClass = Literal["allowed_media", "call_excluded", "unknown"]

_DBUS_NAME_RE = re.compile(r"^[A-Za-z0-9_.:-]+$")
_FP_HEX_RE = re.compile(r"^[0-9a-f]{64}$")

# Conservative allowlist of standalone music/media players (case-insensitive).
_ALLOWED_PLAYER_KEYWORDS: tuple[str, ...] = (
    "spotify",
    "vlc",
    "wmplayer",
    "microsoft.zunemusic",
    "zunemusic",
    "groove",
    "applemusic",
    "itunes",
    "foobar2000",
    "audacious",
    "rhythmbox",
    "clementine",
    "strawberry",
    "elisa",
    "lollypop",
    "mpv",
    "mpd",
    "tidal",
    "deezer",
    "youtubemusic",
    "youtube music",
)

# Explicit call, conferencing, chat, capture, and browser denylist.
# Checked before allowlist so a call or browser can never be paused.
_EXCLUDED_SUBSTRINGS: tuple[str, ...] = (
    "teams",
    "zoom",
    "discord",
    "slack",
    "googlemeet",
    "google.meet",
    "meet.google",
    "webex",
    "skype",
    "whatsapp",
    "telegram",
    "signal",
    "facetime",
    "yourphone",
    "voicecall",
    "streamlabs",
    "jitsi",
    "ringcentral",
    "chrome",
    "chromium",
    "msedge",
    "microsoftedge",
    "firefox",
    "mozilla",
    "brave",
    "opera",
    "vivaldi",
    "safari",
    "waterfox",
    "librewolf",
    "torbrowser",
    "browser",
    "webview",
)

_EXCLUDED_SHORT_TOKEN_RE = re.compile(
    r"(?<![a-z0-9])(?:edge|arc|zen|obs\d*|phone|calling)(?![a-z0-9])"
)

# Static PowerShell scripts: OS identifiers and fingerprints are passed strictly
# via process environment variables (base64 for opaque IDs), never interpolated
# into PowerShell source code.
_WINRT_SMTC_MANAGER_TYPE = (
    "Windows.Media.Control.GlobalSystemMediaTransportControlsSessionManager,"
    " Windows.Media.Control, ContentType=WindowsRuntime"
)
_WINRT_SMTC_PROPS_TYPE = (
    "Windows.Media.Control.GlobalSystemMediaTransportControlsSessionMediaProperties,"
    " Windows.Media.Control, ContentType=WindowsRuntime"
)

_WINDOWS_WINRT_PREAMBLE = (
    r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$script:MgrType = [Type]::GetType('"""
    + _WINRT_SMTC_MANAGER_TYPE
    + r"""', $true)
$script:PropsType = [Type]::GetType('"""
    + _WINRT_SMTC_PROPS_TYPE
    + r"""', $true)
$script:AsTaskGeneric = (
    [System.WindowsRuntimeSystemExtensions].GetMethods() |
    Where-Object {
        $_.Name -eq 'AsTask' -and
        $_.IsGenericMethodDefinition -and
        $_.GetParameters().Count -eq 1 -and
        $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    } |
    Select-Object -First 1
)
if ($null -eq $script:AsTaskGeneric) {
    throw 'WinRT generic AsTask overload not available'
}
function Await-WinRT {
    param([object]$Operation, [Type]$ResultType)
    $task = $script:AsTaskGeneric.MakeGenericMethod($ResultType).Invoke(
        $null, @($Operation)
    )
    return $task.GetAwaiter().GetResult()
}
function Get-SessionFingerprint {
    param([object]$Session, [string]$SessionId)
    try {
        $props = Await-WinRT ($Session.TryGetMediaPropertiesAsync()) $script:PropsType
        if ($null -eq $props) { return '' }
        $raw = (@(
            $SessionId,
            [string]$props.Title,
            [string]$props.Artist,
            [string]$props.AlbumTitle
        ) -join "`0")
        $bytes = [Text.Encoding]::UTF8.GetBytes($raw)
        $sha = [System.Security.Cryptography.SHA256]::Create()
        try {
            $hash = $sha.ComputeHash($bytes)
        } finally {
            $sha.Dispose()
        }
        return ([BitConverter]::ToString($hash)).Replace('-', '').ToLowerInvariant()
    } catch {
        return ''
    }
}
$mgr = Await-WinRT ($script:MgrType::RequestAsync()) $script:MgrType
"""
)

_WINDOWS_LIST_PS = (
    _WINDOWS_WINRT_PREAMBLE
    + r"""
$sessions = @()
foreach ($s in $mgr.GetSessions()) {
    $sid = [string]$s.SourceAppUserModelId
    if ([string]::IsNullOrEmpty($sid)) { continue }
    $info = $s.GetPlaybackInfo()
    $controls = $info.Controls
    $sessions += [PSCustomObject]@{
        id = $sid
        status = [string]$info.PlaybackStatus
        pause_enabled = [bool]($null -ne $controls -and $controls.IsPauseEnabled)
        play_enabled = [bool]($null -ne $controls -and $controls.IsPlayEnabled)
        fingerprint = (Get-SessionFingerprint -Session $s -SessionId $sid)
    }
}
if ($sessions.Count -eq 0) {
    '[]'
} else {
    ConvertTo-Json -InputObject @($sessions) -Compress
}
"""
)

_WINDOWS_ACTION_PS = (
    _WINDOWS_WINRT_PREAMBLE
    + r"""
$action = [string]$env:IGRIS_MEDIA_ACTION
if ($action -ne 'Pause' -and $action -ne 'Play') { 'False'; exit 0 }
$targetB64 = [string]$env:IGRIS_MEDIA_TARGET_B64
$expectedFp = [string]$env:IGRIS_MEDIA_EXPECT_FP
if ([string]::IsNullOrEmpty($targetB64)) { 'False'; exit 0 }
try {
    $targetBytes = [Convert]::FromBase64String($targetB64)
    $targetId = [Text.Encoding]::UTF8.GetString($targetBytes)
} catch {
    'False'; exit 0
}
if ([string]::IsNullOrEmpty($targetId)) { 'False'; exit 0 }
$matches = @()
foreach ($s in $mgr.GetSessions()) {
    if ([string]::Equals(
        [string]$s.SourceAppUserModelId,
        $targetId,
        [StringComparison]::Ordinal
    )) {
        $matches += $s
    }
}
if ($matches.Count -ne 1) { 'False'; exit 0 }
$target = $matches[0]
$info = $target.GetPlaybackInfo()
$controls = $info.Controls
if ($null -eq $controls) { 'False'; exit 0 }
$status = [string]$info.PlaybackStatus
if ($action -eq 'Pause') {
    if ($status -ne 'Playing' -or -not $controls.IsPauseEnabled) { 'False'; exit 0 }
    if (-not [string]::IsNullOrEmpty($expectedFp)) {
        $fp = Get-SessionFingerprint -Session $target -SessionId $targetId
        if ($fp -ne $expectedFp) { 'False'; exit 0 }
    }
    $ok = Await-WinRT ($target.TryPauseAsync()) ([bool])
} else {
    if ($status -ne 'Paused' -or -not $controls.IsPlayEnabled) { 'False'; exit 0 }
    if ([string]::IsNullOrEmpty($expectedFp)) { 'False'; exit 0 }
    $fp = Get-SessionFingerprint -Session $target -SessionId $targetId
    if ($fp -ne $expectedFp) { 'False'; exit 0 }
    $ok = Await-WinRT ($target.TryPlayAsync()) ([bool])
}
if ($ok) { 'True' } else { 'False' }
"""
)


def _hash_fields(*parts: str) -> str:
    payload = "\0".join(parts).encode("utf-8", errors="replace")
    return hashlib.sha256(payload).hexdigest()


def _is_excluded_label(text: str) -> bool:
    normalized = (text or "").strip().casefold()
    if not normalized:
        return False
    return any(k in normalized for k in _EXCLUDED_SUBSTRINGS) or bool(
        _EXCLUDED_SHORT_TOKEN_RE.search(normalized)
    )


def classify_media_session(session_id: str, *, process: str = "") -> MediaClass:
    """Classify a media session identifier (and optional process name).

    Denylist checks run first across both *session_id* and *process* so a call,
    conferencing app, or browser can never be paused even if its label also
    contains a media keyword.
    """
    normalized = (session_id or "").strip().casefold()
    if not normalized:
        return "unknown"
    if _is_excluded_label(normalized) or _is_excluded_label(process):
        return "call_excluded"
    if any(keyword in normalized for keyword in _ALLOWED_PLAYER_KEYWORDS):
        return "allowed_media"
    return "unknown"


_POWERSHELL_PATHS: Dict[str, str] = {
    drive: f"{drive}:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe"
    for drive in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
}


def _resolve_powershell() -> Optional[str]:
    """Return a validated canonical Windows PowerShell path without env taint."""
    system_root = os.environ.get("SystemRoot", "").strip()
    if len(system_root) == 10 and system_root[1:].casefold() == r":\windows":
        candidate = _POWERSHELL_PATHS.get(system_root[0].upper())
        if candidate and os.path.isfile(candidate):
            return candidate
    default = _POWERSHELL_PATHS["C"]
    return default if os.path.isfile(default) else None


def _run_hidden_powershell(
    script: str,
    *,
    env_extra: Optional[Dict[str, str]] = None,
    timeout: float = 6.0,
) -> Optional[str]:
    if sys.platform != "win32":
        return None
    powershell = _resolve_powershell()
    if not powershell:
        return None
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    env = dict(os.environ)
    if env_extra:
        env.update(env_extra)
    try:
        result = subprocess.run(
            [
                powershell,
                "-NoProfile",
                "-NonInteractive",
                "-EncodedCommand",
                encoded,
            ],
            text=True,
            capture_output=True,
            env=env,
            timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0 or result.stderr.strip():
        return None
    return result.stdout.strip()


def _validate_fingerprint(fingerprint: str) -> str:
    cleaned = (fingerprint or "").strip().lower()
    return cleaned if _FP_HEX_RE.fullmatch(cleaned) else ""


def _windows_action_env(
    session_id: str,
    action: Literal["Pause", "Play"],
    expected_fingerprint: str = "",
) -> Dict[str, str]:
    if action not in ("Pause", "Play"):
        raise ValueError(f"Unsupported media action: {action!r}")
    if not session_id:
        raise ValueError("Media session ID must not be empty")
    target_b64 = base64.b64encode(session_id.encode("utf-8")).decode("ascii")
    return {
        "IGRIS_MEDIA_ACTION": action,
        "IGRIS_MEDIA_TARGET_B64": target_b64,
        "IGRIS_MEDIA_EXPECT_FP": _validate_fingerprint(expected_fingerprint),
    }


def _default_list_sessions() -> List[Dict[str, Any]]:
    if sys.platform == "win32":
        raw = _run_hidden_powershell(_WINDOWS_LIST_PS)
        if not raw:
            return []
        try:
            parsed = json.loads(raw)
        except ValueError:
            return []
        items = parsed if isinstance(parsed, list) else [parsed]
        out: List[Dict[str, Any]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            sid = str(item.get("id") or "")
            status = str(item.get("status") or "").strip()
            if not sid:
                continue
            out.append(
                {
                    "id": sid,
                    "status": status,
                    "pause_enabled": bool(item.get("pause_enabled")),
                    "play_enabled": bool(item.get("play_enabled")),
                    "fingerprint": _validate_fingerprint(
                        str(item.get("fingerprint") or "")
                    ),
                }
            )
        return out
    if sys.platform == "linux":
        return _list_linux_mpris_sessions()
    return []


def _busctl_get_property(busctl: str, target: str, prop: str) -> Any:
    result = subprocess.run(
        [
            busctl,
            "--user",
            "--json=short",
            "get-property",
            "--",
            target,
            "/org/mpris/MediaPlayer2",
            "org.mpris.MediaPlayer2.Player",
            prop,
        ],
        check=True,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=2,
    )
    payload = json.loads(result.stdout)
    if not isinstance(payload, dict) or "data" not in payload:
        return None
    return payload["data"]


def _mpris_metadata_fingerprint(bus_name: str, metadata: Any) -> str:
    if not isinstance(metadata, dict):
        return ""

    def _unpack(key: str) -> str:
        val = metadata.get(key)
        if isinstance(val, dict) and "data" in val:
            val = val["data"]
        if isinstance(val, list):
            return ",".join(str(x) for x in val)
        return str(val) if val is not None else ""

    return _hash_fields(
        bus_name,
        _unpack("mpris:trackid"),
        _unpack("xesam:title"),
        _unpack("xesam:artist"),
        _unpack("xesam:album"),
    )


def _list_linux_mpris_sessions() -> List[Dict[str, Any]]:
    busctl = shutil.which("busctl")
    if not busctl:
        return []
    try:
        listed = subprocess.run(
            [busctl, "--user", "--json=short", "list"],
            check=True,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=3,
        )
        entries = json.loads(listed.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    if not isinstance(entries, list):
        return []
    sessions: List[Dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("name") or "")
        if not name.startswith("org.mpris.MediaPlayer2."):
            continue
        if not _DBUS_NAME_RE.fullmatch(name):
            continue
        # Never activate dormant services or treat unowned activatable names as playing.
        connection = entry.get("connection")
        pid = entry.get("pid")
        if connection == "(activatable)" or pid is None:
            continue
        process = str(entry.get("process") or "")
        target = (
            str(connection)
            if isinstance(connection, str)
            and connection.startswith(":")
            and _DBUS_NAME_RE.fullmatch(connection)
            else name
        )
        try:
            status = str(
                _busctl_get_property(busctl, target, "PlaybackStatus") or "Unknown"
            )
            can_pause = _busctl_get_property(busctl, target, "CanPause")
            can_play = _busctl_get_property(busctl, target, "CanPlay")
        except (OSError, subprocess.SubprocessError, ValueError):
            sessions.append(
                {
                    "id": name,
                    "process": process,
                    "owner": target,
                    "pid": pid,
                    "status": "Unknown",
                    "pause_enabled": False,
                    "play_enabled": False,
                    "fingerprint": "",
                }
            )
            continue
        try:
            metadata = _busctl_get_property(busctl, target, "Metadata")
            fingerprint = _mpris_metadata_fingerprint(name, metadata)
        except (OSError, subprocess.SubprocessError, ValueError):
            fingerprint = ""
        sessions.append(
            {
                "id": name,
                "process": process,
                "owner": target,
                "pid": pid,
                "status": status,
                "pause_enabled": can_pause is True,
                "play_enabled": can_play is True,
                "fingerprint": fingerprint,
            }
        )
    return sessions


def _default_pause_session(
    session_id: str,
    *,
    expected_fingerprint: str = "",
    target_owner: str = "",
) -> bool:
    if sys.platform == "win32":
        env_extra = _windows_action_env(session_id, "Pause", expected_fingerprint)
        return _run_hidden_powershell(_WINDOWS_ACTION_PS, env_extra=env_extra) == "True"
    if sys.platform == "linux":
        return _linux_mpris_call(target_owner or session_id, "Pause")
    return False


def _default_resume_session(
    session_id: str,
    *,
    expected_fingerprint: str = "",
    target_owner: str = "",
) -> bool:
    if sys.platform == "win32":
        env_extra = _windows_action_env(session_id, "Play", expected_fingerprint)
        return _run_hidden_powershell(_WINDOWS_ACTION_PS, env_extra=env_extra) == "True"
    if sys.platform == "linux":
        return _linux_mpris_call(target_owner or session_id, "Play")
    return False


def _linux_mpris_call(target: str, method: Literal["Pause", "Play"]) -> bool:
    if not _DBUS_NAME_RE.fullmatch(target or ""):
        return False
    if not (target.startswith("org.mpris.MediaPlayer2.") or target.startswith(":")):
        return False
    busctl = shutil.which("busctl")
    if not busctl:
        return False
    try:
        result = subprocess.run(
            [
                busctl,
                "--user",
                "call",
                "--",
                target,
                "/org/mpris/MediaPlayer2",
                "org.mpris.MediaPlayer2.Player",
                method,
            ],
            check=False,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=3,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def _call_action(
    fn: Callable[..., bool],
    session_id: str,
    *,
    expected_fingerprint: str,
    target_owner: str,
) -> bool:
    if fn in (_default_pause_session, _default_resume_session):
        return fn(
            session_id,
            expected_fingerprint=expected_fingerprint,
            target_owner=target_owner,
        )
    return fn(session_id)


class MediaSessionController:
    """Pauses uniquely identified allowed players; resumes only what Igris paused."""

    def __init__(
        self,
        *,
        list_fn: Optional[Callable[[], Sequence[Dict[str, Any]]]] = None,
        pause_fn: Optional[Callable[..., bool]] = None,
        resume_fn: Optional[Callable[..., bool]] = None,
    ) -> None:
        self._list_fn = list_fn or _default_list_sessions
        self._pause_fn = pause_fn or _default_pause_session
        self._resume_fn = resume_fn or _default_resume_session
        self._lock = threading.Lock()
        self._paused_snapshots: Dict[str, Dict[str, Any]] = {}

    def _safe_list(self) -> Optional[List[Dict[str, Any]]]:
        try:
            raw = list(self._list_fn() or ())
        except Exception:
            logger.debug("Media session listing failed", exc_info=True)
            return None
        return [item for item in raw if isinstance(item, dict)]

    def pause_supported_playing(self) -> List[str]:
        """Pause unique whitelisted playing sessions if no call/browser is playing.

        Returns the exact ordered list of session identifiers paused by Igris.
        """
        sessions = self._safe_list()
        if not sessions:
            return []

        id_counts: Dict[str, int] = {}
        for session in sessions:
            sid = str(session.get("id") or "")
            if sid:
                id_counts[sid] = id_counts.get(sid, 0) + 1

        candidates: List[Dict[str, Any]] = []
        for session in sessions:
            status = str(session.get("status") or "").strip().casefold()
            if status != "playing":
                continue
            sid = str(session.get("id") or "")
            process = str(session.get("process") or "")
            classification = classify_media_session(sid, process=process)
            if classification == "call_excluded":
                # Never pause music while a call, conferencing app, or browser plays.
                return []
            if classification != "allowed_media":
                continue
            # Ambiguous duplicate session IDs fail closed.
            if id_counts.get(sid, 0) != 1:
                continue
            # Unsupported pause control fails closed when reported.
            if session.get("pause_enabled") is False:
                continue
            # Real OS backends always populate fingerprint; refuse blank if key exists.
            if "fingerprint" in session and not _validate_fingerprint(
                str(session.get("fingerprint") or "")
            ):
                continue
            candidates.append(session)

        paused: List[str] = []
        for session in candidates:
            sid = str(session["id"])
            fingerprint = _validate_fingerprint(str(session.get("fingerprint") or ""))
            owner = str(session.get("owner") or "")
            pid = session.get("pid")
            try:
                ok = _call_action(
                    self._pause_fn,
                    sid,
                    expected_fingerprint=fingerprint,
                    target_owner=owner,
                )
            except Exception:
                logger.debug("Could not pause a media session")
                continue
            if ok:
                paused.append(sid)
                with self._lock:
                    self._paused_snapshots[sid] = {
                        "fingerprint": fingerprint,
                        "owner": owner,
                        "pid": pid,
                    }
        return paused

    def resume_sessions(self, session_ids: Sequence[str]) -> List[str]:
        """Resume only sessions Igris paused that remain paused and unchanged."""
        if not session_ids:
            return []
        sessions = self._safe_list()
        if sessions is None:
            return []

        id_counts: Dict[str, int] = {}
        by_id: Dict[str, Dict[str, Any]] = {}
        for session in sessions:
            sid = str(session.get("id") or "")
            if sid:
                id_counts[sid] = id_counts.get(sid, 0) + 1
                by_id[sid] = session

        resumed: List[str] = []
        seen: set[str] = set()
        for session_id in session_ids:
            if not session_id or session_id in seen:
                continue
            seen.add(session_id)
            with self._lock:
                snapshot = self._paused_snapshots.pop(session_id, None)
            if snapshot is None:
                continue
            if id_counts.get(session_id, 0) != 1:
                continue
            current = by_id.get(session_id)
            if current is None:
                continue
            process = str(current.get("process") or "")
            if classify_media_session(session_id, process=process) != "allowed_media":
                continue
            status = str(current.get("status") or "").strip().casefold()
            if status != "paused":
                continue
            if current.get("play_enabled") is False:
                continue
            expected_fp = snapshot.get("fingerprint") or ""
            if expected_fp:
                current_fp = _validate_fingerprint(
                    str(current.get("fingerprint") or "")
                )
                if current_fp != expected_fp:
                    continue
            expected_owner = snapshot.get("owner") or ""
            if expected_owner and str(current.get("owner") or "") != expected_owner:
                continue
            expected_pid = snapshot.get("pid")
            if expected_pid is not None and current.get("pid") != expected_pid:
                continue
            try:
                ok = _call_action(
                    self._resume_fn,
                    session_id,
                    expected_fingerprint=expected_fp,
                    target_owner=expected_owner,
                )
            except Exception:
                logger.debug("Could not resume a media session")
                continue
            if ok:
                resumed.append(session_id)
        return resumed
