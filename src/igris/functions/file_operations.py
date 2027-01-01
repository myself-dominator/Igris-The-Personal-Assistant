"""Exact-path file creation (no overwrite) and precise editing with readback.

Reuses Igris's existing ``security.allowed_dirs``, ``is_sensitive_file``,
reparse/junction protection, encoding/BOM/CRLF preservation, and atomic
``ReplaceFileW`` helpers from ``igris.tools.file_edit`` — OS file APIs only,
zero desktop automation or shell invocation.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from igris.functions.rust_bridge import is_sensitive_path, sha256_bytes_hex
from igris.security.file_policy import is_sensitive_file
from igris.tools._paths import resolve_allowed_dirs
from igris.tools.file_edit import (
    _atomic_write_bytes,
    _detect_encoding_and_bom,
    _dominant_eol,
    _has_reparse_ancestor,
    _is_locked_error,
    _is_symlink_or_reparse,
    _line_body_and_eol,
    _split_lines_exact,
    _stat_identity,
    _validate_single_line,
)

_MAX_CREATE_BYTES = 1_048_576
_MAX_EDIT_BYTES = 10_485_760

_CREATE_FILE_RE = re.compile(
    r"""^(?:(?:hey|hi|hello)\s+)?(?:igris|jarvis)[,:\s]*(?:please\s+)?"""
    r"""(?:create|make|new)\s+(?:a\s+)?file\s+(?:"([^"]+)"|'([^']+)'|([A-Za-z]:\\[^\s]+))\s+"""
    r"""(?:with\s+(?:content|text)\s+|containing\s+)(?:"([^"]*)"|'([^']*)'|(.+))$""",
    re.IGNORECASE | re.DOTALL,
)
_CREATE_FILE_NOLEAD_RE = re.compile(
    r"""^(?:create|make|new)\s+(?:a\s+)?file\s+(?:"([^"]+)"|'([^']+)'|([A-Za-z]:\\[^\s]+))\s+"""
    r"""(?:with\s+(?:content|text)\s+|containing\s+)(?:"([^"]*)"|'([^']*)'|(.+))$""",
    re.IGNORECASE | re.DOTALL,
)
_CREATE_EMPTY_FILE_RE = re.compile(
    r"""^(?:(?:(?:hey|hi|hello)\s+)?(?:igris|jarvis)[,:\s]*(?:please\s+)?)?"""
    r"""(?:create|make|new)\s+(?:an?\s+)?(?:empty\s+)?file\s+(?:"([^"]+)"|'([^']+)'|([A-Za-z]:\\[^\s]+))[.!]?$""",
    re.IGNORECASE,
)
_REPLACE_FILE_RE = re.compile(
    r"""^(?:(?:(?:hey|hi|hello)\s+)?(?:igris|jarvis)[,:\s]*(?:please\s+)?)?"""
    r"""(?:edit\s+(?:the\s+)?file\s+(?:"([^"]+)"|'([^']+)'|([A-Za-z]:\\[^\s]+))\s+)?"""
    r"""replace\s+(?:"([^"]+)"|'([^']+)')\s+with\s+(?:"([^"]*)"|'([^']*)')"""
    r"""(?:\s+in\s+(?:"([^"]+)"|'([^']+)'|([A-Za-z]:\\[^\s]+)))?[.!]?$""",
    re.IGNORECASE | re.DOTALL,
)
_LINE_OP_RE = re.compile(
    r"""^(?:(?:(?:hey|hi|hello)\s+)?(?:igris|jarvis)[,:\s]*(?:please\s+)?)?"""
    r"""(add|remove)\s+(?:the\s+|this\s+)?line\s+(?:"([^"]+)"|'([^']+)')\s+"""
    r"""(?:to|in|into|from)\s+(?:"([^"]+)"|'([^']+)'|([A-Za-z]:\\[^\s]+))[.!]?$""",
    re.IGNORECASE,
)


