"File and folder exploration tool for browsing, searching, and reading laptop files."

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable, List, Optional

from igris.core.registry import ToolRegistry
from igris.core.types import ToolResult
from igris.security.file_policy import is_sensitive_file
from igris.tools._paths import resolve_allowed_dirs
from igris.tools._stubs import BaseTool, ToolSpec

_MAX_READ_BYTES = 524_288
_DEFAULT_SKIP_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        "appdata",
        "programdata",
        "program files",
        "program files (x86)",
        "windows",
        "$recycle.bin",
        "system volume information",
    }
)
_TEXT_EXTENSIONS = frozenset(
    {
        ".txt",
        ".md",
        ".markdown",
        ".csv",
        ".json",
        ".yaml",
        ".yml",
        ".toml",
        ".ini",
        ".cfg",
        ".log",
        ".py",
        ".js",
        ".ts",
        ".tsx",
        ".jsx",
        ".html",
        ".css",
        ".xml",
        ".sql",
        ".sh",
        ".ps1",
        ".bat",
        ".java",
        ".c",
        ".cpp",
        ".h",
        ".rs",
        ".go",
    }
)


def _format_size(num_bytes: int) -> str:
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024.0 or unit == "GB":
            return f"{int(size)} B" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{num_bytes} B"


def _common_laptop_locations() -> list[tuple[str, Path]]:
    home = Path.home()
    candidates = [
        ("Home", home),
        ("Desktop", home / "Desktop"),
        ("Documents", home / "Documents"),
        ("Downloads", home / "Downloads"),
        ("Pictures", home / "Pictures"),
        ("Music", home / "Music"),
        ("Videos", home / "Videos"),
        ("Current Workspace", Path.cwd()),
    ]
    if os.name == "nt":
        for drive in "CDEFGH":
            root = Path(f"{drive}:\\")
            if root.exists():
                candidates.append((f"Drive {drive}:", root))
    return candidates


