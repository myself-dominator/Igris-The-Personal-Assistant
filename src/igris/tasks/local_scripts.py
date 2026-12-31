"""Static local script discovery and reviewed-only execution runner.

Inspects top-level ``.bat``, ``.cmd``, and ``.ps1`` scripts under the user's
configured scripts directory (default: ``Documents\\Attachments\\Scripts``)
without executing unknown scripts.

Security boundary:
- Static discovery produces a read-only inventory (``reviewed=False``,
  ``executable=False``). A discovered menu label alone never authorizes
  execution.
- Only explicit ``ReviewedScriptOption`` entries pinned to a SHA-256 hash and a
  fixed validated ``--igris-<slug>`` automation entry point can execute.
- Rejects paths outside the configured root, symlinks, Windows NTFS
  junctions/reparse points, and scripts whose bytes changed since review.
- Requires ``TIER_HIGH`` approval in ``ApprovalStore`` (bound to script name,
  option ID, reviewed SHA-256, and parameter digest) before any destructive,
  elevation, installer, network, or external side-effect action.
- Preserves the existing ``Multifunction.bat`` option 2 update-all handler by
  delegating to :class:`igris.tasks.app_updates.AppUpdateRunner`.
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from igris.core.paths import get_config_dir
from igris.tasks.app_updates import (
    DEFAULT_BATCH_PATH,
    _acquire_file_lock,
    _kill_process_tree,
    _release_file_lock,
    start_default_app_updates_async,
)
from igris.tasks.app_updates import (
    ONESHOT_FLAG as UPDATE_ALL_FLAG,
)
from igris.tools.approval_store import (
    TIER_HIGH,
    ApprovalStore,
)

DEFAULT_SCRIPTS_ROOT = DEFAULT_BATCH_PATH.parent
MULTIFUNCTION_SHA256 = (
    "3161dfe634ff124387ec4345a7c65537e7513ed95c5acd80bd3533728d03fba7"
)
WEB_BLOCKING_SHA256 = "e28f2f7c1af4cc83ec000417b20eb8bd606efc9326f79b778e2cc409921449bc"
WEB_BLOCKING_LIST_FLAG = "--igris-list-blocked"
SCRIPT_EXTENSIONS = frozenset({".bat", ".cmd", ".ps1"})
MAX_SCRIPT_BYTES = 262_144
DEFAULT_SCRIPT_TIMEOUT_SECONDS = 300
LOCK_FILE_NAME = "local_scripts.lock"

RISK_LEVELS = frozenset(
    {"safe", "destructive", "elevation", "external", "network", "installer"}
)
_SAFE_ARG_RE = re.compile(r"^--igris-[a-z0-9][a-z0-9-]{1,48}$")
_SAFE_OPTION_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,48}$")
_UNSAFE_PARAM_CHARS = re.compile(r'[&|;<>^%"\'\r\n\x00`$]')
_REPARSE_ATTR = 0x0400

_METADATA_RE = re.compile(r"^\s*(?:::|REM|#)\s*IGRIS-OPTION\s*:\s*(.+)$", re.IGNORECASE)
_BAT_MENU_ECHO_RE = re.compile(r"^\s*echo\s+(\d{1,2})\.\s+(.+?)\s*$", re.IGNORECASE)
_BAT_CHOICE_GOTO_RE = re.compile(
    r'^\s*if\s+(?:/i\s+)?"%choice%"\s*==\s*"(\d{1,2})"\s+goto\s+:?([A-Za-z0-9_]+)',
    re.IGNORECASE,
)
_PS_MENU_WRITE_RE = re.compile(
    r"""^\s*Write-Host\s+['"]\s*(\d{1,2})\.\s+([^'"]+?)\s*['"]""", re.IGNORECASE
)
_PS_CHECKBOX_NAME_RE = re.compile(r"""^\s*Name\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
_PS_CHECKBOX_KEY_RE = re.compile(
    r"""^\s*Key\s*=\s*["']([A-Za-z0-9_-]+)["']""", re.IGNORECASE
)
_TITLE_RE = re.compile(r"^\s*title\s+(.+?)\s*$", re.IGNORECASE)
_PROMPT_INPUT_RE = re.compile(
    r"""(?:set\s+/p\s+([A-Za-z_][A-Za-z0-9_]*)\s*=|Read-Host\b)""", re.IGNORECASE
)
_ELEVATION_RE = re.compile(
    r"(?:-Verb\s+RunAs|\bnet\s+session\b|\bTest-IsAdministrator\b)", re.IGNORECASE
)
_DESTRUCTIVE_RE = re.compile(
    r"(?:\bcipher\s+/w:|\brd\s+/s|\bRemove-Item\b|\bdel\s+/[fsq]|\bDism\.exe\b|\btaskkill\b|\bStop-Process\b)",
    re.IGNORECASE,
)
_NETWORK_RE = re.compile(
    r"(?:\byt-dlp\b|\bdrivers\\etc\\hosts\b|\bClear-DnsClientCache\b)", re.IGNORECASE
)

