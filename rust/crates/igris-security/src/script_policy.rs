//! Deterministic script, command-intent, and hashing policy primitives.
//!
//! Used by Python's `igris.functions` package via PyO3 so script filenames,
//! automation entry-point flags, parameter values, SHA-256 verification, and
//! direct chat-command classification run through compiled, memory-safe Rust.

use once_cell::sync::Lazy;
use regex::Regex;
use sha2::{Digest, Sha256};

const ALLOWED_EXTENSIONS: &[&str] = &[".bat", ".cmd", ".ps1"];
const RESERVED_WINDOWS_NAMES: &[&str] = &[
    "con", "prn", "aux", "nul", "com1", "com2", "com3", "com4", "com5", "com6", "com7", "com8",
    "com9", "lpt1", "lpt2", "lpt3", "lpt4", "lpt5", "lpt6", "lpt7", "lpt8", "lpt9",
];

static SAFE_ARG_RE: Lazy<Regex> =
    Lazy::new(|| Regex::new(r"^--igris-[a-z0-9][a-z0-9-]{1,48}$").expect("valid arg regex"));

static UNSAFE_PARAM_RE: Lazy<Regex> =
    Lazy::new(|| Regex::new(r#"[&|;<>^%"'\r\n\x00`$]"#).expect("valid param regex"));

static LEAD_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?i)^(?:(?:hey|hi|hello)\s+)?(?:igris|jarvis)[,:\s]*").expect("valid lead regex")
});

static POLITE_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?i)^(?:please|kindly|(?:can|could|would)\s+you)\s+").expect("valid polite regex")
});

static QUICK_ACTION_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?i)^(?:(?:set|start)(?: a)? timer|add(?: a)? task|(?:save|open) note|(?:show|list)(?: my)? tasks|reschedule task)(?:\s|:|$)")
        .expect("valid quick action regex")
});

static LIST_SCRIPTS_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(
        r"(?i)^(?:(?:list|show|discover|scan|what(?:\s+are)?)\s+(?:all\s+)?(?:my\s+)?(?:local\s+)?scripts?(?:\s+(?:and\s+)?options?)?(?:\s+in\s+[A-Za-z0-9_ .:\\-]+)?|(?:list|show|discover|scan)\s+(?:the\s+)?options?\s+in\s+[A-Za-z0-9_ .-]+\.(?:bat|cmd|ps1))[?.!]*$",
    )
    .expect("valid list scripts regex")
});

static LIST_PROCEDURES_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(
        r"(?i)^(?:list|show|view|what(?:\s+are)?)\s+(?:all\s+)?(?:my\s+)?(?:saved\s+|local\s+|reviewed\s+)?(?:script\s+)?procedures?[?.!]*$",
    )
    .expect("valid list procedures regex")
});

static SHOW_BLOCKED_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(
        r"(?i)^(?:(?:show|list|what|which)\s+(?:my\s+)?(?:websites?|sites?|urls?)\s+(?:are\s+)?blocked|(?:show|list)\s+(?:my\s+)?blocked\s+(?:websites?|sites?|urls?))[?.!]*$",
    )
    .expect("valid show blocked regex")
});

static DRY_RUN_APP_UPDATES_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(
        r"(?i)^(?:dry[- ]?run|simulate|preview|test)\s+(?:(?:the|my)\s+)?(?:app\s+updates?|updat(?:e|ing)\s+(?:all\s+(?:of\s+)?(?:my\s+)?apps?|my\s+apps?)|multifunction(?:\.bat)?\s+option\s*2)[.!?]*$",
    )
    .expect("valid dry run app updates regex")
});

static APP_UPDATES_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(
        r#"(?i)^(?:(?:update|upgrade)\s+(?:all\s+(?:of\s+)?(?:my\s+)?apps?|my\s+apps?)|run\s+(?:app\s+updates?|multifunction(?:\.bat)?\s+option\s*2)|(?:go\s*to|run|open|execute)\s+['"]?C:\\Users\\Fixture\\Documents\\Attachments\\Scripts\\Multifunction\.bat['"]?(?:\s+(?:and\s+)?(?:run\s+)?(?:option\s*2|update(?:\s+all)?(?:\s+apps)?))?)[.!?]*$"#,
    )
    .expect("valid app updates regex")
});

static JOB_LIST_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(
        r"(?i)^(?:list|show|view|check)\s+(?:all\s+)?(?:my\s+)?(?:background\s+|recent\s+)?jobs?[?.!]*$",
    )
    .expect("valid job list regex")
});