def _validate_target_path(
    raw_path: str, *, allowed_dirs: Optional[List[str]] = None, must_exist: bool
) -> Tuple[Optional[Path], Optional[Dict[str, Any]]]:
    text = (raw_path or "").strip()
    if not text or "\x00" in text:
        return None, {
            "ok": False,
            "status": "invalid_path",
            "message": "Provide a valid absolute file path.",
        }
    if text.startswith("\\\\") or text.startswith("//"):
        return None, {
            "ok": False,
            "status": "blocked_path",
            "message": "Network/UNC paths are not allowed.",
        }
    candidate = Path(text)
    if not candidate.is_absolute():
        return None, {
            "ok": False,
            "status": "ambiguous_path",
            "message": f"Path must be explicit and absolute (got {text!r}).",
        }
    if is_sensitive_file(candidate) or is_sensitive_path(str(candidate)):
        return None, {
            "ok": False,
            "status": "sensitive_file",
            "message": "Access denied: sensitive file path.",
        }
    resolved_roots = [Path(d).resolve() for d in resolve_allowed_dirs(allowed_dirs)]
    if _has_reparse_ancestor(candidate, resolved_roots):
        return None, {
            "ok": False,
            "status": "reparse_blocked",
            "message": "Symlinks and NTFS junctions are blocked.",
        }
    try:
        resolved = candidate.resolve(strict=must_exist)
    except FileNotFoundError:
        return None, {
            "ok": False,
            "status": "not_found",
            "message": f"File not found: {candidate}",
        }
    except OSError as exc:
        return None, {
            "ok": False,
            "status": "invalid_path",
            "message": f"Cannot resolve path: {exc}",
        }

    if resolved_roots and not any(
        resolved == root or resolved.is_relative_to(root) for root in resolved_roots
    ):
        return None, {
            "ok": False,
            "status": "outside_allowed_dirs",
            "message": (
                f"Access denied: {resolved} is outside configured allowed directories."
            ),
        }
    if is_sensitive_file(resolved) or is_sensitive_path(str(resolved)):
        return None, {
            "ok": False,
            "status": "sensitive_file",
            "message": "Access denied: sensitive file path.",
        }
    if _is_symlink_or_reparse(resolved):
        return None, {
            "ok": False,
            "status": "reparse_blocked",
            "message": "Symlinks and NTFS junctions are blocked.",
        }
    return resolved, None


def create_file_exact(
    path: str,
    content: str,
    *,
    allowed_dirs: Optional[List[str]] = None,
    encoding: str = "utf-8",
) -> Dict[str, Any]:
    """Create a brand-new file at an explicit allowed path without overwriting."""
    if not isinstance(content, str):
        return {
            "ok": False,
            "status": "invalid_content",
            "message": "content must be text.",
        }
    encoded = content.encode(encoding)
    if len(encoded) > _MAX_CREATE_BYTES:
        return {
            "ok": False,
            "status": "too_large",
            "message": f"File content exceeds {_MAX_CREATE_BYTES} bytes.",
        }

    target, err = _validate_target_path(
        path, allowed_dirs=allowed_dirs, must_exist=False
    )
    if err is not None or target is None:
        return err or {
            "ok": False,
            "status": "invalid_path",
            "message": "Invalid path.",
        }
    if not target.parent.is_dir():
        return {
            "ok": False,
            "status": "parent_missing",
            "message": f"Parent directory does not exist: {target.parent}",
        }
    if target.exists():
        return {
            "ok": False,
            "status": "already_exists",
            "path": str(target),
            "message": f"Refusing to overwrite existing file: {target}",
        }

    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(str(target), flags, 0o644)
    except FileExistsError:
        return {
            "ok": False,
            "status": "already_exists",
            "path": str(target),
            "message": f"Refusing to overwrite existing file: {target}",
        }
    except OSError as exc:
        if _is_locked_error(exc):
            return {
                "ok": False,
                "status": "locked",
                "message": f"Permission denied or directory locked: {target}",
            }
        return {
            "ok": False,
            "status": "io_error",
            "message": f"Could not create file: {exc}",
        }

    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(encoded)
            fh.flush()
            os.fsync(fh.fileno())
    except OSError as exc:
        try:
            target.unlink()
        except OSError:
            pass
        return {
            "ok": False,
            "status": "io_error",
            "message": f"Write failed (rolled back): {exc}",
        }

    # Readback verification
    readback = target.read_bytes()
    verified = readback == encoded
    if not verified:
        return {
            "ok": False,
            "status": "readback_mismatch",
            "path": str(target),
            "message": f"Readback mismatch after creating {target}.",
        }
    return {
        "ok": True,
        "status": "completed",
        "operation": "create_file",
        "path": str(target),
        "bytes_written": len(readback),
        "sha256": sha256_bytes_hex(readback),
        "readback_verified": True,
        "message": f"Created {target} ({len(readback)} bytes, readback verified).",
    }