_LIST_SCRIPTS_RE = re.compile(
    r"^(?:(?:(?:hey|hi|hello)\s+)?(?:igris|jarvis)[,:\s]*)?"
    r"(?:please\s+|kindly\s+|(?:can|could|would)\s+you\s+)?"
    "(?:(?:list|show|discover|scan|what(?:\\s+are)?)\\s+(?:all\\s+)?(?:my\\s+)"
    "?(?:local\\s+)?scripts?(?:\\s+(?:and\\s+)?options?)?(?:\\s+in\\s+[A-Za-z0-9_ "
    ".:\\\\-]+)?"
    "|(?:list|show|discover|scan)\\s+(?:the\\s+)?options?\\s+in\\s+[A-Za-z0-9_ "
    ".-]+\\.(?:bat|cmd|ps1))"
    r"[?.!]*$",
    re.IGNORECASE,
)
_NEGATED_OR_HYPOTHETICAL_RE = re.compile(
    r"\b(?:don['’]?t|do\s+not|never|not\s+to|without|what\s+if|suppose|hypothetically|maybe|might|how\s+(?:do|can|to)|explain)\b",
    re.IGNORECASE,
)
_PARAM_STOPWORDS = frozenset(
    {
        "run",
        "execute",
        "start",
        "open",
        "the",
        "my",
        "local",
        "script",
        "scripts",
        "option",
        "please",
        "kindly",
        "hey",
        "igris",
        "jarvis",
        "can",
        "you",
        "could",
        "in",
        "from",
        "on",
        "with",
        "for",
        "using",
        "to",
        "a",
        "an",
        "and",
    }
)

_SCRIPT_STATE_LOCK = threading.Lock()
_SCRIPT_EXEC_LOCK = threading.Lock()
_LAST_SCRIPT_RESULT: Dict[str, Any] = {"status": "idle"}


@dataclass(frozen=True)
class DiscoveredOption:
    """Read-only statically discovered option; never authorizes execution on its own."""

    option_id: str
    label: str
    source: (
        str  # "metadata" | "batch_menu" | "ps_menu" | "ps_checkbox" | "single_action"
    )
    handler: str = ""
    entrypoint_arg: str = ""
    risk_hint: str = "unreviewed"
    params: Tuple[str, ...] = ()
    reviewed: bool = False
    executable: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "option_id": self.option_id,
            "label": self.label,
            "source": self.source,
            "handler": self.handler,
            "entrypoint_arg": self.entrypoint_arg,
            "risk_hint": self.risk_hint,
            "params": list(self.params),
            "reviewed": self.reviewed,
            "executable": self.executable,
        }


@dataclass(frozen=True)
class DiscoveredScript:
    script_name: str
    script_path: str
    language: str
    sha256: str
    requires_elevation: bool
    has_interactive_prompts: bool
    has_oneshot_entrypoint: bool
    options: Tuple[DiscoveredOption, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "script_name": self.script_name,
            "script_path": self.script_path,
            "language": self.language,
            "sha256": self.sha256,
            "requires_elevation": self.requires_elevation,
            "has_interactive_prompts": self.has_interactive_prompts,
            "has_oneshot_entrypoint": self.has_oneshot_entrypoint,
            "options": [o.to_dict() for o in self.options],
        }


@dataclass(frozen=True)
class ReviewedScriptOption:
    """Explicit reviewed registration authorizing one fixed automation entry point."""

    script_name: str
    option_id: str
    label: str
    reviewed_sha256: str
    entrypoint_arg: str
    risk: str = "safe"
    aliases: Tuple[str, ...] = ()
    required_params: Tuple[str, ...] = ()
    param_validators: Dict[str, str] = field(default_factory=dict)
    delegate_app_updates: bool = False

    @property
    def requires_approval(self) -> bool:
        return self.risk != "safe" and not self.delegate_app_updates


DEFAULT_REVIEWED_OPTIONS: Tuple[ReviewedScriptOption, ...] = (
    ReviewedScriptOption(
        script_name=DEFAULT_BATCH_PATH.name,
        option_id="update_all_apps",
        label="Update installed apps (Multifunction.bat option 2)",
        reviewed_sha256=MULTIFUNCTION_SHA256,
        entrypoint_arg=UPDATE_ALL_FLAG,
        risk="installer",
        aliases=(
            "update all apps",
            "upgrade all apps",
            "upgrade all my apps",
            "update my apps",
            "upgrade my apps",
            "update installed apps",
            "update my installed apps",
            "update all software",
            "update all programs",
            "update all windows apps",
            "update apps",
            "multifunction option 2",
            "multifunction.bat option 2",
            "run app updates",
        ),
        delegate_app_updates=True,
    ),
    ReviewedScriptOption(
        script_name="WEB Blocking.ps1",
        option_id="show_blocked_urls",
        label="Show blocked URLs (WEB Blocking.ps1 option 2)",
        reviewed_sha256=WEB_BLOCKING_SHA256,
        entrypoint_arg=WEB_BLOCKING_LIST_FLAG,
        risk="safe",
        aliases=(
            "show blocked websites",
            "list blocked websites",
            "show blocked urls",
            "list blocked urls",
            "what websites are blocked",
            "which websites are blocked",
            "show my blocked sites",
            "list blocked sites",
        ),
    ),
)


