"""Scoped OS-only file line editing and single-level folder child operations.

Reuses Igris's ``security.allowed_dirs``, ``is_sensitive_file``, and
``ApprovalStore`` policies with zero desktop automation or shell invocation.

- ``add_line`` / ``remove_line``: modify exact text lines while preserving
  detected encoding, BOM, and original CRLF/LF/CR endings byte-for-byte on
  untouched lines, writing atomically via a same-directory temp file.
- ``create_child`` / ``remove_child``: operate on a single validated direct
  child name inside an exact existing parent directory. ``remove_child``
  requires a per-target ``TIER_HIGH`` approval and defaults to reversible
  trash/Recycle Bin removal.
"""

from __future__ import annotations

import ctypes
import errno
import hashlib
import os
import re
import shutil
import stat
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from igris.core.registry import ToolRegistry
from igris.core.types import ToolResult
from igris.security.file_policy import is_sensitive_file
from igris.tools._paths import resolve_allowed_dirs
from igris.tools._stubs import BaseTool, ToolSpec
from igris.tools.approval_store import (
    STATUS_APPROVED,
    STATUS_EXECUTED,
    TIER_HIGH,
    ApprovalStore,
)

_MAX_FILE_BYTES = 10_485_760
_LINE_SPLIT_RE = re.compile(r"[^\r\n]*(?:\r\n|\n|\r)|[^\r\n]+")
_WIN_RESERVED_NAMES = frozenset(
    {
        "con",
        "prn",
        "aux",
        "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)
_BOMS: Tuple[Tuple[bytes, str], ...] = (
    (b"\xff\xfe\x00\x00", "utf-32-le"),
    (b"\x00\x00\xfe\xff", "utf-32-be"),
    (b"\xef\xbb\xbf", "utf-8"),
    (b"\xff\xfe", "utf-16-le"),
    (b"\xfe\xff", "utf-16-be"),
)
_LOCKED_WINERRORS = frozenset({5, 32, 33})
_LOCKED_ERRNOS = frozenset({errno.EACCES, errno.EPERM, errno.EBUSY})
_REPARSE_ATTR = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)


class _ConcurrentEditConflictError(RuntimeError):
    """Raised when the target file identity or bytes changed before atomic replace."""


def _stat_identity(st: os.stat_result) -> Tuple[int, int, int, int]:
    return (
        int(getattr(st, "st_dev", 0)),
        int(getattr(st, "st_ino", 0)),
        int(st.st_size),
        int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1_000_000_000))),
    )