def edit_file_exact(
    path: str,
    *,
    action: str = "replace",
    old_text: str = "",
    new_text: str = "",
    line: str = "",
    allowed_dirs: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Edit an existing file precisely while preserving encoding/BOM/EOLs andverifying
    readback.
    """
    target, err = _validate_target_path(
        path, allowed_dirs=allowed_dirs, must_exist=True
    )
    if err is not None or target is None:
        return err or {
            "ok": False,
            "status": "invalid_path",
            "message": "Invalid path.",
        }
    if not target.is_file():
        return {
            "ok": False,
            "status": "not_a_file",
            "message": f"Target is not a regular file: {target}",
        }

    try:
        st = os.lstat(target)
        if st.st_size > _MAX_EDIT_BYTES:
            return {
                "ok": False,
                "status": "too_large",
                "message": f"File exceeds {_MAX_EDIT_BYTES} bytes.",
            }
        raw = target.read_bytes()
    except OSError as exc:
        if _is_locked_error(exc):
            return {
                "ok": False,
                "status": "locked",
                "message": f"File is locked or unreadable: {target}",
            }
        return {
            "ok": False,
            "status": "io_error",
            "message": f"Cannot read file: {exc}",
        }

    expected_identity = _stat_identity(st)
    expected_sha = sha256_bytes_hex(raw)
    try:
        codec, bom, decoded = _detect_encoding_and_bom(raw)
    except ValueError as exc:
        return {"ok": False, "status": "unsupported_encoding", "message": str(exc)}

    if action == "replace":
        if not old_text:
            return {
                "ok": False,
                "status": "invalid_edit",
                "message": "old_text must be non-empty.",
            }
        count = decoded.count(old_text)
        if count == 0:
            return {
                "ok": False,
                "status": "not_found_text",
                "path": str(target),
                "message": "Target text was not found in file.",
            }
        if count > 1:
            return {
                "ok": False,
                "status": "ambiguous_text",
                "path": str(target),
                "matches": count,
                "message": (
                    "Target text matched "
                    f"{count}"
                    " locations; provide more specific context."
                ),
            }
        updated_text = decoded.replace(old_text, new_text, 1)
        verify_present = new_text if new_text else None
        verify_absent = old_text if old_text not in new_text else None
    elif action == "add_line":
        try:
            clean_line = _validate_single_line(line, "line")
        except ValueError as exc:
            return {"ok": False, "status": "invalid_edit", "message": str(exc)}
        pieces = _split_lines_exact(decoded)
        if any(_line_body_and_eol(p)[0] == clean_line for p in pieces):
            return {
                "ok": False,
                "status": "duplicate_line",
                "path": str(target),
                "message": "Line already exists in file.",
            }
        eol = _dominant_eol(pieces)
        if pieces:
            last_body, last_eol = _line_body_and_eol(pieces[-1])
            if not last_eol:
                pieces[-1] = last_body + eol
        pieces.append(clean_line + eol)
        updated_text = "".join(pieces)
        verify_present = clean_line
        verify_absent = None
    elif action == "remove_line":
        try:
            clean_line = _validate_single_line(line, "line")
        except ValueError as exc:
            return {"ok": False, "status": "invalid_edit", "message": str(exc)}
        pieces = _split_lines_exact(decoded)
        matches = [
            i for i, p in enumerate(pieces) if _line_body_and_eol(p)[0] == clean_line
        ]
        if not matches:
            return {
                "ok": False,
                "status": "missing_line",
                "path": str(target),
                "message": "Exact line was not found in file.",
            }
        if len(matches) > 1:
            return {
                "ok": False,
                "status": "ambiguous_line",
                "path": str(target),
                "matches": len(matches),
                "message": (
                    "Exact line matched "
                    f"{len(matches)}"
                    " times; refusing ambiguous removal."
                ),
            }
        pieces.pop(matches[0])
        updated_text = "".join(pieces)
        verify_present = None
        verify_absent = clean_line
    else:
        return {
            "ok": False,
            "status": "invalid_action",
            "message": f"Unsupported file edit action: {action}",
        }

    updated_bytes = bom + updated_text.encode(codec)
    try:
        _atomic_write_bytes(
            target,
            updated_bytes,
            expected_identity=expected_identity,
            expected_sha256=expected_sha,
        )
    except Exception as exc:
        if isinstance(exc, OSError) and _is_locked_error(exc):
            return {
                "ok": False,
                "status": "locked",
                "message": f"File is locked: {target}",
            }
        return {"ok": False, "status": "write_conflict", "message": str(exc)}

    # Explicit readback verification
    readback = target.read_bytes()
    readback_ok = readback == updated_bytes
    rb_decoded = (
        readback[len(bom) :].decode(codec, errors="strict") if readback_ok else ""
    )
    if readback_ok and verify_present is not None and verify_present not in rb_decoded:
        readback_ok = False
    if readback_ok and verify_absent is not None and action == "remove_line":
        rb_lines = [_line_body_and_eol(p)[0] for p in _split_lines_exact(rb_decoded)]
        if verify_absent in rb_lines:
            readback_ok = False
    elif readback_ok and verify_absent is not None and verify_absent in rb_decoded:
        readback_ok = False

    if not readback_ok:
        return {
            "ok": False,
            "status": "readback_mismatch",
            "path": str(target),
            "message": f"Readback verification failed after editing {target}.",
        }
    return {
        "ok": True,
        "status": "completed",
        "operation": f"edit_{action}",
        "path": str(target),
        "encoding": codec,
        "bom_preserved": bool(bom),
        "bytes_written": len(readback),
        "sha256": sha256_bytes_hex(readback),
        "readback_verified": True,
        "message": f"Updated {target} ({action}, {codec}, readback verified).",
    }


def parse_direct_file_command(text: str) -> Optional[Dict[str, Any]]:
    """Parse explicit exact-path file create/edit requests deterministically."""
    raw = (text or "").strip()
    if not raw:
        return None
    m = _CREATE_FILE_RE.match(raw) or _CREATE_FILE_NOLEAD_RE.match(raw)
    if m:
        path = (m.group(1) or m.group(2) or m.group(3) or "").strip()
        content = (
            m.group(4)
            if m.group(4) is not None
            else (m.group(5) if m.group(5) is not None else (m.group(6) or ""))
        )
        return {"operation": "create_file", "path": path, "content": content}
    m = _CREATE_EMPTY_FILE_RE.match(raw)
    if m:
        path = (m.group(1) or m.group(2) or m.group(3) or "").strip()
        return {"operation": "create_file", "path": path, "content": ""}
    m = _LINE_OP_RE.match(raw)
    if m:
        verb = m.group(1).casefold()
        line = m.group(2) if m.group(2) is not None else (m.group(3) or "")
        path = (m.group(4) or m.group(5) or m.group(6) or "").strip()
        return {
            "operation": "edit_file",
            "action": "add_line" if verb == "add" else "remove_line",
            "path": path,
            "line": line,
        }
    m = _REPLACE_FILE_RE.match(raw)
    if m:
        path = (
            m.group(1)
            or m.group(2)
            or m.group(3)
            or m.group(8)
            or m.group(9)
            or m.group(10)
            or ""
        ).strip()
        old_text = m.group(4) if m.group(4) is not None else (m.group(5) or "")
        new_text = m.group(6) if m.group(6) is not None else (m.group(7) or "")
        if not path:
            return {
                "operation": "ambiguous_file",
                "message": "Specify the exact absolute file path to edit.",
            }
        return {
            "operation": "edit_file",
            "action": "replace",
            "path": path,
            "old_text": old_text,
            "new_text": new_text,
        }
    return None


__all__ = [
    "create_file_exact",
    "edit_file_exact",
    "parse_direct_file_command",
]
