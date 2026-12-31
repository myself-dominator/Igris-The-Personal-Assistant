"""Task- and application-aware model & agent routing.

Analyzes an incoming user prompt to determine:
1. The target execution agent (``windows`` desktop operator, ``browser`` web
   operator, ``research`` deep-research pipeline, or ``chat`` general/tool
   orchestrator).
2. The task profile (``windows``, ``browser``, ``research``, ``coding``,
   ``reasoning``, ``quick_chat``, or ``general``) and detected application name.
3. The best available model for that task profile.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any, Dict, Iterable, Sequence

from igris.learning.routing.complexity import score_complexity

_GREETING_STRIP = re.compile(
    r"^(?:(?:hey|hi|hello)\s+)?(?:jarvis|igris)\b[,:\s]*",
    re.IGNORECASE,
)
_POLITE_STRIP = re.compile(r"^(?:please|kindly)\s+", re.IGNORECASE)

_QUESTION_LEAD = re.compile(
    r"^(?:how|what|why|when|where|who|which|can\s+you\s+explain|"
    r"could\s+you\s+explain|should|is|are|do|does|did|explain|describe)\b",
    re.IGNORECASE,
)

# Explicit prefixes always override question heuristics
_EXPLICIT_WINDOWS = re.compile(
    r"^(?:windows\s*:|on\s+(?:my\s+)?(?:windows(?:\s+pc)?|desktop|laptop)\b|"
    r"use\s+(?:my\s+)?(?:windows(?:\s+pc)?|desktop)\b)",
    re.IGNORECASE,
)
_EXPLICIT_BROWSER = re.compile(
    r"^(?:browser\s*:|(?:use|in)\s+(?:the\s+)?browser\b)",
    re.IGNORECASE,
)
_EXPLICIT_RESEARCH = re.compile(
    r"^(?:deep\s+research\b|research\b|deep\s+dive\b|"
    r"(?:search|check|summarize|find)\s+(?:across\s+)?(?:my\s+)?(?:emails?|inbox|messages?|notes?|drive|documents?|knowledge\s+base)\b)",
    re.IGNORECASE,
)

_ACTION_VERB = re.compile(
    r"\b(?:open|launch|start|run|close|quit|exit|kill|focus|switch\s+to|"
    r"minimize|maximize|resize|move|click|press|type|write|edit|compose|enter|create|save|find|download|scroll|select|mute|unmute|pause|resume|take\s+a?\s*screenshot|"
    r"navigate|visit|go\s+to|search|look\s+up|check|watch|play|fill|submit|browse)\b",
    re.IGNORECASE,
)

_WINDOWS_APPS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bnotepad\b", re.I), "Notepad"),
    (re.compile(r"\b(?:calculator|calc)\b", re.I), "Calculator"),
    (re.compile(r"\b(?:file\s+explorer|explorer)\b", re.I), "File Explorer"),
    (re.compile(r"\b(?:vs\s*code|vscode|visual\s+studio)\b", re.I), "VS Code"),
    (
        re.compile(
            r"\b(?:windows\s+terminal|terminal|powershell|cmd|command\s+prompt)\b", re.I
        ),
        "Terminal",
    ),
    (re.compile(r"\bspotify\b", re.I), "Spotify"),
    (re.compile(r"\bdiscord\b", re.I), "Discord"),
    (re.compile(r"\bslack\b", re.I), "Slack"),
    (re.compile(r"\b(?:ms\s+paint|paint)\b", re.I), "Paint"),
    (re.compile(r"\bsnipping\s+tool\b", re.I), "Snipping Tool"),
    (re.compile(r"\btask\s+manager\b", re.I), "Task Manager"),
    (
        re.compile(r"\b(?:control\s+panel|windows\s+settings)\b", re.I),
        "Windows Settings",
    ),
    (
        re.compile(
            r"\b(?:microsoft\s+word|word|excel|powerpoint|outlook|onenote)\b", re.I
        ),
        "Office",
    ),
    (re.compile(r"\b(?:vlc|obs|steam)\b", re.I), "Desktop App"),
    (re.compile(r"\b(?:chrome|microsoft\s+edge|edge|firefox)\b", re.I), "Browser App"),
)

_WINDOWS_WINDOW_OPS = re.compile(
    r"\b(?:list|show|check)\s+(?:open\s+)?windows\b|"
    r"\b(?:minimize|maximize|close|focus)\s+(?:the\s+)?(?:active\s+)?window\b|"
    r"\btake\s+(?:a\s+)?screenshot\b",
    re.IGNORECASE,
)

_URL_OR_DOMAIN = re.compile(
    r"(?:https?://\S+|localhost:\d+|(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|org|net|io|dev|ai|edu|gov|co|in)(?:[/?#]\S*)?)",
    re.IGNORECASE,
)

_WEB_APPS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\byoutube\b", re.I), "YouTube"),
    (re.compile(r"\bgmail\b", re.I), "Gmail"),
    (re.compile(r"\bgithub\b", re.I), "GitHub"),
    (re.compile(r"\bgoogle(?:\s+(?:docs|sheets|drive|calendar))?\b", re.I), "Google"),
    (re.compile(r"\bamazon\b", re.I), "Amazon"),
    (re.compile(r"\bwikipedia\b", re.I), "Wikipedia"),
    (re.compile(r"\breddit\b", re.I), "Reddit"),
    (re.compile(r"\bnotion\b", re.I), "Notion"),
    (re.compile(r"\blinear\b", re.I), "Linear"),
    (re.compile(r"\bfigma\b", re.I), "Figma"),
    (re.compile(r"\bnetflix\b", re.I), "Netflix"),
    (re.compile(r"\blinkedin\b", re.I), "LinkedIn"),
)

_BROWSER_PAGE_CUES = re.compile(
    r"\b(?:on\s+(?:the|this)\s+(?:page|website|site|tab)|web\s*page|scrape|fill\s+(?:the\s+)?form)\b",
    re.IGNORECASE,
)

_CODING_CUES = re.compile(
    r"\b(?:python|typescript|javascript|react|sql|bash|powershell|regex|debug|"
    r"traceback|refactor|compile|dockerfile|unit\s+test|stack\s+trace|code|bug)\b",
    re.IGNORECASE,
)

_EMBEDDING_MODEL_HINTS = (
    "embed",
    "minilm",
    "all-minilm",
    "bge-",
    "bge_",
    "e5-",
    "e5_",
    "gte-",
    "gte_",
    "nomic-bert",
    "sentence-transformers",
)

_SIZE_TAG_RE = re.compile(r"[:\-](\d+(?:\.\d+)?)\s*b\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class TaskRoutePlan:
    """Result of analyzing a task and selecting its model & agent."""

    task_kind: str
    target_agent: str
    target_model: str
    application: str
    reason: str
    complexity_score: float
    complexity_tier: str
    suggested_max_tokens: int
    managed_agent_id: str = ""
    managed_agent_name: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def is_embedding_model(model_id: str) -> bool:
    """Return True if *model_id* is an embedding-only model unsuitable for chat."""
    name = (model_id or "").strip().lower()
    if not name:
        return True
    leaf = name.rsplit("/", 1)[-1].split(":")[0]
    return any(hint in leaf for hint in _EMBEDDING_MODEL_HINTS)


def _strip_lead(query: str) -> str:
    text = _GREETING_STRIP.sub("", (query or "").strip())
    return _POLITE_STRIP.sub("", text).strip()


def _model_param_size(model_id: str) -> float:
    m = _SIZE_TAG_RE.search(model_id or "")
    if m:
        try:
            return float(m.group(1))
        except ValueError:
            pass
    lower = (model_id or "").lower()
    if any(tag in lower for tag in ("nano", "mini", "flash", "haiku", "tiny")):
        return 3.0
    if any(tag in lower for tag in ("sonnet", "pro")):
        return 32.0
    if any(tag in lower for tag in ("opus", "ultra", "large", "405b")):
        return 70.0
    return 0.0


def _score_model_for_task(
    model_id: str,
    task_kind: str,
    default_model: str,
) -> tuple[float, float]:
    "Return a sortable `(score, size)` tuple favoring the best model for *task_kind*."
    lower = model_id.lower()
    size = _model_param_size(model_id)
    score = 0.0

    if model_id == default_model:
        score += 1.0

    is_coder = any(tag in lower for tag in ("coder", "code", "deepseek", "codellama"))
    is_thinking = any(
        tag in lower for tag in ("qwen3.5", "qwen3", "qwq", "r1", "o1-", "o3-", "o4-")
    )
    is_tool_tuned = any(
        tag in lower
        for tag in ("hermes", "instruct", "qwen3", "llama3", "gpt-", "claude-")
    )

    if task_kind in ("windows", "browser"):
        if is_tool_tuned:
            score += 6.0
        if "qwen3" in lower:
            score += 6.0
        elif "hermes" in lower:
            score += 2.0
        if size >= 7:
            score += 2.0
        elif size > 0:
            score += 1.0
    elif task_kind == "coding":
        if is_coder:
            score += 10.0
        if size >= 7:
            score += 4.0
        if is_tool_tuned:
            score += 2.0
    elif task_kind in ("reasoning", "research"):
        if is_thinking:
            score += 8.0
        if size >= 7:
            score += 4.0
        elif size >= 4:
            score += 2.0
    elif task_kind == "quick_chat":
        # Prefer compact, fast local models for trivial/quick turns
        if 0 < size <= 4.5:
            score += 8.0
        elif 0 < size <= 9.0:
            score += 3.0
        if any(tag in lower for tag in ("flash", "mini", "haiku", "nano")):
            score += 6.0
    else:
        if size >= 4:
            score += 2.0

    return (score, size)


def select_model_for_task(
    task_kind: str,
    available_models: Sequence[str],
    *,
    default_model: str = "",
) -> str:
    """Pick the best non-embedding model from *available_models* for *task_kind*."""
    candidates = [
        m
        for m in dict.fromkeys(m.strip() for m in available_models if m and m.strip())
        if not is_embedding_model(m)
    ]
    if not candidates:
        return default_model

    if task_kind == "quick_chat":
        # Break ties in favor of smaller/faster models for quick chat
        best = max(
            candidates,
            key=lambda m: (
                _score_model_for_task(m, task_kind, default_model)[0],
                -(_model_param_size(m) or 999.0),
            ),
        )
        return best

    return max(
        candidates, key=lambda m: _score_model_for_task(m, task_kind, default_model)
    )


def classify_task(query: str) -> tuple[str, str, str]:
    """Classify *query* into `(task_kind, target_agent, application)`."""
    text = _strip_lead(query)
    if not text:
        return ("general", "chat", "")

    # 1. Explicit target directives always win
    if _EXPLICIT_WINDOWS.search(text):
        app = _detect_app_label(text, _WINDOWS_APPS) or "Windows Desktop"
        return ("windows", "windows", app)
    if _EXPLICIT_BROWSER.search(text):
        app = _detect_app_label(text, _WEB_APPS) or "Web Browser"
        return ("browser", "browser", app)
    if _EXPLICIT_RESEARCH.search(text):
        return ("research", "research", "Knowledge Base")

    is_question = bool(_QUESTION_LEAD.search(text))

    # 2. Implicit application/task detection (skip questions like "How do I open
    # Notepad?")
    if not is_question:
        # Never route website block/unblock or video-download requests to Browser
        # Operator.
        if re.match(
            r"^(?:(?:use\s+(?:my\s+)?(?:web\s*blocker(?:\.ps1)?|web\s+blocking(?:\.ps1)?|hosts(?:\s+file)?)\s+(?:to\s+)?)?(?:block|unblock)\b|download\s+(?:this\s+|the\s+)?(?:youtube|yt)\s+video\b)",
            text,
            re.IGNORECASE,
        ):
            return ("quick_chat", "chat", "Local Scripts")

        has_url = bool(_URL_OR_DOMAIN.search(text))
        web_app = _detect_app_label(text, _WEB_APPS)
        win_app = _detect_app_label(text, _WINDOWS_APPS)
        has_verb = bool(_ACTION_VERB.search(text))

        if (
            has_url
            or (web_app and (has_verb or _BROWSER_PAGE_CUES.search(text)))
            or _BROWSER_PAGE_CUES.search(text)
        ):
            return ("browser", "browser", web_app or "Web Browser")

        if _WINDOWS_WINDOW_OPS.search(text) or (win_app and has_verb):
            return ("windows", "windows", win_app or "Windows Desktop")

    # 3. Conversational / analytical profiles
    cr = score_complexity(text)
    if cr.signals.get("has_code") or _CODING_CUES.search(text):
        return ("coding", "chat", "Code")
    if (
        cr.signals.get("has_reasoning")
        or cr.signals.get("has_math")
        or cr.score >= 0.55
    ):
        return ("reasoning", "chat", "Reasoning")
    if cr.score <= 0.20 and len(text.split()) <= 10:
        return ("quick_chat", "chat", "Quick Chat")
    return ("general", "chat", "General")


def _detect_app_label(
    text: str,
    patterns: tuple[tuple[re.Pattern[str], str], ...],
) -> str:
    for pattern, label in patterns:
        if pattern.search(text):
            return label
    return ""


def _match_managed_agent(
    target_agent: str,
    managed_agents: Iterable[Dict[str, Any]],
) -> tuple[str, str]:
    for ag in managed_agents:
        if ag.get("status") == "archived":
            continue
        cfg = ag.get("config") or {}
        if target_agent == "windows" and cfg.get("desktop_actions") is True:
            return (str(ag.get("id", "")), str(ag.get("name", "Windows Operator")))
        if target_agent == "browser" and cfg.get("browser_preview") is True:
            return (str(ag.get("id", "")), str(ag.get("name", "Browser Operator")))
        if target_agent == "research" and ag.get("agent_type") == "deep_research":
            return (str(ag.get("id", "")), str(ag.get("name", "Deep Research")))
    return ("", "")


def plan_task_route(
    query: str,
    *,
    available_models: Sequence[str] = (),
    default_model: str = "",
    managed_agents: Sequence[Dict[str, Any]] = (),
) -> TaskRoutePlan:
    """Understand *query* and return the optimal agent + model routing plan."""
    cr = score_complexity(query or "")
    task_kind, target_agent, application = classify_task(query)
    target_model = select_model_for_task(
        task_kind,
        available_models,
        default_model=default_model,
    )
    ag_id, ag_name = _match_managed_agent(target_agent, managed_agents)

    agent_label = ag_name or (
        "Windows Operator"
        if target_agent == "windows"
        else "Browser Operator"
        if target_agent == "browser"
        else "Deep Research"
        if target_agent == "research"
        else "Chat Orchestrator"
    )
    reason_parts = [f"{application or task_kind} → {agent_label}"]
    if target_model:
        reason_parts.append(target_model)

    return TaskRoutePlan(
        task_kind=task_kind,
        target_agent=target_agent,
        target_model=target_model,
        application=application,
        reason=" · ".join(reason_parts),
        complexity_score=cr.score,
        complexity_tier=cr.tier,
        suggested_max_tokens=cr.suggested_max_tokens,
        managed_agent_id=ag_id,
        managed_agent_name=ag_name,
    )


__all__ = [
    "TaskRoutePlan",
    "classify_task",
    "is_embedding_model",
    "plan_task_route",
    "select_model_for_task",
]