def _is_symlink_or_reparse(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = int(getattr(st, "st_file_attributes", 0) or 0)
    return bool(attrs & _REPARSE_ATTR)


def _has_reparse_ancestor(path: Path, stop_at: Optional[List[Path]] = None) -> bool:
    "Reject symlinks and Windows NTFS junctions along the path inside allowed roots."
    stops = {p.resolve() for p in (stop_at or [])}
    current = path
    visited: set[Path] = set()
    while current not in visited:
        visited.add(current)
        if _is_symlink_or_reparse(current):
            return True
        if current in stops:
            break
        parent = current.parent
        if parent == current:
            break
        current = parent
    return False


def _is_unsupported_trash_target(path: Path) -> Optional[str]:
    text = str(path)
    if text.startswith("\\\\") or text.startswith("//"):
        return "Reversible Recycle Bin removal is unsupported for network/UNC paths."
    if path.parent == path:
        return "Refusing to remove a filesystem or drive root."
    return None


def _is_locked_error(exc: OSError) -> bool:
    return (
        getattr(exc, "winerror", None) in _LOCKED_WINERRORS
        or exc.errno in _LOCKED_ERRNOS
    )


def _detect_encoding_and_bom(raw: bytes) -> Tuple[str, bytes, str]:
    """Return (codec_name, bom_bytes, decoded_text) or raise ValueError."""
    for bom, codec in _BOMS:
        if raw.startswith(bom):
            body = raw[len(bom) :]
            try:
                text = body.decode(codec)
            except UnicodeDecodeError as exc:
                raise ValueError(
                    f"File bytes do not match detected {codec} BOM encoding."
                ) from exc
            return codec, bom, text

    try:
        return "utf-8", b"", raw.decode("utf-8")
    except UnicodeDecodeError:
        pass

    if b"\x00" in raw:
        raise ValueError("File appears to be binary or uses an unsupported encoding.")

    try:
        text = raw.decode("cp1252")
        if text.encode("cp1252") == raw:
            return "cp1252", b"", text
    except (UnicodeDecodeError, UnicodeEncodeError):
        pass

    raise ValueError(
        "File encoding is unsupported; refusing to rewrite unrelated bytes."
    )


def _split_lines_exact(text: str) -> List[str]:
    if not text:
        return []
    return _LINE_SPLIT_RE.findall(text)


def _line_body_and_eol(piece: str) -> Tuple[str, str]:
    if piece.endswith("\r\n"):
        return piece[:-2], "\r\n"
    if piece.endswith("\n"):
        return piece[:-1], "\n"
    if piece.endswith("\r"):
        return piece[:-1], "\r"
    return piece, ""


def _dominant_eol(pieces: List[str]) -> str:
    counts = {"\r\n": 0, "\n": 0, "\r": 0}
    first_seen: Optional[str] = None
    for piece in pieces:
        _body, eol = _line_body_and_eol(piece)
        if eol:
            counts[eol] += 1
            if first_seen is None:
                first_seen = eol
    best_count = max(counts.values())
    if best_count == 0:
        return "\r\n" if os.name == "nt" else "\n"
    if first_seen and counts[first_seen] == best_count:
        return first_seen
    return max(counts, key=lambda key: counts[key])


def _validate_single_line(value: Any, label: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a string.")
    if "\r" in value or "\n" in value or "\x00" in value:
        raise ValueError(
            f"{label} must be a single line without newline or NUL characters."
        )
    if value == "":
        raise ValueError(f"{label} must not be empty.")
    return value


def _validate_child_name(raw_name: Any) -> str:
    if not isinstance(raw_name, str):
        raise ValueError("child_name must be a non-empty string.")
    name = raw_name.strip()
    if not name or name in {".", ".."}:
        raise ValueError("child_name must be a single direct entry name.")
    if "/" in name or "\\" in name or ":" in name or "\x00" in name:
        raise ValueError(
            "child_name must not contain path separators, drive letters, or NUL bytes."
        )
    if any(ord(ch) < 0x20 for ch in name):
        raise ValueError("child_name must not contain control characters.")
    if name.endswith((" ", ".")):
        raise ValueError("child_name must not end with a space or dot.")
    if name.split(".")[0].casefold() in _WIN_RESERVED_NAMES:
        raise ValueError(f"child_name {name!r} is a reserved Windows device name.")
    return name


def _replace_preserving_acls(tmp_path: Path, target: Path) -> None:
    """Atomically replace *target* with *tmp_path*, preserving Windows ACLs
    viaReplaceFileW.
    """
    if os.name == "nt" and target.exists():
        import ctypes.wintypes as wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        replace_fn = kernel32.ReplaceFileW
        replace_fn.argtypes = [
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.LPVOID,
            wintypes.LPVOID,
        ]
        replace_fn.restype = wintypes.BOOL
        REPLACEFILE_IGNORE_MERGE_ERRORS = 0x00000002
        ok = replace_fn(
            str(target),
            str(tmp_path),
            None,
            REPLACEFILE_IGNORE_MERGE_ERRORS,
            None,
            None,
        )
        if not ok:
            winerr = ctypes.get_last_error()
            raise OSError(winerr, ctypes.FormatError(winerr), str(target))
        return
    os.replace(tmp_path, target)


def _atomic_write_bytes(
    path: Path,
    data: bytes,
    *,
    expected_identity: Optional[Tuple[int, int, int, int]] = None,
    expected_sha256: Optional[str] = None,
) -> None:
    """Write *data* via same-directory temp file, verifying snapshot before replace."""
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    tmp_path = Path(tmp_name)
    fd_owned = True
    try:
        try:
            mode = stat.S_IMODE(os.lstat(path).st_mode)
            if os.name != "nt":
                os.fchmod(fd, mode)
        except OSError:
            pass
        fd_owned = False
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if _is_symlink_or_reparse(path):
            raise _ConcurrentEditConflictError(
                "Target became a symlink or junction before replace."
            )
        if expected_identity is not None:
            current_st = os.lstat(path)
            if _stat_identity(current_st) != expected_identity:
                raise _ConcurrentEditConflictError(
                    "File changed on disk while editing; no changes were written."
                )
        if expected_sha256 is not None:
            current_hash = hashlib.sha256(path.read_bytes()).hexdigest()
            if current_hash != expected_sha256:
                raise _ConcurrentEditConflictError(
                    (
                        "File content changed on disk while editing; no changes were "
                        "written."
                    )
                )
        _replace_preserving_acls(tmp_path, path)
    except Exception:
        if fd_owned:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _default_move_to_trash(path: Path) -> Tuple[bool, str]:
    """Send a local file or folder to the Windows Recycle Bin via Shell API."""
    if sys.platform != "win32":
        return (
            False,
            "Reversible trash is only configured via Windows Recycle Bin on this host.",
        )
    from ctypes import wintypes

    class _SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", ctypes.c_uint16),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    FO_DELETE = 0x0003
    FOF_SILENT = 0x0004
    FOF_NOCONFIRMATION = 0x0010
    FOF_ALLOWUNDO = 0x0040
    FOF_NOERRORUI = 0x0400

    op = _SHFILEOPSTRUCTW()
    op.wFunc = FO_DELETE
    op.pFrom = str(path) + "\x00\x00"
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_NOERRORUI | FOF_SILENT
    shell32 = ctypes.windll.shell32
    result = shell32.SHFileOperationW(ctypes.byref(op))
    if result != 0 or op.fAnyOperationsAborted:
        return (
            False,
            (
                "Recycle Bin removal failed (code="
                f"{result}"
                ", aborted="
                f"{bool(op.fAnyOperationsAborted)}"
                ")."
            ),
        )
    return True, "Moved to Recycle Bin."


def _approval_permission_key(
    resolved: Path,
    is_dir: bool,
    removal_mode: str,
    identity: Tuple[int, int, int, int],
) -> str:
    id_part = ":".join(map(str, identity))
    digest = hashlib.sha256(
        f"{str(resolved).casefold()}|{int(is_dir)}|{removal_mode}|{id_part}".encode(
            "utf-8"
        )
    ).hexdigest()[:16]
    return f"file_remove_child:{removal_mode}:{digest}"


def _entry_summary(path: Path) -> str:
    if path.is_dir():
        try:
            count = sum(1 for _ in path.iterdir())
        except OSError:
            return "folder (contents unreadable)"
        return f"folder ({count} direct item(s))"
    try:
        return f"file ({path.stat().st_size} bytes)"
    except OSError:
        return "file"


@ToolRegistry.register("file_edit")
class FileEditTool(BaseTool):
    """Scoped OS-API tool for exact line edits and direct folder child operations."""

    tool_id = "file_edit"

    def __init__(
        self,
        allowed_dirs: Optional[List[str]] = None,
        *,
        approval_store: Optional[ApprovalStore] = None,
        trash_fn: Optional[Callable[[Path], Tuple[bool, str]]] = None,
    ) -> None:
        self._allowed_dirs = [
            Path(d).expanduser().resolve() for d in resolve_allowed_dirs(allowed_dirs)
        ]
        self._approval_store = approval_store
        self._trash_fn = trash_fn or _default_move_to_trash

    def _is_path_allowed(self, path: Path) -> bool:
        if not self._allowed_dirs:
            return True
        resolved = path.resolve()
        return any(
            resolved == d or resolved.is_relative_to(d) for d in self._allowed_dirs
        )

    def _search_roots(self) -> List[Path]:
        if self._allowed_dirs:
            return list(self._allowed_dirs)
        home = Path.home()
        roots = [home / "Documents", home / "Desktop", home / "Downloads", Path.cwd()]
        seen: set[Path] = set()
        unique: List[Path] = []
        for root in roots:
            try:
                resolved = root.resolve()
            except OSError:
                continue
            if resolved not in seen and resolved.is_dir():
                seen.add(resolved)
                unique.append(resolved)
        return unique

    def _resolve_target(
        self,
        raw_path: str,
        *,
        expect: str,
    ) -> Tuple[Optional[Path], Optional[ToolResult]]:
        cleaned = (raw_path or "").strip()
        if not cleaned:
            return None, ToolResult(
                tool_name=self.tool_id,
                success=False,
                content="Provide an exact file or folder path.",
            )
        if "\x00" in cleaned:
            return None, ToolResult(
                tool_name=self.tool_id,
                success=False,
                content="Invalid path containing NUL byte.",
            )

        candidate = Path(cleaned).expanduser()
        if candidate.is_absolute():
            if is_sensitive_file(candidate):
                return None, ToolResult(
                    tool_name=self.tool_id,
                    success=False,
                    content=f"Access denied: {cleaned} is a sensitive file.",
                )
            if _has_reparse_ancestor(candidate, self._allowed_dirs):
                return None, ToolResult(
                    tool_name=self.tool_id,
                    success=False,
                    content=(
                        "Access denied: "
                        f"{cleaned}"
                        " is or traverses a symlink or junction."
                    ),
                )
            resolved = candidate.resolve()
            if not self._is_path_allowed(resolved):
                return None, ToolResult(
                    tool_name=self.tool_id,
                    success=False,
                    content=f"Access denied: {cleaned} is outside allowed directories.",
                )
            if not resolved.exists():
                return None, ToolResult(
                    tool_name=self.tool_id,
                    success=False,
                    metadata={"status": "missing"},
                    content=f"Target not found: {resolved}",
                )
            if expect == "file" and not resolved.is_file():
                return None, ToolResult(
                    tool_name=self.tool_id,
                    success=False,
                    content=f"Expected a file, but found a folder: {resolved}",
                )
            if expect == "dir" and not resolved.is_dir():
                return None, ToolResult(
                    tool_name=self.tool_id,
                    success=False,
                    content=f"Expected a folder, but found a file: {resolved}",
                )
            return resolved, None

        # Relative target: resolve against exact allowed/standard roots only;
        # clarify whenever multiple distinct targets match.
        matches: List[Path] = []
        seen: set[Path] = set()
        for root in self._search_roots():
            joined = root / candidate
            if not joined.exists() and not joined.is_symlink():
                continue
            if _has_reparse_ancestor(joined, self._allowed_dirs):
                continue
            resolved = joined.resolve()
            if not self._is_path_allowed(resolved):
                continue
            if expect == "file" and not resolved.is_file():
                continue
            if expect == "dir" and not resolved.is_dir():
                continue
            if resolved not in seen:
                seen.add(resolved)
                matches.append(resolved)

        if len(matches) == 0:
            return None, ToolResult(
                tool_name=self.tool_id,
                success=False,
                metadata={"status": "missing"},
                content=f"Target not found: {cleaned}. Provide the exact full path.",
            )
        if len(matches) > 1:
            listed = "\n".join(f"- {m}" for m in matches)
            return None, ToolResult(
                tool_name=self.tool_id,
                success=False,
                metadata={
                    "status": "ambiguous",
                    "candidates": [str(m) for m in matches],
                },
                content=(
                    "Multiple targets match "
                    f"{cleaned!r}"
                    ". Which exact path should I use?\n"
                    f"{listed}"
                ),
            )
        target = matches[0]
        if is_sensitive_file(target):
            return None, ToolResult(
                tool_name=self.tool_id,
                success=False,
                content=f"Access denied: {target} is a sensitive file.",
            )
        return target, None

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name=self.tool_id,
            description=(
                "Scoped OS file API tool for exact line add/remove edits (preserving "
                "encoding, "
                "BOM, and CRLF/LF endings byte-for-byte) and single-level child "
                "create/remove "
                "inside an exact folder. Destructive child removal is approval-gated "
                "and "
                "defaults to reversible Recycle Bin removal."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "add_line",
                            "remove_line",
                            "create_child",
                            "remove_child",
                        ],
                        "description": "Operation to perform.",
                    },
                    "path": {
                        "type": "string",
                        "description": (
                            "Exact file path (for add_line/remove_line) or parent "
                            "folder path (for create_child/remove_child)."
                        ),
                    },
                    "line": {
                        "type": "string",
                        "description": "Exact single line text to add or remove.",
                    },
                    "position": {
                        "type": "string",
                        "enum": ["end", "start", "before", "after"],
                        "description": "Where to insert for add_line (default: 'end').",
                    },
                    "anchor": {
                        "type": "string",
                        "description": (
                            "Exact existing line required when position is 'before' or "
                            "'after'."
                        ),
                    },
                    "allow_duplicate": {
                        "type": "boolean",
                        "description": (
                            "For add_line, allow inserting even if the exact line "
                            "already exists (default: false)."
                        ),
                    },
                    "occurrence": {
                        "type": "integer",
                        "description": (
                            "For remove_line, 1-based match index when the same exact "
                            "line appears multiple times."
                        ),
                    },
                    "remove_all": {
                        "type": "boolean",
                        "description": (
                            "For remove_line, remove every exact match (default: "
                            "false)."
                        ),
                    },
                    "child_name": {
                        "type": "string",
                        "description": (
                            "Single direct child file or folder name inside path (no "
                            "separators)."
                        ),
                    },
                    "child_type": {
                        "type": "string",
                        "enum": ["file", "folder"],
                        "description": (
                            "For create_child, whether to create a file or folder "
                            "(default: 'file')."
                        ),
                    },
                    "content": {
                        "type": "string",
                        "description": (
                            "Optional initial UTF-8 text content when create_child "
                            "creates a file."
                        ),
                    },
                    "removal_mode": {
                        "type": "string",
                        "enum": ["trash", "permanent"],
                        "description": (
                            "For remove_child, default 'trash' (reversible Recycle "
                            "Bin) or 'permanent'."
                        ),
                    },
                    "approval_id": {
                        "type": "string",
                        "description": (
                            "Approved TIER_HIGH approval ID required to execute "
                            "remove_child."
                        ),
                    },
                },
                "required": ["action", "path"],
            },
            category="filesystem",
            required_capabilities=["file:write"],
        )

    def _edit_lines(self, action: str, params: Dict[str, Any]) -> ToolResult:
        target, err = self._resolve_target(str(params.get("path") or ""), expect="file")
        if err is not None or target is None:
            return err or ToolResult(
                tool_name=self.tool_id, success=False, content="Target unresolved."
            )

        try:
            line_text = _validate_single_line(params.get("line"), "line")
        except ValueError as exc:
            return ToolResult(tool_name=self.tool_id, success=False, content=str(exc))

        try:
            st_before = os.lstat(target)
            if _is_symlink_or_reparse(target):
                return ToolResult(
                    tool_name=self.tool_id,
                    success=False,
                    content="Access denied: target is a symlink or junction.",
                )
            size = st_before.st_size
            if size > _MAX_FILE_BYTES:
                return ToolResult(
                    tool_name=self.tool_id,
                    success=False,
                    content=(
                        "File exceeds size limit ("
                        f"{size}"
                        " bytes; max "
                        f"{_MAX_FILE_BYTES}"
                        ")."
                    ),
                )
            raw = target.read_bytes()
            snapshot_identity = _stat_identity(st_before)
            snapshot_sha256 = hashlib.sha256(raw).hexdigest()
        except PermissionError as exc:
            return ToolResult(
                tool_name=self.tool_id,
                success=False,
                metadata={"status": "locked"},
                content=f"File is locked or access was denied: {exc}",
            )
        except OSError as exc:
            status = "locked" if _is_locked_error(exc) else "read_error"
            return ToolResult(
                tool_name=self.tool_id,
                success=False,
                metadata={"status": status},
                content=(
                    "File is locked or in use; no changes were written."
                    if status == "locked"
                    else f"Cannot read file: {exc}"
                ),
            )

        try:
            codec, bom, text = _detect_encoding_and_bom(raw)
        except ValueError as exc:
            return ToolResult(
                tool_name=self.tool_id,
                success=False,
                metadata={"status": "unsupported_encoding"},
                content=str(exc),
            )

        pieces = _split_lines_exact(text)
        eol = _dominant_eol(pieces)

        if action == "add_line":
            position = str(params.get("position") or "end").strip().lower()
            if position not in {"end", "start", "before", "after"}:
                return ToolResult(
                    tool_name=self.tool_id,
                    success=False,
                    content=(
                        "Invalid position "
                        f"{position!r}"
                        ". Use 'end', 'start', 'before', or 'after'."
                    ),
                )
            allow_duplicate = bool(params.get("allow_duplicate", False))
            existing_hits = [
                idx + 1
                for idx, piece in enumerate(pieces)
                if _line_body_and_eol(piece)[0] == line_text
            ]
            if existing_hits and not allow_duplicate:
                return ToolResult(
                    tool_name=self.tool_id,
                    success=False,
                    metadata={
                        "status": "duplicate",
                        "lines": existing_hits,
                        "path": str(target),
                    },
                    content=(
                        f"Line already exists in {target.name} at line(s) "
                        f"{', '.join(map(str, existing_hits))}; no change made."
                    ),
                )

            if position in {"before", "after"}:
                try:
                    anchor = _validate_single_line(params.get("anchor"), "anchor")
                except ValueError as exc:
                    return ToolResult(
                        tool_name=self.tool_id, success=False, content=str(exc)
                    )
                anchor_hits = [
                    idx
                    for idx, piece in enumerate(pieces)
                    if _line_body_and_eol(piece)[0] == anchor
                ]
                if not anchor_hits:
                    return ToolResult(
                        tool_name=self.tool_id,
                        success=False,
                        metadata={"status": "missing", "path": str(target)},
                        content=(
                            f"Anchor line not found in {target.name}; no change made."
                        ),
                    )
                if len(anchor_hits) > 1:
                    hit_nums = [i + 1 for i in anchor_hits]
                    return ToolResult(
                        tool_name=self.tool_id,
                        success=False,
                        metadata={
                            "status": "ambiguous",
                            "lines": hit_nums,
                            "path": str(target),
                        },
                        content=(
                            f"Anchor line appears {len(hit_nums)} times (lines "
                            f"{', '.join(map(str, hit_nums))}). Clarify which line "
                            "to target."
                        ),
                    )
                insert_idx = (
                    anchor_hits[0] if position == "before" else anchor_hits[0] + 1
                )
                if (
                    position == "after"
                    and insert_idx == len(pieces)
                    and not _line_body_and_eol(pieces[-1])[1]
                ):
                    pieces.append(eol + line_text)
                else:
                    pieces.insert(insert_idx, line_text + eol)
                changed_line_num = insert_idx + 1
            elif position == "start":
                pieces.insert(0, line_text + eol)
                changed_line_num = 1
            else:
                if not pieces:
                    pieces.append(line_text + eol)
                    changed_line_num = 1
                elif _line_body_and_eol(pieces[-1])[1]:
                    pieces.append(line_text + eol)
                    changed_line_num = len(pieces)
                else:
                    pieces.append(eol + line_text)
                    changed_line_num = len(pieces)

            summary = f"Added line at line {changed_line_num} in {target}."
            meta_extra: Dict[str, Any] = {"line_number": changed_line_num}
        else:
            matches = [
                idx
                for idx, piece in enumerate(pieces)
                if _line_body_and_eol(piece)[0] == line_text
            ]
            if not matches:
                return ToolResult(
                    tool_name=self.tool_id,
                    success=False,
                    metadata={"status": "missing", "path": str(target)},
                    content=f"Exact line not found in {target.name}; no change made.",
                )
            remove_all = bool(params.get("remove_all", False))
            occurrence = params.get("occurrence")
            if occurrence is not None:
                if (
                    not isinstance(occurrence, int)
                    or isinstance(occurrence, bool)
                    or occurrence < 1
                    or occurrence > len(matches)
                ):
                    return ToolResult(
                        tool_name=self.tool_id,
                        success=False,
                        content=f"occurrence must be between 1 and {len(matches)}.",
                    )
                drop = {matches[occurrence - 1]}
            elif len(matches) > 1 and not remove_all:
                hit_nums = [i + 1 for i in matches]
                return ToolResult(
                    tool_name=self.tool_id,
                    success=False,
                    metadata={
                        "status": "ambiguous",
                        "lines": hit_nums,
                        "path": str(target),
                    },
                    content=(
                        f"Line appears {len(hit_nums)} times in {target.name} (lines "
                        f"{', '.join(map(str, hit_nums))}). Specify occurrence "
                        f"(1..{len(hit_nums)}) "
                        "or remove_all=true."
                    ),
                )
            else:
                drop = set(matches)

            pieces = [piece for idx, piece in enumerate(pieces) if idx not in drop]
            summary = f"Removed {len(drop)} exact line(s) from {target}."
            meta_extra = {"removed_lines": [i + 1 for i in sorted(drop)]}

        new_text = "".join(pieces)
        try:
            encoded = bom + new_text.encode(codec)
        except UnicodeEncodeError as exc:
            return ToolResult(
                tool_name=self.tool_id,
                success=False,
                metadata={"status": "encoding_mismatch"},
                content=(
                    f"Line cannot be encoded in existing file encoding ({codec}): {exc}"
                ),
            )

        try:
            _atomic_write_bytes(
                target,
                encoded,
                expected_identity=snapshot_identity,
                expected_sha256=snapshot_sha256,
            )
        except _ConcurrentEditConflictError as exc:
            return ToolResult(
                tool_name=self.tool_id,
                success=False,
                metadata={"status": "conflict", "path": str(target)},
                content=str(exc),
            )
        except OSError as exc:
            status = "locked" if _is_locked_error(exc) else "write_error"
            return ToolResult(
                tool_name=self.tool_id,
                success=False,
                metadata={"status": status, "path": str(target)},
                content=(
                    "File is locked or access was denied; no changes were written."
                    if status == "locked"
                    else f"Write failed without partial write: {exc}"
                ),
            )

        return ToolResult(
            tool_name=self.tool_id,
            success=True,
            content=summary,
            metadata={
                "path": str(target),
                "encoding": codec,
                "bom": bool(bom),
                "eol": "CRLF" if eol == "\r\n" else "CR" if eol == "\r" else "LF",
                **meta_extra,
            },
        )

    def _create_child(self, params: Dict[str, Any]) -> ToolResult:
        parent, err = self._resolve_target(str(params.get("path") or ""), expect="dir")
        if err is not None or parent is None:
            return err or ToolResult(
                tool_name=self.tool_id,
                success=False,
                content="Parent folder unresolved.",
            )

        try:
            child_name = _validate_child_name(params.get("child_name"))
        except ValueError as exc:
            return ToolResult(tool_name=self.tool_id, success=False, content=str(exc))

        child_type = str(params.get("child_type") or "file").strip().lower()
        if child_type not in {"file", "folder"}:
            return ToolResult(
                tool_name=self.tool_id,
                success=False,
                content="child_type must be 'file' or 'folder'.",
            )

        child_path = parent / child_name
        if is_sensitive_file(child_path):
            return ToolResult(
                tool_name=self.tool_id,
                success=False,
                content=f"Access denied: {child_name} is a sensitive file name.",
            )
        if not self._is_path_allowed(child_path):
            return ToolResult(
                tool_name=self.tool_id,
                success=False,
                content=f"Access denied: {child_path} is outside allowed directories.",
            )
        if child_path.exists() or _is_symlink_or_reparse(child_path):
            return ToolResult(
                tool_name=self.tool_id,
                success=False,
                metadata={"status": "duplicate", "path": str(child_path)},
                content=f"Already exists inside {parent}: {child_name}",
            )

        try:
            if child_type == "folder":
                child_path.mkdir(exist_ok=False)
            else:
                initial = params.get("content") or ""
                if not isinstance(initial, str):
                    return ToolResult(
                        tool_name=self.tool_id,
                        success=False,
                        content="content must be a string.",
                    )
                data = initial.encode("utf-8")
                if len(data) > _MAX_FILE_BYTES:
                    return ToolResult(
                        tool_name=self.tool_id,
                        success=False,
                        content="content exceeds size limit.",
                    )
                with open(child_path, "xb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
        except FileExistsError:
            return ToolResult(
                tool_name=self.tool_id,
                success=False,
                metadata={"status": "duplicate", "path": str(child_path)},
                content=f"Already exists inside {parent}: {child_name}",
            )
        except OSError as exc:
            status = "locked" if _is_locked_error(exc) else "write_error"
            return ToolResult(
                tool_name=self.tool_id,
                success=False,
                metadata={"status": status},
                content=f"Could not create {child_type} {child_name!r}: {exc}",
            )

        return ToolResult(
            tool_name=self.tool_id,
            success=True,
            content=f"Created {child_type} {child_name!r} inside {parent}.",
            metadata={"path": str(child_path.resolve()), "child_type": child_type},
        )

    def _remove_child(self, params: Dict[str, Any]) -> ToolResult:
        parent, err = self._resolve_target(str(params.get("path") or ""), expect="dir")
        if err is not None or parent is None:
            return err or ToolResult(
                tool_name=self.tool_id,
                success=False,
                content="Parent folder unresolved.",
            )

        try:
            child_name = _validate_child_name(params.get("child_name"))
        except ValueError as exc:
            return ToolResult(tool_name=self.tool_id, success=False, content=str(exc))

        removal_mode = str(params.get("removal_mode") or "trash").strip().lower()
        if removal_mode not in {"trash", "permanent"}:
            return ToolResult(
                tool_name=self.tool_id,
                success=False,
                content="removal_mode must be 'trash' or 'permanent'.",
            )

        child_path = parent / child_name
        if is_sensitive_file(child_path):
            return ToolResult(
                tool_name=self.tool_id,
                success=False,
                content=f"Access denied: {child_name} is a sensitive file.",
            )
        if _is_symlink_or_reparse(child_path):
            return ToolResult(
                tool_name=self.tool_id,
                success=False,
                content=f"Access denied: {child_name} is a symlink or junction.",
            )
        if not child_path.exists():
            return ToolResult(
                tool_name=self.tool_id,
                success=False,
                metadata={"status": "missing"},
                content=f"Not found inside {parent}: {child_name}",
            )

        resolved_child = child_path.resolve()
        if resolved_child.parent != parent.resolve() or not self._is_path_allowed(
            resolved_child
        ):
            return ToolResult(
                tool_name=self.tool_id,
                success=False,
                content=(
                    "Access denied: "
                    f"{child_name}"
                    " resolves outside "
                    f"{parent}"
                    " or allowed directories."
                ),
            )

        if removal_mode == "trash":
            unsupported_reason = _is_unsupported_trash_target(resolved_child)
            if unsupported_reason is not None:
                return ToolResult(
                    tool_name=self.tool_id,
                    success=False,
                    metadata={
                        "status": "trash_unsupported",
                        "path": str(resolved_child),
                    },
                    content=unsupported_reason,
                )

        try:
            child_identity = _stat_identity(os.lstat(resolved_child))
        except OSError as exc:
            return ToolResult(
                tool_name=self.tool_id,
                success=False,
                content=f"Could not inspect {resolved_child}: {exc}",
            )
        is_dir = resolved_child.is_dir()
        perm_key = _approval_permission_key(
            resolved_child, is_dir, removal_mode, child_identity
        )
        approval_id = str(params.get("approval_id") or "").strip()

        store = self._approval_store or ApprovalStore()
        owns_store = self._approval_store is None
        try:
            if not approval_id:
                summary = _entry_summary(resolved_child)
                action_label = (
                    "move to Recycle Bin"
                    if removal_mode == "trash"
                    else "permanently delete"
                )
                pending = store.queue_action(
                    action_type="file_remove_child",
                    description=f"Approve {action_label}: {resolved_child} ({summary})",
                    payload={
                        "parent": str(parent),
                        "child_name": child_name,
                        "path": str(resolved_child),
                        "is_dir": is_dir,
                        "removal_mode": removal_mode,
                        "identity": list(child_identity),
                    },
                    permission_key=perm_key,
                    tier=TIER_HIGH,
                    ttl_hours=1,
                )
                return ToolResult(
                    tool_name=self.tool_id,
                    success=False,
                    metadata={
                        "status": "confirmation_required",
                        "approval_id": pending.id,
                        "path": str(resolved_child),
                        "removal_mode": removal_mode,
                    },
                    content=(
                        f"Approval required to {action_label} {resolved_child} "
                        f"({summary}). "
                        f"Approve request {pending.id} and retry with approval_id."
                    ),
                )

            pending_action = store.get_action(approval_id)
            if (
                pending_action is None
                or pending_action.action_type != "file_remove_child"
                or pending_action.permission_key != perm_key
                or pending_action.status != STATUS_APPROVED
                or pending_action.payload.get("identity") != list(child_identity)
            ):
                return ToolResult(
                    tool_name=self.tool_id,
                    success=False,
                    metadata={"status": "approval_denied"},
                    content=(
                        "Approval ID is missing, unapproved, expired, or does not "
                        "match this exact file/folder identity and removal mode."
                    ),
                )

            if _is_symlink_or_reparse(resolved_child):
                return ToolResult(
                    tool_name=self.tool_id,
                    success=False,
                    metadata={"status": "unsafe_target"},
                    content=(
                        "Target became a symlink or junction before removal; aborted."
                    ),
                )

            if removal_mode == "trash":
                ok, msg = self._trash_fn(resolved_child)
                if not ok:
                    return ToolResult(
                        tool_name=self.tool_id,
                        success=False,
                        metadata={
                            "status": "trash_failed",
                            "path": str(resolved_child),
                        },
                        content=msg,
                    )
            else:
                try:
                    if is_dir:
                        shutil.rmtree(resolved_child)
                    else:
                        resolved_child.unlink()
                except OSError as exc:
                    status = "locked" if _is_locked_error(exc) else "remove_error"
                    return ToolResult(
                        tool_name=self.tool_id,
                        success=False,
                        metadata={"status": status, "path": str(resolved_child)},
                        content=f"Could not remove {resolved_child}: {exc}",
                    )

            store.update_status(approval_id, STATUS_EXECUTED)
            return ToolResult(
                tool_name=self.tool_id,
                success=True,
                metadata={
                    "path": str(resolved_child),
                    "removal_mode": removal_mode,
                    "approval_id": approval_id,
                },
                content=(
                    f"Moved {resolved_child} to Recycle Bin."
                    if removal_mode == "trash"
                    else f"Permanently deleted {resolved_child}."
                ),
            )
        finally:
            if owns_store:
                store.close()

    def execute(self, **params: Any) -> ToolResult:
        action = str(params.get("action") or "").strip().lower()
        if action in {"add_line", "remove_line"}:
            return self._edit_lines(action, params)
        if action == "create_child":
            return self._create_child(params)
        if action == "remove_child":
            return self._remove_child(params)
        return ToolResult(
            tool_name=self.tool_id,
            success=False,
            content=(
                "Unsupported action "
                f"{action!r}"
                ". Use add_line, remove_line, create_child, or remove_child."
            ),
        )


__all__ = ["FileEditTool"]
