"""Thin bridge over the compiled Rust ``igris_rust`` policy helpers.

Every validator prefers the compiled PyO3 extension (`igris_rust`) so script
filenames, automation flags, parameters, SHA-256 digests, and direct chat
command classification execute in memory-safe Rust. A strict Python fallback
keeps unit tests runnable if the native extension is temporarily unavailable.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

try:
    import igris_rust as _rust_mod  # type: ignore[import-not-found]
except Exception:  # pragma: no cover - fallback only when wheel absent
    _rust_mod = None  # type: ignore[assignment]

_REQUIRED_EXPORTS = (
    "validate_script_filename",
    "validate_script_entrypoint_arg",
    "validate_script_param_value",
    "sha256_bytes_hex",
    "classify_igris_command",
)

_ALLOWED_EXTS = (".bat", ".cmd", ".ps1")
_RESERVED_WIN = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)
_SAFE_ARG_RE = re.compile(r"^--igris-[a-z0-9][a-z0-9-]{1,48}$")
_UNSAFE_PARAM_RE = re.compile(r'[&|;<>^%"\'\r\n\x00`$]')


def _rust_fn(name: str) -> Any:
    if _rust_mod is None:
        return None
    return getattr(_rust_mod, name, None)


def rust_backend_active() -> bool:
    """Return True when all script/command policy functions resolve to Rust."""
    return all(callable(_rust_fn(name)) for name in _REQUIRED_EXPORTS)


def validate_script_filename(name: str) -> bool:
    fn = _rust_fn("validate_script_filename")
    if callable(fn):
        return bool(fn(name))
    if not name or len(name) > 160 or name != name.strip() or name.endswith("."):
        return False
    if any(ch in name for ch in ("/", "\\", ":")) or ".." in name:
        return False
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in name):
        return False
    lower = name.lower()
    ext = next((e for e in _ALLOWED_EXTS if lower.endswith(e)), None)
    if ext is None:
        return False
    stem = lower[: -len(ext)]
    return bool(stem) and not stem.endswith((".", " ")) and stem not in _RESERVED_WIN


def validate_script_entrypoint_arg(arg: str) -> bool:
    fn = _rust_fn("validate_script_entrypoint_arg")
    if callable(fn):
        return bool(fn(arg))
    return bool(_SAFE_ARG_RE.fullmatch((arg or "").strip()))


def validate_script_param_value(value: str) -> bool:
    fn = _rust_fn("validate_script_param_value")
    if callable(fn):
        return bool(fn(value))
    trimmed = (value or "").strip()
    return (
        bool(trimmed) and len(trimmed) <= 256 and not _UNSAFE_PARAM_RE.search(trimmed)
    )


def sha256_bytes_hex(data: bytes) -> str:
    fn = _rust_fn("sha256_bytes_hex")
    if callable(fn):
        return str(fn(data))
    return hashlib.sha256(data).hexdigest()


def is_sensitive_path(path: str) -> bool:
    fn = _rust_fn("is_sensitive_file")
    if callable(fn):
        return bool(fn(path))
    from igris.security.file_policy import is_sensitive_file

    return bool(is_sensitive_file(path))


def classify_igris_command(text: str) -> str:
    fn = _rust_fn("classify_igris_command")
    if callable(fn):
        return str(fn(text))
    from igris.functions.command_router import python_classify_fallback

    return python_classify_fallback(text)


__all__ = [
    "classify_igris_command",
    "is_sensitive_path",
    "rust_backend_active",
    "sha256_bytes_hex",
    "validate_script_entrypoint_arg",
    "validate_script_filename",
    "validate_script_param_value",
]
