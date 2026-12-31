"""Answer read-only questions about the running Igris build."""

from __future__ import annotations

import re

from igris import __build_version__

_SUBJECT = (
    r"(?:the\s+)?(?:igris(?:\s+(?:app|(?:desktop|mobile)(?:\s+app)?))?"
    r"|(?:this|your)\s+(?:(?:desktop|mobile)\s+)?app)"
)
_STATUS = r"(?:(?:new|latest|current)\s+)?(?:updates?|status|(?:build\s+)?version)"
_WHAT_IS = r"what(?:'?s|\s+is)"
_LEAD = re.compile(
    r"^(?:(?:hey|hi|hello)\s+igris(?:[,!:]\s*|\s+)"
    r"|igris(?:[,!:]\s*|\s+(?=(?:what|any|show|tell)\b)))?(?:please\s+)?",
    re.IGNORECASE,
)
_STATUS_QUESTION = re.compile(
    rf"(?:{_WHAT_IS}\s+(?:the\s+)?{_STATUS}(?:\s+(?:about|on|for|of)\s+{_SUBJECT})?"
    rf"|(?:any(?:\s+new)?|(?:the\s+)?latest)\s+updates?(?:\s+(?:about|on|for)\s+{_SUBJECT})?"
    rf"|{_STATUS}\s+(?:about|on|for|of)\s+{_SUBJECT}"
    rf"|(?:(?:{_WHAT_IS}|show(?:\s+me)?|tell\s+me)\s+)?{_SUBJECT}(?:'s)?\s+{_STATUS}"
    rf"|{_WHAT_IS}\s+new\s+(?:in|with)\s+{_SUBJECT}"
    rf"|{_WHAT_IS}\s+your\s+(?:current\s+)?(?:build|version)"
    rf"|what\s+(?:build|version)\s+(?:of\s+{_SUBJECT}\s+is\s+this|are\s+you))",
    re.IGNORECASE,
)


def igris_update_status_reply(text: str) -> str | None:
    """Return the running server build for a narrowly scoped status question."""
    normalized = " ".join(text.replace("\u2019", "'").replace("\u2018", "'").split())
    question = _LEAD.sub("", normalized, count=1)
    if not _STATUS_QUESTION.fullmatch(question.rstrip("?!. ")) and not re.fullmatch(
        r"(?:updates?|status)\s*\?+", question, re.IGNORECASE
    ):
        return None
    return (
        f"You're connected to Igris build {__build_version__}. "
        "See Settings → About for build and app details."
    )