def _is_symlink_or_reparse(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    import stat

    if stat.S_ISLNK(st.st_mode):
        return True
    attrs = int(getattr(st, "st_file_attributes", 0) or 0)
    return bool(attrs & _REPARSE_ATTR)


def _validate_script_path(root: Path, candidate: Path) -> Optional[Path]:
    "Ensure *candidate* is a direct, non-reparse regular file strictly inside *root*."
    if _is_symlink_or_reparse(root) or not root.is_dir():
        return None
    if _is_symlink_or_reparse(candidate):
        return None
    try:
        resolved_root = root.resolve()
        resolved_file = candidate.resolve()
    except OSError:
        return None
    if resolved_file.parent != resolved_root:
        return None
    if not resolved_file.is_file():
        return None
    if resolved_file.suffix.casefold() not in SCRIPT_EXTENSIONS:
        return None
    return resolved_file


def _infer_risk_hint(text: str) -> str:
    if _DESTRUCTIVE_RE.search(text):
        return "destructive"
    if _NETWORK_RE.search(text):
        return "network"
    if _ELEVATION_RE.search(text):
        return "elevation"
    return "unreviewed"


def _parse_metadata_options(lines: List[str]) -> List[DiscoveredOption]:
    options: List[DiscoveredOption] = []
    for line in lines:
        match = _METADATA_RE.match(line)
        if not match:
            continue
        fields: Dict[str, str] = {}
        for part in match.group(1).split("|"):
            if "=" not in part:
                continue
            k, v = part.split("=", 1)
            fields[k.strip().casefold()] = v.strip()
        option_id = fields.get("id", "").casefold()
        label = fields.get("label", "").strip()
        arg = fields.get("arg", "").strip()
        risk = fields.get("side_effect", "unreviewed").casefold()
        if not _SAFE_OPTION_ID_RE.fullmatch(option_id) or not label:
            continue
        if arg and not _SAFE_ARG_RE.fullmatch(arg):
            continue
        if risk not in RISK_LEVELS:
            risk = "unreviewed"
        params = tuple(
            p.strip().casefold()
            for p in fields.get("params", "").split(",")
            if p.strip() and re.fullmatch(r"[a-z][a-z0-9_]{0,24}", p.strip().casefold())
        )
        options.append(
            DiscoveredOption(
                option_id=option_id,
                label=label,
                source="metadata",
                entrypoint_arg=arg,
                risk_hint=risk,
                params=params,
            )
        )
    return options


def _parse_static_script(path: Path, root: Path) -> Optional[DiscoveredScript]:
    validated = _validate_script_path(root, path)
    if validated is None:
        return None
    try:
        st = os.lstat(validated)
        if st.st_size > MAX_SCRIPT_BYTES:
            return None
        raw = validated.read_bytes()
    except OSError:
        return None

    sha256 = hashlib.sha256(raw).hexdigest()
    text = raw.decode("utf-8", errors="replace")
    lines = text.splitlines()
    ext = validated.suffix.casefold()
    if ext == ".ps1":
        language = "powershell"
    elif re.search(r"^\s*:POWERSHELL\s*$", text, re.IGNORECASE | re.MULTILINE):
        language = "batch_ps_hybrid"
    else:
        language = "batch"

    requires_elevation = bool(_ELEVATION_RE.search(text))
    has_prompts = bool(_PROMPT_INPUT_RE.search(text))
    has_oneshot = bool(re.search(r"--igris-[a-z0-9-]+", text, re.IGNORECASE))

    options: List[DiscoveredOption] = _parse_metadata_options(lines)

    if language == "batch":
        handlers: Dict[str, str] = {}
        for line in lines:
            m_goto = _BAT_CHOICE_GOTO_RE.match(line)
            if m_goto:
                handlers[m_goto.group(1)] = m_goto.group(2)
        for line in lines:
            m_menu = _BAT_MENU_ECHO_RE.match(line)
            if not m_menu:
                continue
            num, label = m_menu.group(1), m_menu.group(2).strip()
            if label.casefold() == "exit":
                continue
            arg = (
                UPDATE_ALL_FLAG
                if (validated.name.casefold() == "multifunction.bat" and num == "2")
                else ""
            )
            options.append(
                DiscoveredOption(
                    option_id=f"option_{num}",
                    label=label,
                    source="batch_menu",
                    handler=handlers.get(num, ""),
                    entrypoint_arg=arg,
                    risk_hint="installer" if arg else _infer_risk_hint(label),
                )
            )
    elif language == "powershell":
        for line in lines:
            m_ps = _PS_MENU_WRITE_RE.match(line)
            if not m_ps:
                continue
            num, label = m_ps.group(1), m_ps.group(2).strip()
            if label.casefold() == "exit":
                continue
            options.append(
                DiscoveredOption(
                    option_id=f"option_{num}",
                    label=label,
                    source="ps_menu",
                    risk_hint=_infer_risk_hint(text),
                )
            )
    elif language == "batch_ps_hybrid":
        pending_name: Optional[str] = None
        for line in lines:
            m_name = _PS_CHECKBOX_NAME_RE.match(line)
            if m_name:
                pending_name = m_name.group(1).strip()
                continue
            m_key = _PS_CHECKBOX_KEY_RE.match(line)
            if m_key and pending_name:
                key = m_key.group(1).strip().casefold()
                options.append(
                    DiscoveredOption(
                        option_id=f"checkbox_{key}",
                        label=pending_name,
                        source="ps_checkbox",
                        handler=key.upper(),
                        risk_hint=_infer_risk_hint(pending_name),
                    )
                )
                pending_name = None

    if not options:
        title = validated.stem
        for line in lines[:20]:
            m_title = _TITLE_RE.match(line)
            if m_title:
                title = m_title.group(1).strip()
                break
        prompt_params = tuple(
            sorted(
                {
                    m.group(1).casefold()
                    for m in _PROMPT_INPUT_RE.finditer(text)
                    if m.group(1)
                }
            )
        )
        options.append(
            DiscoveredOption(
                option_id="default",
                label=title,
                source="single_action",
                risk_hint=_infer_risk_hint(text),
                params=prompt_params,
            )
        )

    return DiscoveredScript(
        script_name=validated.name,
        script_path=str(validated),
        language=language,
        sha256=sha256,
        requires_elevation=requires_elevation,
        has_interactive_prompts=has_prompts,
        has_oneshot_entrypoint=has_oneshot,
        options=tuple(options),
    )


def discover_scripts(
    root: Path = DEFAULT_SCRIPTS_ROOT,
    *,
    reviewed: Tuple[ReviewedScriptOption, ...] = DEFAULT_REVIEWED_OPTIONS,
) -> List[DiscoveredScript]:
    """Statically discover top-level scripts and overlay explicit review status."""
    root = Path(root)
    if _is_symlink_or_reparse(root) or not root.is_dir():
        return []

    reviewed_map: Dict[Tuple[str, str], ReviewedScriptOption] = {
        (opt.script_name.casefold(), opt.entrypoint_arg.casefold()): opt
        for opt in reviewed
        if opt.entrypoint_arg
    }
    scripts: List[DiscoveredScript] = []
    for entry in sorted(root.iterdir(), key=lambda p: p.name.casefold()):
        if entry.suffix.casefold() not in SCRIPT_EXTENSIONS:
            continue
        parsed = _parse_static_script(entry, root)
        if parsed is None:
            continue
        annotated_options: List[DiscoveredOption] = []
        for opt in parsed.options:
            rev = reviewed_map.get(
                (parsed.script_name.casefold(), opt.entrypoint_arg.casefold())
            )
            is_reviewed = rev is not None and rev.reviewed_sha256 == parsed.sha256
            annotated_options.append(
                DiscoveredOption(
                    option_id=rev.option_id
                    if is_reviewed and rev is not None
                    else opt.option_id,
                    label=opt.label,
                    source=opt.source,
                    handler=opt.handler,
                    entrypoint_arg=opt.entrypoint_arg,
                    risk_hint=rev.risk
                    if is_reviewed and rev is not None
                    else opt.risk_hint,
                    params=rev.required_params
                    if is_reviewed and rev is not None
                    else opt.params,
                    reviewed=is_reviewed,
                    executable=is_reviewed,
                )
            )
        scripts.append(
            DiscoveredScript(
                script_name=parsed.script_name,
                script_path=parsed.script_path,
                language=parsed.language,
                sha256=parsed.sha256,
                requires_elevation=parsed.requires_elevation,
                has_interactive_prompts=parsed.has_interactive_prompts,
                has_oneshot_entrypoint=parsed.has_oneshot_entrypoint,
                options=tuple(annotated_options),
            )
        )
    return scripts


def _tokenize(text: str) -> set[str]:
    return {
        tok
        for tok in re.findall(r"[a-z0-9]+", (text or "").casefold())
        if len(tok) >= 2 and tok not in _PARAM_STOPWORDS
    }


def _extract_inline_params(text: str, required: Tuple[str, ...]) -> Dict[str, str]:
    found: Dict[str, str] = {}
    for name in required:
        pattern = re.compile(
            rf"\b{re.escape(name)}\s*[:=]\s*(?:\"([^\"]+)\"|'([^']+)'|(\S+))",
            re.IGNORECASE,
        )
        match = pattern.search(text)
        if match:
            found[name] = (
                match.group(1) or match.group(2) or match.group(3) or ""
            ).strip()
    if "url" in required and "url" not in found:
        url_match = re.search(r"https://[^\s\"'<>]+", text, re.IGNORECASE)
        if url_match:
            found["url"] = url_match.group(0).rstrip(".,;!?")
    return found


def _strip_command_lead(text: str) -> str:
    stripped = re.sub(
        r"^(?:(?:hey|hi|hello)\s+)?(?:igris|jarvis)[,:\s]*",
        "",
        text,
        flags=re.IGNORECASE,
    )
    stripped = re.sub(
        r"^(?:please|kindly|(?:can|could|would)\s+you)\s+",
        "",
        stripped,
        flags=re.IGNORECASE,
    )
    return stripped.strip()


_EXPLANATORY_OR_QUOTED_RE = re.compile(
    r"(?:[\"“”'`]|"
    r"\b(?:he\s+said|she\s+said|they\s+said|document(?:ed)?|mention(?:ed|s)?|means?|mean\b|"
    r"explained?|explain|why\s+does|why\s+did|what\s+does|phrase|example|tutorial|notes?|guide)\b)",
    re.IGNORECASE,
)


_FIND_SCRIPT_RE = re.compile(
    r"^(?:(?:(?:hey|hi|hello)\s+)?(?:igris|jarvis)[,:\s]*)?"
    r"(?:please\s+|kindly\s+|(?:can|could|would)\s+you\s+)?"
    r"(?:(?:find|locate|search\s+for)\s+(?:a\s+|the\s+|my\s+)?scripts?\s+(?:to|for|that)\s+"
    r"|which\s+scripts?\s+(?:can\s+|does\s+)?"
    r"|do\s+i\s+have\s+(?:a\s+)?scripts?\s+(?:to|for|that)\s+)(.+?)[?.!]*$",
    re.IGNORECASE,
)
_SCRIPT_SYNONYMS: Dict[str, Tuple[str, ...]] = {
    "block": ("block", "blocking", "blocker", "hosts", "web"),
    "website": ("web", "website", "url", "urls", "hosts", "block"),
    "websites": ("web", "website", "url", "urls", "hosts", "block"),
    "update": ("update", "upgrade", "winget", "apps", "multifunction"),
    "updates": ("update", "upgrade", "winget", "apps", "multifunction"),
    "apps": ("app", "apps", "winget", "installed", "update"),
    "clean": ("clean", "cleaner", "cleanup", "temp", "wipe", "space", "cache"),
    "space": ("space", "wipe", "cipher", "cleaner", "free"),
    "youtube": ("yt", "youtube", "video", "downloader", "yt-dlp"),
    "download": ("download", "downloader", "video", "yt", "yt-dlp"),
}


def find_matching_scripts(
    text: str,
    *,
    inventory: List[DiscoveredScript],
) -> Optional[Dict[str, Any]]:
    """Answer read-only questions asking which existing local script fits a task."""
    cleaned = " ".join((text or "").strip().split())
    if not cleaned or _NEGATED_OR_HYPOTHETICAL_RE.search(cleaned):
        return None
    m = _FIND_SCRIPT_RE.fullmatch(cleaned)
    if not m:
        return None
    raw_query = m.group(1)
    query_tokens = _tokenize(raw_query)
    if not query_tokens:
        return None
    expanded = set(query_tokens)
    for tok in query_tokens:
        expanded.update(_SCRIPT_SYNONYMS.get(tok, ()))

    matches: List[Tuple[int, DiscoveredScript, DiscoveredOption]] = []
    for script in inventory:
        script_tokens = _tokenize(script.script_name.replace(".", " "))
        for opt in script.options:
            opt_tokens = _tokenize(opt.label) | script_tokens
            if "web" in script_tokens and "block" in script_tokens:
                opt_tokens.update({"website", "websites", "url", "urls", "blocker"})
            if "yt" in script_tokens and "downloader" in script_tokens:
                opt_tokens.update({"youtube", "download", "video"})
            score = len(expanded & opt_tokens)
            if score >= 2:
                matches.append((score, script, opt))
    matches.sort(
        key=lambda item: (
            -item[0],
            not item[2].reviewed,
            item[1].script_name.casefold(),
        )
    )
    if not matches:
        return {
            "status": "no_matching_script",
            "matches": [],
            "reply": (
                "No local script in the configured Scripts folder matched `"
                f"{raw_query}"
                "`."
            ),
        }
    lines = []
    payload_matches = []
    seen = set()
    for _, script, opt in matches:
        key = (script.script_name, opt.option_id)
        if key in seen:
            continue
        seen.add(key)
        state = "reviewed" if opt.reviewed else f"unreviewed ({opt.risk_hint})"
        lines.append(f"- {script.script_name} → {opt.label} [{state}]")
        payload_matches.append(
            {
                "script_name": script.script_name,
                "option_id": opt.option_id,
                "label": opt.label,
                "reviewed": opt.reviewed,
                "executable": opt.executable,
                "risk_hint": opt.risk_hint,
            }
        )
        if len(lines) >= 6:
            break
    return {
        "status": "script_matches",
        "matches": payload_matches,
        "reply": "Matching local script(s) (read-only lookup, nothing executed):\n"
        + "\n".join(lines),
    }


def match_script_task(
    text: str,
    *,
    inventory: List[DiscoveredScript],
    reviewed: Tuple[ReviewedScriptOption, ...] = DEFAULT_REVIEWED_OPTIONS,
    params: Optional[Dict[str, str]] = None,
) -> Optional[Dict[str, Any]]:
    """Match an affirmative typed/spoken command to inventory or reviewed options.

    Requires whole-alias command phrasing (never substring matching inside
    arbitrary prose, quoted text, negated sentences, or explanatory questions).
    """
    cleaned = " ".join((text or "").strip().split())
    if not cleaned:
        return None
    if _LIST_SCRIPTS_RE.fullmatch(cleaned):
        return {"status": "list_inventory", "scripts": [s.to_dict() for s in inventory]}
    if _NEGATED_OR_HYPOTHETICAL_RE.search(cleaned) or _EXPLANATORY_OR_QUOTED_RE.search(
        cleaned
    ):
        return None

    command_body = _strip_command_lead(cleaned)
    is_question = command_body.endswith("?")
    core = command_body.rstrip(".!?").strip()
    core_no_verb = re.sub(
        r"^(?:run|execute|start|use)\s+", "", core, flags=re.IGNORECASE
    ).strip()
    core_lower = core.casefold()
    core_no_verb_lower = core_no_verb.casefold()

    # 1. Exact whole-alias match against explicitly reviewed options.
    matched_reviewed: List[ReviewedScriptOption] = []
    for opt in reviewed:
        is_readonly_query = opt.risk == "safe" and (
            opt.option_id.startswith("show_") or opt.option_id.startswith("list_")
        )
        if is_question and not is_readonly_query:
            continue
        alias_forms = {a.casefold() for a in opt.aliases}
        alias_forms.add(opt.label.casefold())
        # Allow "<alias>" optionally followed by inline "param=value" suffix only.
        exact_hit = core_lower in alias_forms or core_no_verb_lower in alias_forms
        if not exact_hit and opt.required_params:
            for alias in alias_forms:
                if core_no_verb_lower.startswith(alias + " ") and re.search(
                    r"\b(?:with\s+)?[a-z][a-z0-9_]*\s*[:=]|https://",
                    core_no_verb_lower[len(alias) :],
                ):
                    exact_hit = True
                    break
        if exact_hit:
            matched_reviewed.append(opt)

    if matched_reviewed:
        if len(matched_reviewed) > 1:
            return {
                "status": "ambiguous",
                "candidates": [
                    {
                        "script_name": m.script_name,
                        "option_id": m.option_id,
                        "label": m.label,
                        "reviewed": True,
                    }
                    for m in matched_reviewed
                ],
                "reply": (
                    (
                        "Multiple script options match that request. Which one should "
                        "I use?\n"
                    )
                    + "\n".join(
                        f"- {m.script_name}: {m.label}" for m in matched_reviewed
                    )
                ),
            }
        chosen = matched_reviewed[0]
        merged_params = _extract_inline_params(command_body, chosen.required_params)
        if params:
            merged_params.update({k.casefold(): str(v) for k, v in params.items()})
        missing = [p for p in chosen.required_params if not merged_params.get(p)]
        if missing:
            return {
                "status": "missing_params",
                "registration": chosen,
                "missing": missing,
                "reply": (
                    f"{chosen.label}"
                    " needs "
                    f"{', '.join(missing)}"
                    ". Provide the missing value(s)."
                ),
            }
        return {"status": "matched", "registration": chosen, "params": merged_params}

    # 2. Explicit command targeting an unreviewed discovered option (report only, NEVER
    # execute).
    if is_question:
        return None
    if not re.match(
        r"^(?:run|execute|start|empty|clear|clean|delete|remove|wipe|download|block|unblock)\b",
        command_body,
        re.IGNORECASE,
    ):
        return None
    query_tokens = _tokenize(core_no_verb)
    if not query_tokens:
        return None
    expanded_query = set(query_tokens)
    for tok in query_tokens:
        if tok == "youtube":
            expanded_query.add("yt")
        elif tok == "video":
            expanded_query.add("downloader")
    unreviewed_hits: List[Dict[str, Any]] = []
    for script in inventory:
        script_tokens = _tokenize(script.script_name.replace(".", " "))
        for opt in script.options:
            if opt.reviewed:
                continue
            opt_tokens = _tokenize(opt.label) | script_tokens
            overlap = expanded_query & opt_tokens
            if len(overlap) >= 2 or (opt.label.casefold() == core_no_verb_lower):
                unreviewed_hits.append(
                    {
                        "script_name": script.script_name,
                        "option_id": opt.option_id,
                        "label": opt.label,
                        "risk_hint": opt.risk_hint,
                        "reviewed": opt.reviewed,
                    }
                )
    if unreviewed_hits:
        return {
            "status": "unreviewed",
            "candidates": unreviewed_hits,
            "reply": (
                "Found matching local script option(s), but they are not reviewed for "
                "safe "
                "noninteractive execution and were not run:\n"
                + "\n".join(
                    f"- {h['script_name']}: {h['label']} ({h['risk_hint']})"
                    for h in unreviewed_hits[:5]
                )
            ),
        }

    return None


def _script_approval_key(
    script_name: str, option_id: str, sha256: str, param_digest: str
) -> str:
    digest = hashlib.sha256(
        f"{script_name.casefold()}|{option_id}|{sha256}|{param_digest}".encode("utf-8")
    ).hexdigest()[:16]
    return f"local_script_run:{digest}"


def _validate_params(
    reg: ReviewedScriptOption, params: Dict[str, str]
) -> Tuple[Optional[List[str]], Optional[str]]:
    args: List[str] = []
    for name in reg.required_params:
        value = str(params.get(name) or "").strip()
        if not value:
            return None, f"Missing required parameter: {name}."
        if _UNSAFE_PARAM_CHARS.search(value) or len(value) > 256:
            return None, f"Invalid characters in parameter {name}."
        validator = reg.param_validators.get(name)
        if validator and not re.fullmatch(validator, value):
            return None, f"Parameter {name} does not match the expected format."
        args.extend([f"--{name}", value])
    return args, None


def _build_script_command(
    script_path: Path, entrypoint_arg: str, extra_args: List[str]
) -> List[str]:
    if script_path.suffix.casefold() == ".ps1":
        powershell = os.path.join(
            os.environ.get("SystemRoot", r"C:\Windows"),
            "System32",
            "WindowsPowerShell",
            "v1.0",
            "powershell.exe",
        )
        return [
            powershell,
            "-NoProfile",
            "-NonInteractive",
            "-WindowStyle",
            "Hidden",
            "-File",
            str(script_path),
            entrypoint_arg,
            *extra_args,
        ]
    cmd_exe = os.path.join(
        os.environ.get("SystemRoot", r"C:\Windows"),
        "System32",
        "cmd.exe",
    )
    return [cmd_exe, "/d", "/c", str(script_path), entrypoint_arg, *extra_args]


def _default_exec_script(
    cmd: List[str], timeout_seconds: float
) -> Tuple[int, str, str, bool]:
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
    proc = subprocess.Popen(cmd, **kwargs)
    try:
        stdout, stderr = proc.communicate(timeout=timeout_seconds)
        return int(proc.returncode or 0), stdout or "", stderr or "", False
    except subprocess.TimeoutExpired:
        _kill_process_tree(proc.pid)
        try:
            proc.kill()
        except OSError:
            pass
        try:
            stdout, stderr = proc.communicate(timeout=5)
        except (OSError, subprocess.SubprocessError):
            stdout, stderr = "", ""
        return 124, stdout or "", stderr or "", True


def _truncate_output(text: str, limit: int = 280) -> str:
    lines = [" ".join(line.split()) for line in (text or "").splitlines()]
    non_empty = [line for line in lines if line]
    return " | ".join(non_empty[-3:])[:limit]


def get_local_script_status() -> Dict[str, Any]:
    with _SCRIPT_STATE_LOCK:
        return dict(_LAST_SCRIPT_RESULT)


class LocalScriptRunner:
    """Runs only explicitly reviewed, hash-pinned, noninteractive script options."""

    def __init__(
        self,
        *,
        root: Path = DEFAULT_SCRIPTS_ROOT,
        reviewed: Tuple[ReviewedScriptOption, ...] = DEFAULT_REVIEWED_OPTIONS,
        approval_store: Optional[ApprovalStore] = None,
        lock_path: Optional[Path] = None,
        timeout_seconds: float = DEFAULT_SCRIPT_TIMEOUT_SECONDS,
        publish_fn: Optional[Callable[..., Dict[str, Any]]] = None,
        exec_fn: Optional[
            Callable[[List[str], float], Tuple[int, str, str, bool]]
        ] = None,
    ) -> None:
        self._root = Path(root)
        self._reviewed = reviewed
        self._approval_store = approval_store
        self._lock_path = (
            Path(lock_path) if lock_path else (get_config_dir() / LOCK_FILE_NAME)
        )
        self._timeout_seconds = timeout_seconds
        self._publish_fn = publish_fn
        self._exec_fn = exec_fn

    def _find_reviewed(
        self, script_name: str, option_id: str
    ) -> Optional[ReviewedScriptOption]:
        target_name = (script_name or "").strip().casefold()
        target_opt = (option_id or "").strip().casefold()
        for opt in self._reviewed:
            if (
                opt.script_name.casefold() == target_name
                and opt.option_id.casefold() == target_opt
            ):
                return opt
        return None

    def _emit(
        self, *, title: str, body: str, status: str, metadata: Dict[str, Any]
    ) -> Optional[Dict[str, Any]]:
        if self._publish_fn is None:
            return None
        return self._publish_fn(
            title=title, body=body, status=status, speak_text=title, metadata=metadata
        )

    def run(
        self,
        script_name: str,
        option_id: str,
        *,
        params: Optional[Dict[str, str]] = None,
        approval_id: str = "",
    ) -> Dict[str, Any]:
        if (
            not script_name
            or "/" in script_name
            or "\\" in script_name
            or ".." in script_name
            or ":" in script_name
        ):
            return {
                "status": "unsafe_path",
                "started": False,
                "message": (
                    "Script path must be a single filename directly inside the "
                    "configured scripts root."
                ),
            }
        reg = self._find_reviewed(script_name, option_id)
        if reg is None:
            return {
                "status": "unreviewed",
                "started": False,
                "message": (
                    "That script option is not in the reviewed allowlist and will not "
                    "be executed."
                ),
            }
        if not _SAFE_ARG_RE.fullmatch(reg.entrypoint_arg):
            return {
                "status": "failed",
                "started": False,
                "message": "Reviewed entry point flag is invalid.",
            }

        # Always verify path safety, pinned SHA-256, and entry point BEFORE delegating
        # or executing.
        validated_path = _validate_script_path(self._root, self._root / reg.script_name)
        if validated_path is None:
            return {
                "status": "unsafe_path",
                "started": False,
                "message": (
                    "Script path is missing, symlinked/reparse, or outside the "
                    "configured scripts root."
                ),
            }

        try:
            raw = validated_path.read_bytes()
        except OSError as exc:
            return {
                "status": "failed",
                "started": False,
                "message": f"Cannot read script: {exc}",
            }

        actual_sha = hashlib.sha256(raw).hexdigest()
        if actual_sha != reg.reviewed_sha256:
            return {
                "status": "unreviewed_change",
                "started": False,
                "message": (
                    f"{reg.script_name}"
                    " changed since it was reviewed; re-review before executing."
                ),
            }

        if (
            reg.entrypoint_arg.casefold()
            not in raw.decode("utf-8", errors="replace").casefold()
        ):
            return {
                "status": "missing_entrypoint",
                "started": False,
                "message": (
                    f"{reg.script_name}"
                    " does not contain the fixed "
                    f"{reg.entrypoint_arg}"
                    " entry point."
                ),
            }

        if reg.delegate_app_updates:
            return start_default_app_updates_async(publish_fn=self._publish_fn)

        extra_args, param_err = _validate_params(reg, params or {})
        if param_err is not None or extra_args is None:
            return {
                "status": "missing_params",
                "started": False,
                "message": param_err or "Invalid parameters.",
            }

        param_digest = hashlib.sha256("|".join(extra_args).encode("utf-8")).hexdigest()[
            :16
        ]
        if reg.requires_approval:
            store = self._approval_store or ApprovalStore()
            owns_store = self._approval_store is None
            try:
                perm_key = _script_approval_key(
                    reg.script_name, reg.option_id, actual_sha, param_digest
                )
                if not approval_id:
                    pending = store.queue_action(
                        action_type="local_script_run",
                        description=(
                            f"Approve {reg.script_name} ({reg.label}, risk={reg.risk})"
                        ),
                        payload={
                            "script_name": reg.script_name,
                            "option_id": reg.option_id,
                            "sha256": actual_sha,
                            "risk": reg.risk,
                            "param_digest": param_digest,
                        },
                        permission_key=perm_key,
                        tier=TIER_HIGH,
                        ttl_hours=1,
                    )
                    return {
                        "status": "confirmation_required",
                        "started": False,
                        "approval_id": pending.id,
                        "message": (
                            "Approval required ("
                            f"{pending.id}"
                            ") before running "
                            f"{reg.script_name}"
                            ": "
                            f"{reg.label}"
                            "."
                        ),
                    }
                claimed = store.claim_approved_action(
                    approval_id,
                    action_type="local_script_run",
                    permission_key=perm_key,
                )
                if claimed is None:
                    return {
                        "status": "approval_denied",
                        "started": False,
                        "message": (
                            "Approval ID is missing, unapproved, expired, already "
                            "used, or does not match this script/hash/parameters."
                        ),
                    }
            finally:
                if owns_store:
                    store.close()

        if not _SCRIPT_EXEC_LOCK.acquire(blocking=False):
            return {
                "status": "already_running",
                "started": False,
                "message": "Another script job is already running.",
            }
        lock_handle = None
        try:
            lock_handle = _acquire_file_lock(self._lock_path)
            if lock_handle is None:
                return {
                    "status": "already_running",
                    "started": False,
                    "message": "Another script job holds the lock.",
                }

            with _SCRIPT_STATE_LOCK:
                _LAST_SCRIPT_RESULT.clear()
                _LAST_SCRIPT_RESULT.update(
                    {
                        "status": "running",
                        "script": reg.script_name,
                        "option": reg.option_id,
                    }
                )

            cmd = _build_script_command(validated_path, reg.entrypoint_arg, extra_args)
            start = time.monotonic()
            if self._exec_fn is not None:
                rc, stdout, stderr, timed_out = self._exec_fn(
                    cmd, self._timeout_seconds
                )
            else:
                rc, stdout, stderr, timed_out = _default_exec_script(
                    cmd, self._timeout_seconds
                )
            duration = round(time.monotonic() - start, 2)

            if timed_out:
                status, title = "timed_out", f"Script timed out: {reg.label}"
                body = (
                    f"{reg.script_name}"
                    " exceeded "
                    f"{int(self._timeout_seconds)}"
                    "s and was stopped."
                )
            elif rc == 0:
                status, title = "completed", f"Script completed: {reg.label}"
                snippet = _truncate_output(stdout)
                body = snippet or f"{reg.script_name} finished with exit code 0."
            else:
                status, title = "failed", f"Script failed: {reg.label}"
                snippet = _truncate_output(stderr or stdout)
                body = f"{reg.script_name} exited with code {rc}." + (
                    f" {snippet}" if snippet else ""
                )

            notif = self._emit(
                title=title,
                body=body,
                status=status,
                metadata={
                    "script_name": reg.script_name,
                    "option_id": reg.option_id,
                    "exit_code": rc,
                    "duration_seconds": duration,
                },
            )
            result = {
                "status": status,
                "started": True,
                "exit_code": rc,
                "title": title,
                "body": body,
                "duration_seconds": duration,
                "notification_id": notif["id"] if isinstance(notif, dict) else None,
            }
            with _SCRIPT_STATE_LOCK:
                _LAST_SCRIPT_RESULT.clear()
                _LAST_SCRIPT_RESULT.update(result)
            return result
        finally:
            _release_file_lock(lock_handle)
            _SCRIPT_EXEC_LOCK.release()


__all__ = [
    "DEFAULT_REVIEWED_OPTIONS",
    "DEFAULT_SCRIPTS_ROOT",
    "DiscoveredOption",
    "DiscoveredScript",
    "LocalScriptRunner",
    "MULTIFUNCTION_SHA256",
    "ReviewedScriptOption",
    "WEB_BLOCKING_LIST_FLAG",
    "WEB_BLOCKING_SHA256",
    "discover_scripts",
    "find_matching_scripts",
    "get_local_script_status",
    "match_script_task",
]
