"""Editable persistent local reviewed script procedures.

Stores reviewed procedure definitions in ``<config_dir>/script_procedures.json``.
A statically discovered script menu label never authorizes execution by itself:
every procedure must specify an allowed filename directly inside the configured
scripts root, a fixed ``--igris-<slug>`` automation entry point, a pinned
SHA-256 hash, explicit risk level, aliases, and parameter validators. Bytes are
always rechecked before execution, and side-effectful procedures keep
``TIER_HIGH`` approval gating.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from igris.core.paths import get_config_dir
from igris.functions.rust_bridge import (
    sha256_bytes_hex,
    validate_script_entrypoint_arg,
    validate_script_filename,
)
from igris.tasks.local_scripts import (
    DEFAULT_REVIEWED_OPTIONS,
    DEFAULT_SCRIPTS_ROOT,
    RISK_LEVELS,
    ReviewedScriptOption,
    _validate_script_path,
    discover_scripts,
)

PROCEDURES_FILE_NAME = "script_procedures.json"
_PROC_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,48}$")
_SHA256_RE = re.compile(r"^[a-f0-9]{64}$")
_FILE_LOCK = threading.RLock()


@dataclass(frozen=True)
class ScriptProcedure:
    """Editable persisted definition of one reviewed local script procedure."""

    procedure_id: str
    script_name: str
    option_id: str
    label: str
    reviewed_sha256: str
    entrypoint_arg: str
    risk: str = "safe"
    aliases: Tuple[str, ...] = ()
    required_params: Tuple[str, ...] = ()
    param_validators: Dict[str, str] = field(default_factory=dict)
    allowed_root: str = str(DEFAULT_SCRIPTS_ROOT)
    dry_run_supported: bool = True
    delegate_app_updates: bool = False
    enabled: bool = True
    notes: str = ""

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["aliases"] = list(self.aliases)
        data["required_params"] = list(self.required_params)
        data["requires_approval"] = (
            self.risk != "safe" and not self.delegate_app_updates
        )
        return data

    def to_reviewed_option(self) -> ReviewedScriptOption:
        return ReviewedScriptOption(
            script_name=self.script_name,
            option_id=self.option_id,
            label=self.label,
            reviewed_sha256=self.reviewed_sha256,
            entrypoint_arg=self.entrypoint_arg,
            risk=self.risk,
            aliases=self.aliases,
            required_params=self.required_params,
            param_validators=dict(self.param_validators),
            delegate_app_updates=self.delegate_app_updates,
        )


def validate_procedure_payload(
    raw: Dict[str, Any], *, default_root: Path = DEFAULT_SCRIPTS_ROOT
) -> ScriptProcedure:
    """Validate and normalize an editable procedure definition."""
    script_name = str(raw.get("script_name") or "").strip()
    if not validate_script_filename(script_name):
        raise ValueError(f"Invalid script filename: {script_name!r}")

    option_id = str(raw.get("option_id") or "").strip().casefold()
    if not _PROC_ID_RE.fullmatch(option_id):
        raise ValueError(f"Invalid option_id: {option_id!r}")

    proc_id = (
        str(
            raw.get("procedure_id")
            or f"{Path(script_name).stem.lower().replace(' ', '_')}_{option_id}"
        )
        .strip()
        .casefold()
    )
    if not _PROC_ID_RE.fullmatch(proc_id):
        raise ValueError(f"Invalid procedure_id: {proc_id!r}")

    label = " ".join(str(raw.get("label") or "").split())
    if not label or len(label) > 160:
        raise ValueError("Procedure label must be 1..160 characters.")

    entrypoint_arg = str(raw.get("entrypoint_arg") or "").strip()
    if not validate_script_entrypoint_arg(entrypoint_arg):
        raise ValueError(
            f"Invalid entrypoint_arg (expected --igris-<slug>): {entrypoint_arg!r}"
        )

    reviewed_sha256 = str(raw.get("reviewed_sha256") or "").strip().casefold()
    if not _SHA256_RE.fullmatch(reviewed_sha256):
        raise ValueError(
            "reviewed_sha256 must be a 64-character lowercase hex SHA-256 digest."
        )

    risk = str(raw.get("risk") or "unreviewed").strip().casefold()
    if risk not in RISK_LEVELS:
        raise ValueError(f"risk must be one of {sorted(RISK_LEVELS)}.")

    raw_aliases = raw.get("aliases") or []
    if not isinstance(raw_aliases, (list, tuple)):
        raise ValueError("aliases must be a list of strings.")
    aliases = tuple(
        dict.fromkeys(
            " ".join(str(a).split()).casefold()
            for a in raw_aliases
            if str(a).strip() and len(str(a).strip()) <= 100
        )
    )

    raw_params = raw.get("required_params") or []
    if not isinstance(raw_params, (list, tuple)):
        raise ValueError("required_params must be a list of identifiers.")
    required_params = tuple(
        p
        for p in (str(x).strip().casefold() for x in raw_params)
        if re.fullmatch(r"[a-z][a-z0-9_]{0,24}", p)
    )

    raw_validators = raw.get("param_validators") or {}
    if not isinstance(raw_validators, dict):
        raise ValueError("param_validators must be a dict of param -> regex.")
    param_validators: Dict[str, str] = {}
    for key, pattern in raw_validators.items():
        k = str(key).strip().casefold()
        pat = str(pattern).strip()
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,24}", k) or not pat or len(pat) > 200:
            raise ValueError(f"Invalid validator for parameter {k!r}.")
        re.compile(pat)  # validate syntax
        param_validators[k] = pat

    allowed_root = str(raw.get("allowed_root") or default_root).strip()
    root_path = Path(allowed_root)
    if not root_path.is_absolute():
        raise ValueError("allowed_root must be an absolute path.")

    return ScriptProcedure(
        procedure_id=proc_id,
        script_name=script_name,
        option_id=option_id,
        label=label,
        reviewed_sha256=reviewed_sha256,
        entrypoint_arg=entrypoint_arg,
        risk=risk,
        aliases=aliases,
        required_params=required_params,
        param_validators=param_validators,
        allowed_root=str(root_path),
        dry_run_supported=bool(raw.get("dry_run_supported", True)),
        delegate_app_updates=bool(raw.get("delegate_app_updates", False)),
        enabled=bool(raw.get("enabled", True)),
        notes=str(raw.get("notes") or "")[:300],
    )


def _seed_defaults(default_root: Path = DEFAULT_SCRIPTS_ROOT) -> List[ScriptProcedure]:
    seeded: List[ScriptProcedure] = []
    for opt in DEFAULT_REVIEWED_OPTIONS:
        seeded.append(
            ScriptProcedure(
                procedure_id=opt.option_id,
                script_name=opt.script_name,
                option_id=opt.option_id,
                label=opt.label,
                reviewed_sha256=opt.reviewed_sha256,
                entrypoint_arg=opt.entrypoint_arg,
                risk=opt.risk,
                aliases=opt.aliases,
                required_params=opt.required_params,
                param_validators=dict(opt.param_validators),
                allowed_root=str(default_root),
                dry_run_supported=True,
                delegate_app_updates=opt.delegate_app_updates,
                enabled=True,
                notes=(
                    "Dry run executes a copy against fake winget.cmd."
                    if opt.delegate_app_updates
                    else "Read-only listing before backup, UAC, and menu."
                ),
            )
        )
    return seeded


class ScriptProcedureStore:
    """Thread-safe JSON store for editable local reviewed script procedures."""

    def __init__(
        self,
        path: Optional[Path] = None,
        *,
        default_root: Path = DEFAULT_SCRIPTS_ROOT,
        seed_defaults: bool = True,
    ) -> None:
        self._path = (
            Path(path)
            if path is not None
            else (get_config_dir() / PROCEDURES_FILE_NAME)
        )
        self._default_root = Path(default_root)
        self._seed_defaults = seed_defaults

    @property
    def path(self) -> Path:
        return self._path

    def _atomic_save(self, items: List[ScriptProcedure]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = (
            json.dumps(
                {"version": 1, "procedures": [p.to_dict() for p in items]},
                indent=2,
                sort_keys=False,
            )
            + "\n"
        )
        fd, tmp_name = tempfile.mkstemp(
            prefix=".procedures-", suffix=".tmp", dir=str(self._path.parent)
        )
        fd_owned = True
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
                fd_owned = False
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, self._path)
        finally:
            if fd_owned:
                os.close(fd)
            if os.path.exists(tmp_name):
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass

    def _load_unlocked(self) -> List[ScriptProcedure]:
        if not self._path.exists():
            if not self._seed_defaults:
                return []
            defaults = _seed_defaults(self._default_root)
            self._atomic_save(defaults)
            return defaults
        data = json.loads(self._path.read_text(encoding="utf-8"))
        raw_list = data.get("procedures") if isinstance(data, dict) else data
        if not isinstance(raw_list, list):
            return []
        result: List[ScriptProcedure] = []
        for entry in raw_list:
            if not isinstance(entry, dict):
                continue
            try:
                result.append(
                    validate_procedure_payload(entry, default_root=self._default_root)
                )
            except (ValueError, re.error):
                continue
        return result

    def list_procedures(self, *, enabled_only: bool = False) -> List[ScriptProcedure]:
        with _FILE_LOCK:
            items = self._load_unlocked()
            return [p for p in items if p.enabled] if enabled_only else items

    def get_procedure(self, procedure_id: str) -> Optional[ScriptProcedure]:
        target = (procedure_id or "").strip().casefold()
        return next(
            (p for p in self.list_procedures() if p.procedure_id == target), None
        )

    def upsert_procedure(self, raw: Dict[str, Any]) -> ScriptProcedure:
        proc = validate_procedure_payload(raw, default_root=self._default_root)
        # Ensure allowed_root matches default_root or an explicit existing non-reparse
        # dir.
        root_path = Path(proc.allowed_root)
        if root_path.resolve() != self._default_root.resolve():
            raise ValueError(
                (
                    "Procedure allowed_root must match configured scripts root ("
                    f"{self._default_root}"
                    ")."
                )
            )
        with _FILE_LOCK:
            items = self._load_unlocked()
            updated = [p for p in items if p.procedure_id != proc.procedure_id]
            updated.append(proc)
            self._atomic_save(updated)
        return proc

    def delete_procedure(self, procedure_id: str) -> bool:
        target = (procedure_id or "").strip().casefold()
        with _FILE_LOCK:
            items = self._load_unlocked()
            remaining = [p for p in items if p.procedure_id != target]
            if len(remaining) == len(items):
                return False
            self._atomic_save(remaining)
            return True

    def reviewed_options(self) -> Tuple[ReviewedScriptOption, ...]:
        return tuple(
            p.to_reviewed_option() for p in self.list_procedures(enabled_only=True)
        )

    def verify_procedure_bytes(self, proc: ScriptProcedure) -> Dict[str, Any]:
        """Recheck the script path, reparse safety, pinned SHA-256, and entry point."""
        root = Path(proc.allowed_root)
        validated = _validate_script_path(root, root / proc.script_name)
        if validated is None:
            return {"ok": False, "reason": "unsafe_path"}
        try:
            raw = validated.read_bytes()
        except OSError:
            return {"ok": False, "reason": "unreadable"}
        actual = sha256_bytes_hex(raw)
        if actual != proc.reviewed_sha256:
            return {"ok": False, "reason": "unreviewed_change", "actual_sha256": actual}
        if (
            proc.entrypoint_arg.casefold()
            not in raw.decode("utf-8", errors="replace").casefold()
        ):
            return {
                "ok": False,
                "reason": "missing_entrypoint",
                "actual_sha256": actual,
            }
        return {"ok": True, "path": str(validated), "actual_sha256": actual}

    def list_with_status(self) -> Dict[str, Any]:
        procs = self.list_procedures()
        inventory = discover_scripts(
            self._default_root, reviewed=self.reviewed_options()
        )
        entries = []
        for proc in procs:
            check = self.verify_procedure_bytes(proc)
            d = proc.to_dict()
            d["hash_verified"] = bool(check.get("ok"))
            d["verification_status"] = (
                "verified" if check.get("ok") else str(check.get("reason"))
            )
            entries.append(d)
        return {
            "store_path": str(self._path),
            "allowed_root": str(self._default_root),
            "procedures": entries,
            "scripts": [s.to_dict() for s in inventory],
        }


__all__ = [
    "PROCEDURES_FILE_NAME",
    "ScriptProcedure",
    "ScriptProcedureStore",
    "validate_procedure_payload",
]