static JOB_STATUS_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?i)^(?:job\s+status|status\s+of\s+job)\s+[a-f0-9]{6,32}[?.!]*$")
        .expect("valid job status regex")
});

static JOB_CANCEL_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(r"(?i)^(?:cancel|stop|abort)\s+job\s+[a-f0-9]{6,32}[.!?]*$")
        .expect("valid job cancel regex")
});

static FILE_CREATE_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(
        r#"(?i)^(?:create|make|new)\s+(?:an?\s+)?(?:empty\s+)?file\s+(?:"[^"]+"|'[^']+'|[A-Za-z]:\\[^\s]+)(?:\s+(?:with\s+(?:content|text)\s+|containing\s+)|[.!]?$)"#,
    )
    .expect("valid file create regex")
});

static FILE_EDIT_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(
        r#"(?i)^(?:edit\s+(?:the\s+)?file\s+|add\s+(?:the\s+|this\s+)?line\s+|remove\s+(?:the\s+|this\s+)?line\s+|replace\s+)"#,
    )
    .expect("valid file edit regex")
});

static NEGATED_OR_EXPLANATORY_RE: Lazy<Regex> = Lazy::new(|| {
    Regex::new(
        r#"(?i)\b(?:don['’]?t|do\s+not|never|not\s+to|without|what\s+if|suppose|hypothetically|how\s+(?:do|can|to)|explain|he\s+said|she\s+said|they\s+said|document(?:ed)?|mention(?:ed|s)?|means?|tutorial|for\s+example)\b"#,
    )
    .expect("valid negation regex")
});

