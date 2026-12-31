"""Approval-gated website blocking workflow compatible with WEB Blocking.ps1.

Safety & isolation guarantees:
- Never toggles blindly: ``block`` and ``unblock`` are explicit, idempotent actions.
- Uses the exact ``# Web Handler by IGRIS: <domain>`` marker format used by
  ``C:\\Users\\yashv\\Documents\\Attachments\\Scripts\\WEB Blocking.ps1`` so
  blocked sites stay 100% compatible with option 2 ("Show blocked URLs").
- Never modifies the Windows hosts file or flushes DNS without an approved
  ``TIER_HIGH`` action-time approval bound to ``(action, domain, scope)``.
- Asks for the website domain and blocking scope when unclear (e.g. "block this
  website").
- Never silently elevates via UAC; returns ``elevation_required`` honestly if
  the running process lacks Administrator write access to the hosts file.
- Accepts injectable ``hosts_path``, ``backup_dir``, ``dns_flush_fn``, and
  ``is_admin_fn`` so tests run cleanly against temporary fixture files.
"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from igris.tasks.local_scripts import DEFAULT_SCRIPTS_ROOT
from igris.tools.approval_store import (
    STATUS_APPROVED,
    TIER_HIGH,
    ApprovalStore,
)

DEFAULT_HOSTS_PATH = Path(
    os.path.join(
        os.environ.get("SystemRoot", r"C:\Windows"),
        "System32",
        "drivers",
        "etc",
        "hosts",
    )
)
MARKER_PREFIX = "Web Handler by IGRIS"
SUPPORTED_SCOPE = "hosts_file"
_MARKER_RE = re.compile(
    r"#\s*(?:Web Handler by IGRIS|CodexSiteBlocker):\s*([a-z0-9.-]+)\s*$", re.IGNORECASE
)
_DOMAIN_RE = re.compile(
    r"^(?=.{1,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$"
)
_NEGATED_OR_EXPLANATORY_RE = re.compile(
    r"\b(?:don['’]?t|do\s+not|never|not\s+to|without|what\s+if|suppose|hypothetically|maybe|might|"
    r"how\s+(?:do|can|to)|explain|he\s+said|she\s+said|they\s+said|tutorial|for\s+example)\b",
    re.IGNORECASE,
)
_QUOTED_RE = re.compile(r'["“”\'`]')
_LEAD_RE = re.compile(
    r"^(?:(?:(?:hey|hi|hello)\s+)?(?:igris|jarvis)[,:\s]*)?"
    r"(?:please\s+|kindly\s+|(?:can|could|would)\s+you\s+)?",
    re.IGNORECASE,
)
_LIST_BLOCKED_RE = re.compile(
    r"^(?:(?:show|list|what|which)\s+(?:my\s+)?(?:websites?|sites?|urls?|domains?)\s+(?:are\s+)?blocked"
    r"|(?:show|list)\s+(?:my\s+)?blocked\s+(?:websites?|sites?|urls?|domains?))[?.!]*$",
    re.IGNORECASE,
)
_UNBLOCK_CMD_RE = re.compile(
    r"^(?:(?:use\s+(?:my\s+)?(?:web\s*blocker(?:\.ps1)?|web\s+blocking(?:\.ps1)?|hosts(?:\s+file)?)\s+(?:to\s+)?)?"
    r"(?:unblock|remove|allow)(?:\s+(?:the\s+)?(?:website|site|url|domain))?\s+(.+?)"
    r"|(?:remove|delete)\s+(.+?)\s+from\s+(?:my\s+)?(?:blocked\s+)?(?:websites?|sites?|urls?|domains?|block\s*list))[.!?]*$",
    re.IGNORECASE,
)
_BLOCK_CMD_RE = re.compile(
    r"^(?:(?:use\s+(?:my\s+)?(?:web\s*blocker(?:\.ps1)?|web\s+blocking(?:\.ps1)?|hosts(?:\s+file)?)\s+(?:to\s+)?)?"
    r"(?:block)(?:\s+(?:the\s+)?(?:website|site|url|domain))?\s+(.+?))[.!?]*$",
    re.IGNORECASE,
)
_UNSPECIFIED_SITE_RE = re.compile(
    r"^(?:this|that|the|a|an|my|some|it|website|site|url|domain|web\s*site|page|this\s+(?:website|site|url|domain|page)|a\s+(?:website|site|url|domain))$"
    "|^(?:this|that|the)\\s+(?:website|site|url|domain)\\s+(?:for\\s+me|"
    "in\\s+hosts(?:\\s+file)?|system[- ]?wide|in\\s+browser)$",
    re.IGNORECASE,
)
_BLOCKED_KEYWORDS = frozenset(
    {"localhost", "local", "igris", "igris.local", "127.0.0.1"}
)


def normalize_block_domain(value: str) -> str:
    """Validate and normalize a website URL or domain matching WEB Blocking.ps1."""
    raw = (value or "").strip().strip("\"'`<>.,;!?")
    if not raw:
        raise ValueError("Enter a website URL or domain (for example, example.com).")
    # Strip trailing scope phrases like "in hosts file" or "system-wide".
    raw = (
        re.sub(
            "\\s+(?:(?:in|via|using|with)\\s+(?:the\\s+)?(?:windows\\s+)"
            "?hosts(?:\\s+file)?|system[- "
            "]?wide|across\\s+all\\s+browsers|for\\s+me|on\\s+my\\s+(?:pc|laptop|"
            "computer))$",
            "",
            raw,
            flags=re.IGNORECASE,
        )
        .strip()
        .strip("\"'`<>.,;!?")
    )
    candidate = raw if re.match(r"^https?://", raw, re.IGNORECASE) else f"https://{raw}"
    parsed = urlsplit(candidate)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise ValueError("That does not look like a valid website URL or domain.")
    domain = parsed.hostname.encode("idna").decode("ascii").rstrip(".").lower()
    if domain.startswith("www."):
        domain = domain[4:]
    if domain in _BLOCKED_KEYWORDS or domain.endswith(
        (".local", ".internal", ".localhost")
    ):
        raise ValueError(f"Refusing to block local or reserved address '{domain}'.")
    if not _DOMAIN_RE.fullmatch(domain):
        raise ValueError(
            (
                "Enter a domain such as example.com. IP addresses and single-label "
                "local names are not supported."
            )
        )
    return domain


def find_web_blocker_scripts(
    scripts_root: Path = DEFAULT_SCRIPTS_ROOT,
) -> List[Dict[str, str]]:
    """Statically detect existing host-based web-blocking scripts (read-only)."""
    root = Path(scripts_root)
    if not root.is_dir():
        return []
    found: List[Dict[str, str]] = []
    for entry in sorted(root.iterdir(), key=lambda p: p.name.casefold()):
        if not entry.is_file() or entry.suffix.casefold() not in {
            ".ps1",
            ".bat",
            ".cmd",
        }:
            continue
        name_low = entry.name.casefold()
        hint_match = any(tok in name_low for tok in ("block", "blocker", "hosts"))
        try:
            text = entry.read_bytes()[:65_536].decode("utf-8", errors="replace")
        except OSError:
            continue
        marker_match = (
            "web handler by igris" in text.casefold()
            or "codexsiteblocker" in text.casefold()
            or r"drivers\etc\hosts" in text.casefold()
        )
        if hint_match or marker_match:
            found.append({"script_name": entry.name, "script_path": str(entry)})
    return found


def list_blocked_domains(hosts_path: Path = DEFAULT_HOSTS_PATH) -> List[str]:
    """Return sorted unique domains blocked by WEB Blocking.ps1 / Igris markers."""
    target = Path(hosts_path)
    if not target.is_file():
        return []
    domains: set[str] = set()
    for line in target.read_text(encoding="utf-8", errors="replace").splitlines():
        m = _MARKER_RE.search(line)
        if m:
            domains.add(m.group(1).lower())
    return sorted(domains)


def parse_web_block_request(text: str) -> Optional[Dict[str, Any]]:
    """Parse an explicit affirmative website block/unblock/list command.

    Returns ``None`` for non-blocking prompts, negations, questions, or quotes.
    """
    cleaned = " ".join((text or "").strip().split())
    if not cleaned:
        return None
    if _NEGATED_OR_EXPLANATORY_RE.search(cleaned) or _QUOTED_RE.search(cleaned):
        return None
    body = _LEAD_RE.sub("", cleaned).strip()
    if not body:
        return None

    if _LIST_BLOCKED_RE.fullmatch(body):
        return {"action": "list"}

    if body.endswith("?"):
        return None

    # Detect explicit scope cues.
    scope_browser_only = bool(
        re.search(
            "\\b(?:only\\s+in\\s+(?:chrome|edge|firefox|brave|the\\s+browser)|"
            "browser[- ]only|extension\\s+only)\\b",
            body,
            re.IGNORECASE,
        )
    )
    scope_hosts = bool(
        re.search(
            (
                "\\b(?:hosts(?:\\s+file)?|system[- "
                "]?wide|all\\s+browsers|web\\s*blocker|web\\s+blocking)\\b"
            ),
            body,
            re.IGNORECASE,
        )
    )
    # Strip trailing scope qualifier from target fragment.
    unblock_m = _UNBLOCK_CMD_RE.fullmatch(body)
    block_m = _BLOCK_CMD_RE.fullmatch(body) if unblock_m is None else None
    if unblock_m is None and block_m is None:
        return None

    op = "unblock" if unblock_m is not None else "block"
    raw_target = (
        (unblock_m.group(1) or unblock_m.group(2) or "")
        if unblock_m is not None
        else (block_m.group(1) or "")
    ).strip()
    # Clean trailing filler like "for me" or "using WebBlocker.ps1" or scope qualifiers.
    raw_target = re.sub(
        "\\s+(?:(?:only\\s+in\\s+(?:chrome|edge|firefox|brave|the\\s+browser)|"
        "browser[- "
        "]only|extension\\s+only)|(?:using|via|with)\\s+(?:my\\s+)"
        "?(?:web\\s*blocker(?:\\.ps1)?|web\\s+blocking(?:\\.ps1)?|hosts(?:\\s+file)?)|"
        "in\\s+(?:the\\s+)?(?:windows\\s+)?hosts(?:\\s+file)?|system[- "
        "]?wide|across\\s+all\\s+browsers|for\\s+me)$",
        "",
        raw_target,
        flags=re.IGNORECASE,
    ).strip()

    if not raw_target or _UNSPECIFIED_SITE_RE.fullmatch(raw_target):
        return {
            "action": "clarify",
            "requested_op": op,
            "scope": "browser_only"
            if scope_browser_only
            else (SUPPORTED_SCOPE if scope_hosts else "unspecified"),
        }

    try:
        domain = normalize_block_domain(raw_target)
    except ValueError as exc:
        return {
            "action": "invalid",
            "requested_op": op,
            "raw_target": raw_target,
            "error": str(exc),
        }

    if scope_browser_only:
        return {
            "action": "unsupported_scope",
            "requested_op": op,
            "domain": domain,
            "scope": "browser_only",
        }

    return {
        "action": op,
        "domain": domain,
        "scope": SUPPORTED_SCOPE if scope_hosts else "hosts_file_default",
        "scope_explicit": scope_hosts,
    }


def _web_block_permission_key(
    action: str,
    domain: str,
    scope: str = SUPPORTED_SCOPE,
    hosts_path: Path = DEFAULT_HOSTS_PATH,
) -> str:
    resolved = str(Path(hosts_path).resolve()).casefold()
    digest = hashlib.sha256(
        f"{action}|{domain}|{scope}|{resolved}".encode("utf-8")
    ).hexdigest()[:16]
    return f"web_block:{action}:{digest}"


def _is_symlink_or_reparse(path: Path) -> bool:
    import stat

    try:
        st = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode):
        return True
    return bool(int(getattr(st, "st_file_attributes", 0) or 0) & 0x0400)


def _default_is_admin() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _default_flush_dns() -> Tuple[bool, str]:
    if sys.platform != "win32":
        return False, "DNS cache flush requires Windows."
    try:
        proc = subprocess.run(
            ["ipconfig", "/flushdns"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if proc.returncode == 0:
            return True, "Flushed Windows DNS cache."
        return False, f"DNS flush exited with code {proc.returncode}."
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"DNS flush failed: {exc}"


def _atomic_write_hosts_with_backup(
    hosts_path: Path, lines: List[str], backup_dir: Path
) -> Path:
    if _is_symlink_or_reparse(backup_dir):
        raise OSError(
            "Refusing to write backups into a symlinked or reparse directory."
        )
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    backup_path = backup_dir / f"hosts-{stamp}.bak"
    original_bytes = hosts_path.read_bytes()
    backup_path.write_bytes(original_bytes)

    newline = "\r\n" if b"\r\n" in original_bytes else "\n"
    payload = (newline.join(lines) + newline).encode("utf-8")

    fd, tmp_name = tempfile.mkstemp(
        prefix=".hosts-", suffix=".tmp", dir=str(hosts_path.parent)
    )
    fd_owned = True
    try:
        with os.fdopen(fd, "wb") as fh:
            fd_owned = False
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, hosts_path)
    finally:
        if fd_owned:
            os.close(fd)
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    return backup_path


def apply_web_block_change(
    action: str,
    domain: str,
    *,
    scope: str = SUPPORTED_SCOPE,
    approval_id: str = "",
    approval_store: Optional[ApprovalStore] = None,
    hosts_path: Path = DEFAULT_HOSTS_PATH,
    backup_dir: Optional[Path] = None,
    is_admin_fn: Optional[Callable[[], bool]] = None,
    dns_flush_fn: Optional[Callable[[], Tuple[bool, str]]] = None,
    scripts_root: Path = DEFAULT_SCRIPTS_ROOT,
) -> Dict[str, Any]:
    """Queue approval or apply an explicit, verified hosts-file block/unblock."""
    if action not in {"block", "unblock"}:
        return {
            "ok": False,
            "status": "invalid_action",
            "message": f"Unsupported action: {action!r}.",
        }
    if scope != SUPPORTED_SCOPE:
        return {
            "ok": False,
            "status": "unsupported_scope",
            "message": (
                f"Scope '{scope}' is not supported automatically. Igris supports "
                "system-wide Windows "
                "hosts-file blocking compatible with WEB Blocking.ps1."
            ),
        }
    try:
        norm = normalize_block_domain(domain)
    except ValueError as exc:
        return {"ok": False, "status": "invalid_domain", "message": str(exc)}

    store = approval_store or ApprovalStore()
    owns_store = approval_store is None
    target_hosts = Path(hosts_path)
    resolved_hosts = str(target_hosts.resolve())
    perm_key = _web_block_permission_key(action, norm, SUPPORTED_SCOPE, target_hosts)
    scripts = find_web_blocker_scripts(scripts_root)
    script_ref = scripts[0]["script_name"] if scripts else "WEB Blocking.ps1"

    try:
        if _is_symlink_or_reparse(target_hosts):
            return {
                "ok": False,
                "status": "unsafe_path",
                "action": action,
                "domain": norm,
                "message": (
                    "Refusing to target symlinked or reparse hosts path: `"
                    f"{target_hosts}"
                    "`."
                ),
            }
        if not approval_id:
            pending = store.queue_action(
                action_type="web_block_change",
                description=(
                    f"{action.capitalize()} {norm} and www.{norm} in Windows hosts "
                    "file "
                    f"(system-wide, all browsers, compatible with {script_ref})"
                ),
                payload={
                    "action": action,
                    "domain": norm,
                    "www_domain": f"www.{norm}",
                    "scope": SUPPORTED_SCOPE,
                    "hosts_path": resolved_hosts,
                    "compatible_script": script_ref,
                },
                permission_key=perm_key,
                tier=TIER_HIGH,
                ttl_hours=1,
            )
            return {
                "ok": True,
                "status": "confirmation_required",
                "action": action,
                "domain": norm,
                "scope": SUPPORTED_SCOPE,
                "approval_id": pending.id,
                "compatible_scripts": scripts,
                "message": (
                    f"Approval required ({pending.id}) before modifying the Windows "
                    "hosts file.\n"
                    f"- Action: {action} `{norm}` and `www.{norm}`\n"
                    "- Scope: system-wide Windows hosts file (all browsers, marker "
                    f"`{MARKER_PREFIX}`, compatible with `{script_ref}`)\n"
                    "- Nothing has been changed yet. Approve the pending action in the "
                    "Approval bell, then confirm to apply."
                ),
            }

        pending_action = store.get_action(approval_id)
        now_iso = datetime.now(timezone.utc).isoformat()
        if (
            pending_action is None
            or pending_action.status != STATUS_APPROVED
            or pending_action.action_type != "web_block_change"
            or pending_action.permission_key != perm_key
            or not pending_action.expires_at
            or pending_action.expires_at <= now_iso
        ):
            return {
                "ok": False,
                "status": "approval_denied",
                "action": action,
                "domain": norm,
                "scope": SUPPORTED_SCOPE,
                "message": (
                    "Approval ID is missing, unapproved, expired, already used, or "
                    "does not match this "
                    f"exact action/domain/scope/hosts target ({action} {norm}, "
                    "hosts_file). Hosts file was not modified."
                ),
            }
        payload = pending_action.payload or {}
        payload_hosts = str(payload.get("hosts_path") or "").strip()
        if (
            not payload_hosts
            or payload.get("action") != action
            or str(payload.get("domain") or "").lower() != norm
            or payload.get("scope") != SUPPORTED_SCOPE
            or str(Path(payload_hosts).resolve()).casefold()
            != resolved_hosts.casefold()
        ):
            return {
                "ok": False,
                "status": "approval_denied",
                "action": action,
                "domain": norm,
                "scope": SUPPORTED_SCOPE,
                "message": (
                    "Approval payload does not match this exact action, domain, scope, "
                    "or hosts file. "
                    "Hosts file was not modified."
                ),
            }

        # Check existence & elevation BEFORE consuming the approval so a valid
        # non-expired approval is not burned by a pre-flight failure.
        if not target_hosts.is_file():
            return {
                "ok": False,
                "status": "hosts_missing",
                "action": action,
                "domain": norm,
                "message": (
                    f"Hosts file not found: {target_hosts}. Nothing was modified."
                ),
            }

        admin_check = is_admin_fn or _default_is_admin
        if not admin_check():
            return {
                "ok": False,
                "status": "elevation_required",
                "action": action,
                "domain": norm,
                "scope": SUPPORTED_SCOPE,
                "compatible_scripts": scripts,
                "message": (
                    f"Hosts file was NOT modified: changing `{target_hosts}` "
                    "requires Administrator privileges, "
                    "and Igris will not elevate silently. Run Igris elevated or use "
                    f"`{scripts[0]['script_path'] if scripts else script_ref}` "
                    "interactively as Administrator."
                ),
            }

        # Atomically claim the single-use non-expired approval before any mutation.
        claimed = store.claim_approved_action(
            approval_id,
            action_type="web_block_change",
            permission_key=perm_key,
        )
        if claimed is None:
            return {
                "ok": False,
                "status": "approval_denied",
                "action": action,
                "domain": norm,
                "scope": SUPPORTED_SCOPE,
                "message": (
                    "Approval ID is unapproved, expired, already used, or does not "
                    "match this "
                    f"exact action/domain/scope/hosts target ({action} {norm}, "
                    "hosts_file). Hosts file was not modified."
                ),
            }

        existing_lines = target_hosts.read_text(
            encoding="utf-8", errors="replace"
        ).splitlines()
        blocked_now = {
            m.group(1).lower()
            for line in existing_lines
            if (m := _MARKER_RE.search(line))
        }

        if action == "block" and norm in blocked_now:
            return {
                "ok": True,
                "status": "already_blocked",
                "action": action,
                "domain": norm,
                "scope": SUPPORTED_SCOPE,
                "readback_verified": True,
                "message": (
                    "`"
                    f"{norm}"
                    "` (and `www."
                    f"{norm}"
                    "`) is already blocked in `"
                    f"{target_hosts}"
                    "` (no duplicate entries added)."
                ),
            }

        if action == "unblock" and norm not in blocked_now:
            return {
                "ok": True,
                "status": "not_blocked",
                "action": action,
                "domain": norm,
                "scope": SUPPORTED_SCOPE,
                "readback_verified": True,
                "message": (
                    "`"
                    f"{norm}"
                    "` is not currently blocked by Igris markers in `"
                    f"{target_hosts}"
                    "` (no change needed)."
                ),
            }

        if action == "block":
            marker = f"# {MARKER_PREFIX}: {norm}"
            new_lines = [
                *existing_lines,
                f"127.0.0.1\t{norm}\t{marker}",
                f"::1\t{norm}\t{marker}",
                f"127.0.0.1\twww.{norm}\t{marker}",
                f"::1\twww.{norm}\t{marker}",
            ]
        else:
            rm_re = re.compile(
                (
                    "#\\s*(?:Web Handler by IGRIS|CodexSiteBlocker):\\s*"
                    f"{re.escape(norm)}"
                    "\\s*$"
                ),
                re.IGNORECASE,
            )
            new_lines = [line for line in existing_lines if not rm_re.search(line)]

        if backup_dir is not None:
            bkp_dir = Path(backup_dir)
        elif target_hosts.resolve() == DEFAULT_HOSTS_PATH.resolve():
            bkp_dir = Path(scripts_root) / "hosts-backups"
        else:
            bkp_dir = target_hosts.parent / "hosts-backups"
        backup_path = _atomic_write_hosts_with_backup(target_hosts, new_lines, bkp_dir)
        verified_blocked = list_blocked_domains(target_hosts)
        verified_ok = (
            (norm in verified_blocked)
            if action == "block"
            else (norm not in verified_blocked)
        )
        if not verified_ok:
            return {
                "ok": False,
                "status": "verification_failed",
                "action": action,
                "domain": norm,
                "backup_path": str(backup_path),
                "message": (
                    "Hosts write completed but readback verification failed for `"
                    f"{norm}"
                    "`. Backup saved at `"
                    f"{backup_path}"
                    "`."
                ),
            }

        flush = dns_flush_fn or _default_flush_dns
        flushed, flush_msg = flush()
        verb = "Blocked" if action == "block" else "Unblocked"
        return {
            "ok": True,
            "status": "completed",
            "action": action,
            "domain": norm,
            "scope": SUPPORTED_SCOPE,
            "backup_path": str(backup_path),
            "readback_verified": True,
            "dns_flushed": flushed,
            "dns_message": flush_msg,
            "message": (
                f"{verb} `{norm}` and `www.{norm}` in `{target_hosts}` (verified by "
                "readback, "
                f"backup at `{backup_path}`). {flush_msg}"
            ),
        }
    finally:
        if owns_store:
            store.close()


def handle_web_block_command(
    text: str,
    *,
    approval_store: Optional[ApprovalStore] = None,
    approval_id: str = "",
    hosts_path: Path = DEFAULT_HOSTS_PATH,
    backup_dir: Optional[Path] = None,
    is_admin_fn: Optional[Callable[[], bool]] = None,
    dns_flush_fn: Optional[Callable[[], Tuple[bool, str]]] = None,
    scripts_root: Path = DEFAULT_SCRIPTS_ROOT,
) -> Optional[Dict[str, Any]]:
    "Handle explicit web block/unblock/clarify commands; returns ``None`` if unmatched."
    parsed = parse_web_block_request(text)
    if parsed is None or parsed["action"] == "list":
        return None

    scripts = find_web_blocker_scripts(scripts_root)
    script_note = (
        f"Existing local blocker found: `{scripts[0]['script_name']}`."
        if scripts
        else "No local hosts-blocker script was found in the Scripts folder."
    )

    if parsed["action"] == "clarify":
        op = parsed["requested_op"]
        return {
            "handled": True,
            "intent": f"web_{op}_clarify",
            "status": "needs_clarification",
            "needs_clarification": True,
            "compatible_scripts": scripts,
            "reply": (
                f"Which website domain or URL should I {op} (for example, "
                "`example.com`), "
                "and confirm the scope: system-wide Windows hosts file (all browsers, "
                "requires approval "
                f"and Administrator privileges)? {script_note} Nothing has been "
                "changed."
            ),
        }

    if parsed["action"] == "invalid":
        return {
            "handled": True,
            "intent": f"web_{parsed['requested_op']}_invalid",
            "ok": False,
            "status": "invalid_domain",
            "reply": (
                "Could not "
                f"{parsed['requested_op']}"
                " `"
                f"{parsed['raw_target']}"
                "`: "
                f"{parsed['error']}"
                " Nothing was changed."
            ),
        }

    if parsed["action"] == "unsupported_scope":
        return {
            "handled": True,
            "intent": f"web_{parsed['requested_op']}_unsupported_scope",
            "ok": False,
            "status": "unsupported_scope",
            "reply": (
                f"Browser-only blocking for `{parsed['domain']}` is not supported "
                "directly by Igris. "
                "Igris can manage system-wide Windows hosts-file blocking "
                "(compatible with "
                f"`{scripts[0]['script_name'] if scripts else 'WEB Blocking.ps1'}`) "
                "with action-time approval and Administrator privileges. Nothing was "
                "changed."
            ),
        }

    res = apply_web_block_change(
        parsed["action"],
        parsed["domain"],
        scope=SUPPORTED_SCOPE,
        approval_id=approval_id,
        approval_store=approval_store,
        hosts_path=hosts_path,
        backup_dir=backup_dir,
        is_admin_fn=is_admin_fn,
        dns_flush_fn=dns_flush_fn,
        scripts_root=scripts_root,
    )
    return {
        "handled": True,
        "intent": f"web_{parsed['action']}",
        **res,
        "reply": res["message"],
    }


__all__ = [
    "DEFAULT_HOSTS_PATH",
    "MARKER_PREFIX",
    "SUPPORTED_SCOPE",
    "apply_web_block_change",
    "find_web_blocker_scripts",
    "handle_web_block_command",
    "list_blocked_domains",
    "normalize_block_domain",
    "parse_web_block_request",
]
