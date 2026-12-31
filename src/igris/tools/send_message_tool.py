"""Send messages or laptop files to any recipient via email or active channels."""

from __future__ import annotations

import json
import mimetypes
import os
import smtplib
from email.message import EmailMessage
from pathlib import Path
from typing import Any, List, Optional

from igris.channels._stubs import BaseChannel
from igris.core.config import DEFAULT_CONFIG_DIR
from igris.core.registry import ToolRegistry
from igris.core.types import ToolResult
from igris.security.file_policy import is_sensitive_file
from igris.tools._paths import resolve_allowed_dirs
from igris.tools._stubs import BaseTool, ToolSpec

_MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024


def _load_smtp_config() -> dict[str, Any]:
    "Resolve SMTP settings from environment variables or saved Gmail IMAP credentials."
    env_user = (
        os.environ.get("EMAIL_USERNAME") or os.environ.get("SMTP_USERNAME") or ""
    ).strip()
    env_pass = os.environ.get("EMAIL_PASSWORD") or os.environ.get("SMTP_PASSWORD") or ""
    env_host = (os.environ.get("SMTP_HOST") or "").strip()
    env_port = int(os.environ.get("SMTP_PORT") or 587)
    if env_user and env_pass:
        host = env_host or (
            "smtp.gmail.com" if env_user.lower().endswith("@gmail.com") else ""
        )
        if host:
            return {
                "source": "env",
                "email": env_user,
                "password": env_pass,
                "host": host,
                "port": env_port,
            }

    gmail_cfg_path = DEFAULT_CONFIG_DIR / "connectors" / "gmail_imap.json"
    if gmail_cfg_path.exists():
        try:
            data = json.loads(gmail_cfg_path.read_text(encoding="utf-8"))
            email_addr = (data.get("email") or "").strip()
            password = data.get("password") or ""
            if email_addr and password:
                imap_host = (data.get("imap_host") or "imap.gmail.com").lower()
                smtp_host = (
                    "smtp.gmail.com"
                    if "gmail" in imap_host or email_addr.lower().endswith("@gmail.com")
                    else imap_host.replace("imap.", "smtp.", 1)
                )
                return {
                    "source": "gmail_imap",
                    "email": email_addr,
                    "password": password,
                    "host": smtp_host,
                    "port": 587,
                }
        except Exception:
            pass

    return {}