static QUOTED_CHARS_RE: Lazy<Regex> =
    Lazy::new(|| Regex::new(r#"["“”'`]"#).expect("valid quote regex"));

/// Return `true` if `name` is a single safe top-level script filename.
pub fn validate_script_filename(name: &str) -> bool {
    if name.is_empty() || name.len() > 160 {
        return false;
    }
    if name != name.trim() || name.ends_with('.') {
        return false;
    }
    if name.contains('/') || name.contains('\\') || name.contains(':') || name.contains("..") {
        return false;
    }
    if name.bytes().any(|b| b < 0x20 || b == 0x7f) {
        return false;
    }
    let lower = name.to_ascii_lowercase();
    let Some(ext) = ALLOWED_EXTENSIONS.iter().find(|ext| lower.ends_with(**ext)) else {
        return false;
    };
    let stem = &lower[..lower.len() - ext.len()];
    if stem.is_empty() || stem.ends_with('.') || stem.ends_with(' ') {
        return false;
    }
    !RESERVED_WINDOWS_NAMES.contains(&stem)
}

/// Return `true` if `arg` matches the fixed `--igris-<slug>` automation flag format.
pub fn validate_script_entrypoint_arg(arg: &str) -> bool {
    SAFE_ARG_RE.is_match(arg.trim())
}

/// Return `true` if `value` is a safe bounded script parameter value.
pub fn validate_script_param_value(value: &str) -> bool {
    let trimmed = value.trim();
    !trimmed.is_empty() && trimmed.len() <= 256 && !UNSAFE_PARAM_RE.is_match(trimmed)
}

/// Return lowercase hexadecimal SHA-256 digest of `data`.
pub fn sha256_bytes_hex(data: &[u8]) -> String {
    let digest = Sha256::digest(data);
    let mut out = String::with_capacity(digest.len() * 2);
    for byte in digest {
        out.push_str(&format!("{byte:02x}"));
    }
    out
}

fn strip_lead(text: &str) -> String {
    let s = text.split_whitespace().collect::<Vec<_>>().join(" ");
    let s = LEAD_RE.replace(&s, "");
    let s = POLITE_RE.replace(&s, "");
    s.trim().to_string()
}

/// Classify a direct user command into a deterministic routing label.
pub fn classify_igris_command(text: &str) -> &'static str {
    let cleaned = strip_lead(text);
    if cleaned.is_empty() {
        return "none";
    }
    // Check explicit create/edit file commands before quote rejection because
    // exact paths and content values are commonly quoted.
    if !NEGATED_OR_EXPLANATORY_RE.is_match(&cleaned) {
        if FILE_CREATE_RE.is_match(&cleaned) {
            return "file_create";
        }
        if FILE_EDIT_RE.is_match(&cleaned)
            && (cleaned.contains(":\\") || cleaned.contains(" in ") || cleaned.contains(" to ") || cleaned.contains(" from "))
        {
            return "file_edit";
        }
    }
    if NEGATED_OR_EXPLANATORY_RE.is_match(&cleaned) {
        return "blocked_or_negated";
    }
    if QUICK_ACTION_RE.is_match(&cleaned) {
        return "quick_action";
    }
    if APP_UPDATES_RE.is_match(&cleaned) {
        return "app_updates";
    }
    if QUOTED_CHARS_RE.is_match(&cleaned) {
        return "blocked_or_negated";
    }
    if LIST_SCRIPTS_RE.is_match(&cleaned) {
        return "list_scripts";
    }
    if LIST_PROCEDURES_RE.is_match(&cleaned) {
        return "list_procedures";
    }
    if SHOW_BLOCKED_RE.is_match(&cleaned) {
        return "show_blocked";
    }
    if DRY_RUN_APP_UPDATES_RE.is_match(&cleaned) {
        return "dry_run_app_updates";
    }
    if JOB_LIST_RE.is_match(&cleaned) {
        return "job_list";
    }
    if JOB_STATUS_RE.is_match(&cleaned) {
        return "job_status";
    }
    if JOB_CANCEL_RE.is_match(&cleaned) {
        return "job_cancel";
    }
    "none"
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn validates_script_filenames() {
        assert!(validate_script_filename("Multifunction.bat"));
        assert!(validate_script_filename("WEB Blocking.ps1"));
        assert!(validate_script_filename("safe.cmd"));
        assert!(!validate_script_filename("../outside.bat"));
        assert!(!validate_script_filename(r"sub\script.bat"));
        assert!(!validate_script_filename("script.exe"));
        assert!(!validate_script_filename("CON.bat"));
        assert!(!validate_script_filename("script.bat:stream"));
    }

    #[test]
    fn validates_flags_and_params() {
        assert!(validate_script_entrypoint_arg("--igris-list-blocked"));
        assert!(validate_script_entrypoint_arg("--igris-winget-update"));
        assert!(!validate_script_entrypoint_arg("--force"));
        assert!(!validate_script_entrypoint_arg("--igris-bad;whoami"));
        assert!(validate_script_param_value("https://example.test/watch"));
        assert!(!validate_script_param_value("a & whoami"));
        assert!(!validate_script_param_value("$(calc)"));
    }

    #[test]
    fn computes_sha256_hex() {
        assert_eq!(
            sha256_bytes_hex(b"abc"),
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        );
    }

    #[test]
    fn classifies_direct_commands() {
        assert_eq!(classify_igris_command("add task Lab"), "quick_action");
        assert_eq!(classify_igris_command("start a timer for 2 minutes"), "quick_action");
        assert_ne!(classify_igris_command("do not save note Test"), "quick_action");
        assert_eq!(classify_igris_command("list my scripts"), "list_scripts");
        assert_eq!(classify_igris_command("Hey Igris, show my procedures"), "list_procedures");
        assert_eq!(classify_igris_command("show blocked websites"), "show_blocked");
        assert_eq!(classify_igris_command("which websites are blocked?"), "show_blocked");
        assert_eq!(classify_igris_command("dry run update all apps"), "dry_run_app_updates");
        assert_eq!(classify_igris_command("update all apps"), "app_updates");
        assert_eq!(
            classify_igris_command(r#"goto "C:\Users\Fixture\Documents\Attachments\Scripts\Multifunction.bat""#),
            "app_updates"
        );
        assert_eq!(classify_igris_command("list jobs"), "job_list");
        assert_eq!(classify_igris_command("job status abc12345"), "job_status");
        assert_eq!(classify_igris_command("cancel job abc12345"), "job_cancel");
        assert_eq!(
            classify_igris_command(r#"create file "C:\Temp\demo.txt" with content "hello""#),
            "file_create"
        );
        assert_eq!(
            classify_igris_command(r#"create empty file "C:\Temp\empty.txt""#),
            "file_create"
        );
        assert_eq!(
            classify_igris_command(r#"create file "C:\Temp\empty.txt""#),
            "file_create"
        );
        assert_eq!(
            classify_igris_command(r#"add line "item" to "C:\Temp\demo.txt""#),
            "file_edit"
        );
        assert_eq!(
            classify_igris_command("Don't run update all apps"),
            "blocked_or_negated"
        );
        assert_eq!(
            classify_igris_command(r#"He said "show blocked websites""#),
            "blocked_or_negated"
        );
        assert_eq!(classify_igris_command("How do scripts work?"), "blocked_or_negated");
        assert_eq!(classify_igris_command("Tell me a joke"), "none");
    }
}