@ToolRegistry.register("file_explore")
class FileExploreTool(BaseTool):
    """Browse folders, find files, search text inside files, and read contents."""

    tool_id = "file_explore"

    def __init__(self, allowed_dirs: Optional[List[str]] = None) -> None:
        self._allowed_dirs = [
            Path(d).expanduser().resolve() for d in resolve_allowed_dirs(allowed_dirs)
        ]

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="file_explore",
            description=(
                "See files and folders on this laptop, search for files by name or "
                "content, inspect file info, and read file contents."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "locations",
                            "list",
                            "find",
                            "search_content",
                            "read",
                            "info",
                        ],
                        "description": (
                            "'locations' shows Desktop/Documents/Downloads/drives; "
                            "'list' shows files & subfolders in a folder; "
                            "'find' searches files/folders by name/glob; "
                            "'search_content' searches text inside files; "
                            "'read' reads file contents (text/PDF); "
                            "'info' returns size & timestamps."
                        ),
                    },
                    "path": {
                        "type": "string",
                        "description": (
                            "Folder or file path (supports ~ like ~/Desktop)."
                        ),
                    },
                    "pattern": {
                        "type": "string",
                        "description": (
                            "Filename glob or substring for 'find' (e.g. '*.pdf', "
                            "'notes')."
                        ),
                    },
                    "query": {
                        "type": "string",
                        "description": (
                            "Keyword or phrase to search inside files for "
                            "'search_content'."
                        ),
                    },
                    "depth": {
                        "type": "integer",
                        "description": (
                            "Folder listing depth for 'list' (1 to 3, default 1)."
                        ),
                    },
                    "max_entries": {
                        "type": "integer",
                        "description": "Maximum results to return (default 100).",
                    },
                    "offset": {
                        "type": "integer",
                        "description": (
                            "For list, start after this many entries. Use next_offset "
                            "from the previous page."
                        ),
                    },
                    "max_lines": {
                        "type": "integer",
                        "description": "Optional max lines for 'read'.",
                    },
                    "include_hidden": {
                        "type": "boolean",
                        "description": (
                            "Include dotfiles/hidden entries (default false)."
                        ),
                    },
                },
                "required": ["action"],
            },
            category="filesystem",
        )

    def _is_path_allowed(self, path: Path) -> bool:
        if not self._allowed_dirs:
            return True
        resolved = path.resolve()
        return any(
            resolved == d or resolved.is_relative_to(d) for d in self._allowed_dirs
        )

    def _resolve_path(self, raw_path: str | None) -> Path:
        if not raw_path:
            return self._allowed_dirs[0] if self._allowed_dirs else Path.home()
        candidate = Path(str(raw_path).strip()).expanduser()
        if not candidate.is_absolute() and self._allowed_dirs:
            candidate = self._allowed_dirs[0] / candidate
        return candidate

    def _iter_safe(
        self,
        roots: Iterable[Path],
        *,
        include_hidden: bool,
        max_depth: int = 8,
        on_error: Optional[Callable[[OSError], None]] = None,
    ):
        for root in roots:
            if not root.exists() or not self._is_path_allowed(root):
                continue
            explicit_skip_override = root.name.lower() in _DEFAULT_SKIP_DIRS
            for current, dirnames, filenames in os.walk(root, onerror=on_error):
                curr_path = Path(current)
                rel_depth = len(curr_path.relative_to(root).parts)
                visible_dirs = [
                    name
                    for name in sorted(dirnames, key=str.lower)
                    if (include_hidden or not name.startswith("."))
                    and (
                        explicit_skip_override or name.lower() not in _DEFAULT_SKIP_DIRS
                    )
                    and self._is_path_allowed(curr_path / name)
                ]
                dirnames[:] = (
                    [
                        name
                        for name in visible_dirs
                        if not (curr_path / name).is_symlink()
                        and not getattr(
                            curr_path / name, "is_junction", lambda: False
                        )()
                    ]
                    if rel_depth < max_depth - 1
                    else []
                )
                yield curr_path, visible_dirs, sorted(filenames, key=str.lower)

    def execute(self, **params: Any) -> ToolResult:
        raw_path = params.get("path")
        action = str(params.get("action") or "").strip().lower()
        if not action:
            if params.get("pattern"):
                action = "find"
            elif params.get("query"):
                action = "search_content"
            elif raw_path:
                probe = self._resolve_path(raw_path)
                action = "read" if probe.exists() and probe.is_file() else "list"
            else:
                action = "locations"
        include_hidden = bool(params.get("include_hidden", False))
        max_entries = max(1, min(int(params.get("max_entries") or 100), 200))

        if action == "locations":
            lines = []
            for label, loc in _common_laptop_locations():
                if not self._is_path_allowed(loc):
                    continue
                status = "exists" if loc.exists() else "missing"
                lines.append(f"- {label}: {loc} ({status})")
            return ToolResult(
                tool_name="file_explore",
                content="\n".join(lines) or "No accessible locations found.",
                success=True,
                metadata={"action": "locations"},
            )

        target = self._resolve_path(raw_path)

        if action == "list":
            if not self._is_path_allowed(target):
                return ToolResult(
                    tool_name="file_explore",
                    content=f"Access denied: {target} is outside allowed directories.",
                    success=False,
                )
            if not target.exists():
                return ToolResult(
                    tool_name="file_explore",
                    content=f"Path not found: {target}",
                    success=False,
                )
            if not target.is_dir():
                return ToolResult(
                    tool_name="file_explore",
                    content=f"Not a folder: {target}",
                    success=False,
                )
            depth = max(1, min(int(params.get("depth") or 1), 3))
            offset = max(0, int(params.get("offset") or 0))
            groups: list[str] = []
            total_dirs = 0
            total_files = 0
            shown = 0
            errors: list[OSError] = []
            for curr, dirs, files in self._iter_safe(
                [target],
                include_hidden=include_hidden,
                max_depth=depth,
                on_error=errors.append,
            ):
                files = [
                    name
                    for name in files
                    if (include_hidden or not name.startswith("."))
                    and self._is_path_allowed(curr / name)
                    and not is_sensitive_file(curr / name)
                ]
                start = total_dirs + total_files
                total_dirs += len(dirs)
                total_files += len(files)
                members = [("[DIR]", name) for name in dirs] + [
                    ("[FILE]", name) for name in files
                ]
                page = members[
                    max(0, offset - start) : max(0, offset + max_entries - start)
                ]
                if page or (curr == target and not members and offset == 0):
                    groups.append(
                        (
                            "Folder "
                            f"{curr}"
                            " ("
                            f"{len(dirs)}"
                            " direct folders, "
                            f"{len(files)}"
                            " direct files)"
                        )
                    )
                    if not page:
                        groups.append("  (empty folder)")
                    for kind, name in page:
                        item = curr / name
                        suffix = ""
                        if kind == "[FILE]":
                            try:
                                suffix = f" ({_format_size(item.stat().st_size)})"
                            except OSError:
                                suffix = " (size unavailable)"
                        groups.append(f"  {kind} {item}{suffix}")
                    shown += len(page)
            total = total_dirs + total_files
            next_offset = offset + shown if offset + shown < total else None
            header = (
                "Contents of "
                f"{target}"
                " (depth "
                f"{depth}"
                ", "
                f"{total_dirs}"
                " folders, "
                f"{total_files}"
                " files)"
            )
            if total and (offset or next_offset is not None):
                header += f" — showing {shown} of {total} entries, offset {offset}."
            if next_offset is not None:
                header += f" Next offset: {next_offset}."
            if errors:
                header += (
                    f" Partial listing: {len(errors)} folder(s) could not be read."
                )
            return ToolResult(
                tool_name="file_explore",
                content=header
                + (
                    "\n" + "\n".join(groups) if groups else "\nNo entries on this page."
                ),
                success=bool(groups) or not errors,
                metadata={
                    "action": "list",
                    "path": str(target),
                    "folders": total_dirs,
                    "files": total_files,
                    "count": shown,
                    "next_offset": next_offset,
                },
            )

        if action == "find":
            pattern = str(params.get("pattern") or "*").strip()
            has_glob = any(ch in pattern for ch in "*?[]")
            roots = (
                [target]
                if raw_path
                else [
                    p
                    for p in (
                        Path.home() / "Desktop",
                        Path.home() / "Documents",
                        Path.home() / "Downloads",
                        Path.cwd(),
                    )
                    if p.exists() and self._is_path_allowed(p)
                ]
            )
            if raw_path and not self._is_path_allowed(target):
                return ToolResult(
                    tool_name="file_explore",
                    content=f"Access denied: {target} is outside allowed directories.",
                    success=False,
                )
            if raw_path and not target.exists():
                return ToolResult(
                    tool_name="file_explore",
                    content=f"Path not found: {target}",
                    success=False,
                )

            import fnmatch

            matches: list[str] = []
            seen: set[Path] = set()
            pat_lower = pattern.lower()
            for curr, dirs, files in self._iter_safe(
                roots, include_hidden=include_hidden, max_depth=6
            ):
                for d in dirs:
                    dp = (curr / d).resolve()
                    if dp in seen:
                        continue
                    if (
                        fnmatch.fnmatch(d.lower(), pat_lower)
                        if has_glob
                        else pat_lower in d.lower()
                    ):
                        seen.add(dp)
                        matches.append(f"[DIR]  {dp}")
                    if len(matches) >= max_entries:
                        break
                for f in files:
                    fp = (curr / f).resolve()
                    if fp in seen or is_sensitive_file(fp):
                        continue
                    if (
                        fnmatch.fnmatch(f.lower(), pat_lower)
                        if has_glob
                        else pat_lower in f.lower()
                    ):
                        seen.add(fp)
                        try:
                            sz = _format_size(fp.stat().st_size)
                        except OSError:
                            sz = "?"
                        matches.append(f"[FILE] {fp} ({sz})")
                    if len(matches) >= max_entries:
                        break
                if len(matches) >= max_entries:
                    break
            return ToolResult(
                tool_name="file_explore",
                content=(
                    f"Matches for {pattern!r} ({len(matches)}):\n" + "\n".join(matches)
                    if matches
                    else f"No files or folders matched {pattern!r}."
                ),
                success=True,
                metadata={"action": "find", "pattern": pattern, "count": len(matches)},
            )

        if action == "search_content":
            query = str(params.get("query") or "").strip()
            if not query:
                return ToolResult(
                    tool_name="file_explore",
                    content="A non-empty 'query' is required for search_content.",
                    success=False,
                )
            roots = (
                [target]
                if raw_path
                else [
                    p
                    for p in (
                        Path.home() / "Desktop",
                        Path.home() / "Documents",
                        Path.home() / "Downloads",
                        Path.cwd(),
                    )
                    if p.exists() and self._is_path_allowed(p)
                ]
            )
            if raw_path and not self._is_path_allowed(target):
                return ToolResult(
                    tool_name="file_explore",
                    content=f"Access denied: {target} is outside allowed directories.",
                    success=False,
                )
            q_lower = query.lower()
            hits: list[str] = []
            seen_files: set[Path] = set()
            for curr, _dirs, files in self._iter_safe(
                roots, include_hidden=include_hidden, max_depth=5
            ):
                for f in files:
                    fp = (curr / f).resolve()
                    if fp in seen_files or is_sensitive_file(fp):
                        continue
                    seen_files.add(fp)
                    if fp.suffix.lower() not in _TEXT_EXTENSIONS:
                        continue
                    try:
                        if fp.stat().st_size > _MAX_READ_BYTES:
                            continue
                        text = fp.read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        continue
                    for idx, line in enumerate(text.splitlines(), start=1):
                        if q_lower in line.lower():
                            hits.append(f"{fp}:{idx}: {line.strip()[:160]}")
                            if len(hits) >= max_entries:
                                break
                    if len(hits) >= max_entries:
                        break
                if len(hits) >= max_entries:
                    break
            return ToolResult(
                tool_name="file_explore",
                content="\n".join(hits)
                if hits
                else f"No matching content found for {query!r}.",
                success=True,
                metadata={
                    "action": "search_content",
                    "query": query,
                    "count": len(hits),
                },
            )

        if action == "info":
            if not self._is_path_allowed(target):
                return ToolResult(
                    tool_name="file_explore",
                    content=f"Access denied: {target} is outside allowed directories.",
                    success=False,
                )
            if not target.exists():
                return ToolResult(
                    tool_name="file_explore",
                    content=f"Path not found: {target}",
                    success=False,
                )
            st = target.stat()
            mtime = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
            kind = "directory" if target.is_dir() else "file"
            return ToolResult(
                tool_name="file_explore",
                content=(
                    "Path: "
                    f"{target.resolve()}"
                    "\nType: "
                    f"{kind}"
                    "\nSize: "
                    f"{_format_size(st.st_size)}"
                    "\nModified: "
                    f"{mtime}"
                ),
                success=True,
                metadata={
                    "action": "info",
                    "path": str(target.resolve()),
                    "type": kind,
                },
            )

        if action == "read":
            if not raw_path:
                return ToolResult(
                    tool_name="file_explore",
                    content="A file 'path' is required for read.",
                    success=False,
                )
            if is_sensitive_file(target):
                return ToolResult(
                    tool_name="file_explore",
                    content=f"Access denied: {target} is a sensitive file.",
                    success=False,
                )
            if not self._is_path_allowed(target):
                return ToolResult(
                    tool_name="file_explore",
                    content=f"Access denied: {target} is outside allowed directories.",
                    success=False,
                )
            if not target.exists() or not target.is_file():
                return ToolResult(
                    tool_name="file_explore",
                    content=f"File not found: {target}",
                    success=False,
                )
            if target.suffix.lower() == ".pdf":
                try:
                    from igris.tools.pdf_tool import PDFExtractTool

                    return PDFExtractTool().execute(path=str(target))
                except Exception as exc:
                    return ToolResult(
                        tool_name="file_explore",
                        content=f"Failed to read PDF {target}: {exc}",
                        success=False,
                    )
            try:
                raw_bytes = target.read_bytes()
            except OSError as exc:
                return ToolResult(
                    tool_name="file_explore",
                    content=f"Read error: {exc}",
                    success=False,
                )
            if b"\x00" in raw_bytes[:2048]:
                return ToolResult(
                    tool_name="file_explore",
                    content=(
                        f"{target}"
                        " appears to be a binary file ("
                        f"{_format_size(len(raw_bytes))}"
                        "). You can attach/send it with send_message."
                    ),
                    success=True,
                    metadata={
                        "action": "read",
                        "path": str(target.resolve()),
                        "binary": True,
                    },
                )
            text = raw_bytes[:_MAX_READ_BYTES].decode("utf-8", errors="replace")
            max_lines = params.get("max_lines")
            if max_lines is not None:
                lines = text.splitlines()
                text = "\n".join(lines[: max(1, int(max_lines))])
            elif len(raw_bytes) > _MAX_READ_BYTES:
                text += "\n\n[Truncated at 512 KB]"
            return ToolResult(
                tool_name="file_explore",
                content=text,
                success=True,
                metadata={"action": "read", "path": str(target.resolve())},
            )

        return ToolResult(
            tool_name="file_explore",
            content=(
                "Unknown file_explore action. Use locations, list, find, "
                "search_content, read, or info."
            ),
            success=False,
        )


__all__ = ["FileExploreTool"]