@ToolRegistry.register("send_message")
class SendMessageTool(BaseTool):
    """Send messages, summaries, or files to email or channel recipients."""

    tool_id = "send_message"
    is_local = False

    def __init__(
        self,
        channel: BaseChannel | None = None,
        allowed_dirs: Optional[List[str]] = None,
    ) -> None:
        self._channel = channel
        self._allowed_dirs = [
            Path(d).expanduser().resolve() for d in resolve_allowed_dirs(allowed_dirs)
        ]

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(
            name="send_message",
            description=(
                "Send a message and/or attach laptop files to anyone via configured "
                "email "
                "(Gmail/SMTP) or messaging channels. Use action='status' first if "
                "unsure what "
                "send channels are ready."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["send", "status"],
                        "description": (
                            "'status' lists ready delivery methods; 'send' delivers "
                            "message/files."
                        ),
                    },
                    "recipient": {
                        "type": "string",
                        "description": (
                            "Email address (e.g. name@example.com) or messaging "
                            "channel/chat ID."
                        ),
                    },
                    "content": {
                        "type": "string",
                        "description": "Text message body or summary to send.",
                    },
                    "subject": {
                        "type": "string",
                        "description": "Optional email subject line.",
                    },
                    "attachments": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Optional list of local file paths to attach from this "
                            "laptop."
                        ),
                    },
                    "via": {
                        "type": "string",
                        "enum": ["auto", "email", "channel"],
                        "description": "Delivery transport (default: 'auto').",
                    },
                },
                "required": ["action"],
            },
            category="communication",
            required_capabilities=["communication:send"],
        )

    def _is_path_allowed(self, path: Path) -> bool:
        if not self._allowed_dirs:
            return True
        resolved = path.resolve()
        return any(
            resolved == d or resolved.is_relative_to(d) for d in self._allowed_dirs
        )

    def _validate_attachments(self, raw_paths: Any) -> tuple[list[Path], str | None]:
        if not raw_paths:
            return [], None
        if isinstance(raw_paths, str):
            raw_list = [raw_paths]
        elif isinstance(raw_paths, list):
            raw_list = [str(p) for p in raw_paths if p]
        else:
            return [], "Invalid attachments list."

        resolved_files: list[Path] = []
        total_bytes = 0
        for raw in raw_list:
            p = Path(str(raw).strip()).expanduser()
            if not p.is_absolute() and self._allowed_dirs:
                p = self._allowed_dirs[0] / p
            if is_sensitive_file(p):
                return [], f"Blocked sensitive file attachment: {p.name}"
            if not self._is_path_allowed(p):
                return [], f"Attachment outside allowed directories: {p}"
            if not p.exists() or not p.is_file():
                return [], f"Attachment not found: {p}"
            total_bytes += p.stat().st_size
            if total_bytes > _MAX_ATTACHMENT_BYTES:
                return [], "Total attachment size exceeds 20 MB limit."
            resolved_files.append(p.resolve())
        return resolved_files, None

    def execute(self, **params: Any) -> ToolResult:
        action = str(params.get("action") or "send").strip().lower()
        smtp_cfg = _load_smtp_config()

        if action == "status":
            methods = []
            if smtp_cfg:
                methods.append(
                    f"email: ready ({smtp_cfg['email']} via {smtp_cfg['host']})"
                )
            else:
                methods.append(
                    (
                        "email: not configured (connect Gmail IMAP in Data Sources or "
                        "set EMAIL_USERNAME/EMAIL_PASSWORD)"
                    )
                )
            if self._channel is not None:
                try:
                    ch_list = self._channel.list_channels()
                except Exception:
                    ch_list = []
                methods.append(
                    (
                        "channel: ready ("
                        f"{', '.join(ch_list) if ch_list else 'active bridge'}"
                        ")"
                    )
                )
            else:
                methods.append("channel: no live channel bridge active")
            return ToolResult(
                tool_name="send_message",
                content="\n".join(methods),
                success=True,
                metadata={
                    "email_ready": bool(smtp_cfg),
                    "channel_ready": self._channel is not None,
                },
            )

        if action != "send":
            return ToolResult(
                tool_name="send_message",
                content="Unknown send_message action. Use 'status' or 'send'.",
                success=False,
            )

        recipient = str(params.get("recipient") or "").strip()
        if not recipient:
            return ToolResult(
                tool_name="send_message",
                content="Recipient is required (email address or channel target).",
                success=False,
            )

        attachments_input = params.get("attachments") or params.get("attachment")
        attachment_paths, err = self._validate_attachments(attachments_input)
        if err:
            return ToolResult(tool_name="send_message", content=err, success=False)

        content = str(params.get("content") or "").strip()
        if not content and not attachment_paths:
            return ToolResult(
                tool_name="send_message",
                content=(
                    "Provide message 'content' or at least one file in 'attachments'."
                ),
                success=False,
            )
        if not content and attachment_paths:
            names = ", ".join(p.name for p in attachment_paths)
            content = f"Attached file(s): {names}"

        via = str(params.get("via") or "auto").strip().lower()
        use_email = via == "email" or (via == "auto" and "@" in recipient)

        if use_email:
            if not smtp_cfg:
                return ToolResult(
                    tool_name="send_message",
                    content=(
                        "Email sending is not configured yet. Connect Gmail IMAP in "
                        "Data Sources "
                        "(or set EMAIL_USERNAME / EMAIL_PASSWORD / SMTP_HOST)."
                    ),
                    success=False,
                )
            subject = str(params.get("subject") or "").strip() or (
                f"Shared file: {attachment_paths[0].name}"
                if len(attachment_paths) == 1
                else "Shared files from Igris"
                if attachment_paths
                else "Message from Igris"
            )
            msg = EmailMessage()
            msg["From"] = smtp_cfg["email"]
            msg["To"] = recipient
            msg["Subject"] = subject
            msg.set_content(content)

            for file_path in attachment_paths:
                mime_type, _ = mimetypes.guess_type(str(file_path))
                maintype, subtype = (
                    mime_type.split("/", 1)
                    if mime_type and "/" in mime_type
                    else ("application", "octet-stream")
                )
                msg.add_attachment(
                    file_path.read_bytes(),
                    maintype=maintype,
                    subtype=subtype,
                    filename=file_path.name,
                )

            try:
                with smtplib.SMTP(
                    smtp_cfg["host"], int(smtp_cfg["port"]), timeout=25
                ) as server:
                    server.ehlo()
                    server.starttls()
                    server.ehlo()
                    server.login(smtp_cfg["email"], smtp_cfg["password"])
                    server.send_message(msg)
            except Exception as exc:
                return ToolResult(
                    tool_name="send_message",
                    content=f"Failed to send email to {recipient}: {exc}",
                    success=False,
                )

            attached_names = [p.name for p in attachment_paths]
            detail = (
                (
                    "Sent email to "
                    f"{recipient}"
                    " with "
                    f"{len(attached_names)}"
                    " attachment(s): "
                    f"{', '.join(attached_names)}"
                )
                if attached_names
                else f"Sent email to {recipient} (subject: {subject})"
            )
            return ToolResult(
                tool_name="send_message",
                content=detail,
                success=True,
                metadata={
                    "transport": "email",
                    "from": smtp_cfg["email"],
                    "recipient": recipient,
                    "subject": subject,
                    "attachments": attached_names,
                },
            )

        # Fallback / non-email channel delivery
        if self._channel is not None:
            body = content
            if attachment_paths:
                body += "\n\nFiles referenced:\n" + "\n".join(
                    str(p) for p in attachment_paths
                )
            try:
                ok = self._channel.send(recipient, body)
            except Exception as exc:
                return ToolResult(
                    tool_name="send_message",
                    content=f"Channel send error: {exc}",
                    success=False,
                )
            if ok:
                return ToolResult(
                    tool_name="send_message",
                    content=f"Sent message to channel target {recipient}.",
                    success=True,
                    metadata={"transport": "channel", "recipient": recipient},
                )
            return ToolResult(
                tool_name="send_message",
                content=f"Failed to send message to channel target {recipient}.",
                success=False,
            )

        return ToolResult(
            tool_name="send_message",
            content=(
                f"Cannot deliver to {recipient!r}: provide an email address "
                "(name@domain.com) "
                "or enable/connect a messaging channel (Telegram, Slack, Discord, "
                "WhatsApp)."
            ),
            success=False,
        )


__all__ = ["SendMessageTool"]
