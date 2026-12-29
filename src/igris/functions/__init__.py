"""Index of Igris's separately editable functional units.

Each module in ``igris.functions`` owns one focused responsibility and can be
edited, reviewed, and tested independently:

| Functional unit       | Module                                     | Primary entry points |
|-----------------------|--------------------------------------------|----------------------|
| Rust policy bridge    | ``igris.functions.rust_bridge``            | ``validate_script_filename``, ``validate_script_entrypoint_arg``, ``validate_script_param_value``, ``sha256_bytes_hex``, ``classify_igris_command``, ``rust_backend_active`` |
| Script procedures     | ``igris.functions.script_procedures``      | ``ScriptProcedure``, ``ScriptProcedureStore``, ``validate_procedure_payload`` |
| Exact file operations | ``igris.functions.file_operations``        | ``create_file_exact``, ``edit_file_exact``, ``parse_direct_file_command`` |
| Harmless dry runs     | ``igris.functions.dry_run``                | ``dry_run_app_updates``, ``dry_run_procedure`` |
| Detached job runner   | ``igris.functions.job_runner``             | ``JobManager``, ``TERMINAL_STATUSES`` |
| Native Windows toasts | ``igris.functions.windows_toast``          | ``ensure_desktop_app_identity``, ``query_user_notification_state``, ``send_native_toast`` |
| Website blocker       | ``igris.functions.web_blocker``            | ``parse_web_block_request``, ``apply_web_block_change``, ``handle_web_block_command``, ``find_web_blocker_scripts`` |
| Direct command router | ``igris.functions.command_router``         | ``handle_direct_command``, ``format_inventory_reply``, ``format_procedures_reply``, ``format_jobs_reply`` |
"""

from igris.functions.command_router import (
    format_inventory_reply,
    format_jobs_reply,
    format_procedures_reply,
    handle_direct_command,
)
from igris.functions.dry_run import dry_run_app_updates, dry_run_procedure
from igris.functions.file_operations import (
    create_file_exact,
    edit_file_exact,
    parse_direct_file_command,
)
from igris.functions.job_runner import JOBS_DB_NAME, TERMINAL_STATUSES, JobManager
from igris.functions.rust_bridge import (
    classify_igris_command,
    is_sensitive_path,
    rust_backend_active,
    sha256_bytes_hex,
    validate_script_entrypoint_arg,
    validate_script_filename,
    validate_script_param_value,
)
from igris.functions.script_procedures import (
    PROCEDURES_FILE_NAME,
    ScriptProcedure,
    ScriptProcedureStore,
    validate_procedure_payload,
)
from igris.functions.web_blocker import (
    DEFAULT_HOSTS_PATH,
    MARKER_PREFIX,
    SUPPORTED_SCOPE,
    apply_web_block_change,
    find_web_blocker_scripts,
    handle_web_block_command,
    list_blocked_domains,
    normalize_block_domain,
    parse_web_block_request,
)
from igris.functions.windows_toast import (
    IGRIS_AUMID,
    IGRIS_DISPLAY_NAME,
    clear_toast_dedup_cache,
    ensure_desktop_app_identity,
    query_user_notification_state,
    send_native_toast,
)

FUNCTION_UNITS = {
    "rust_bridge": "src/igris/functions/rust_bridge.py",
    "script_procedures": "src/igris/functions/script_procedures.py",
    "file_operations": "src/igris/functions/file_operations.py",
    "dry_run": "src/igris/functions/dry_run.py",
    "job_runner": "src/igris/functions/job_runner.py",
    "windows_toast": "src/igris/functions/windows_toast.py",
    "web_blocker": "src/igris/functions/web_blocker.py",
    "command_router": "src/igris/functions/command_router.py",
}

__all__ = [
    "FUNCTION_UNITS",
    "IGRIS_AUMID",
    "IGRIS_DISPLAY_NAME",
    "JOBS_DB_NAME",
    "JobManager",
    "PROCEDURES_FILE_NAME",
    "ScriptProcedure",
    "ScriptProcedureStore",
    "TERMINAL_STATUSES",
    "classify_igris_command",
    "clear_toast_dedup_cache",
    "create_file_exact",
    "dry_run_app_updates",
    "dry_run_procedure",
    "edit_file_exact",
    "ensure_desktop_app_identity",
    "format_inventory_reply",
    "format_jobs_reply",
    "format_procedures_reply",
    "handle_direct_command",
    "is_sensitive_path",
    "parse_direct_file_command",
    "query_user_notification_state",
    "rust_backend_active",
    "send_native_toast",
    "sha256_bytes_hex",
    "validate_procedure_payload",
    "validate_script_entrypoint_arg",
    "validate_script_filename",
    "validate_script_param_value",
    "apply_web_block_change",
    "find_web_blocker_scripts",
    "handle_web_block_command",
    "list_blocked_domains",
    "normalize_block_domain",
    "parse_web_block_request",
]
