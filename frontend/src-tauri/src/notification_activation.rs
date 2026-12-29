pub fn target(args: impl IntoIterator<Item = impl AsRef<str>>) -> Option<String> {
    args.into_iter().find_map(|arg| {
        let id = arg.as_ref().strip_prefix("igris-notification://open/")?;
        (matches!(id.len(), 12 | 32)
            && id.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b)))
        .then(|| id.to_owned())
    })
}

#[cfg(target_os = "windows")]
pub fn register() -> std::io::Result<()> {
    use std::os::windows::process::CommandExt;
    use std::process::{Command, Stdio};

    let root = r"HKCU\Software\Classes\igris-notification";
    let executable = std::env::current_exe()?;
    let command_line = format!("\"{}\" \"%1\"", executable.display());
    let reg = std::path::PathBuf::from(std::env::var_os("SystemRoot").unwrap_or_else(|| r"C:\Windows".into()))
        .join("System32")
        .join("reg.exe");
    let command_key = format!(r"{root}\shell\open\command");
    for (key, value, data) in [
        (command_key.as_str(), None, command_line.as_str()),
        (root, Some("URL Protocol"), ""),
    ] {
        let mut cmd = Command::new(&reg);
        cmd.args(["add", key]);
        if let Some(name) = value {
            cmd.args(["/v", name]);
        } else {
            cmd.arg("/ve");
        }
        let status = cmd.args(["/d", data, "/f"])
            .creation_flags(0x08000000) // CREATE_NO_WINDOW
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status()?;
        if !status.success() {
            return Err(std::io::Error::other("Could not register the Igris notification URL handler"));
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::target;

    #[test]
    fn opens_only_exact_notification_uris() {
        assert_eq!(target(["Igris.exe", "igris-notification://open/0123456789ab"]).as_deref(), Some("0123456789ab"));
        assert!(target(["igris-notification://open/0123456789ab?other"]).is_none());
        assert!(target(["https://127.0.0.1/?notification=0123456789ab"]).is_none());
    }
}
