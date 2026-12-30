# Igris on native Windows

Phase-1 of the native-Windows-support RFC (#298). Mirrors the Linux
(`deploy/systemd/`) and macOS (`deploy/launchd/`) deployments — but for
PowerShell, without WSL2 or Docker.

## One-liner install

In an elevated-or-regular PowerShell:

```powershell
irm https://raw.githubusercontent.com/myself-dominator/Igris-The-Personal-Assistant/Master/deploy/windows/install.ps1 | iex
```

What it does:

1. Refuses non-Windows hosts and Windows < 10 1809.
2. Checks Python 3.11 – 3.13 (3.14 has no numpy wheels yet — see #432).
3. Checks `git` on PATH.
4. Installs `uv` (https://astral.sh/uv) if absent.
5. Clones the Igris repository to `%LOCALAPPDATA%\Igris`
   (override with `$env:IGRIS_INSTALL_ROOT`).
6. Runs `uv sync --extra desktop --group desktop-native` so the FastAPI server,
   speech backend, and native extension are importable.
7. Optionally prompts to register a scheduled task that auto-starts the
   server at logon.

Flags (when invoked directly rather than via `irm | iex`):

| Flag | Effect |
|------|--------|
| `-Service` | Register the scheduled task without prompting |
| `-SkipService` | Don't prompt; don't register |
| `-Force` | Re-run all steps even if already done |

`irm | iex` can't pass `param()` args into a piped script string, so
the same knobs are honored via env vars when the corresponding flag is
absent:

```powershell
$env:IGRIS_SKIP_SERVICE = '1'
irm https://raw.githubusercontent.com/myself-dominator/Igris-The-Personal-Assistant/Master/deploy/windows/install.ps1 | iex
```

The available env vars: `IGRIS_SKIP_SERVICE`, `IGRIS_SERVICE`,
`IGRIS_FORCE`. If you need richer control, save the script first
(`irm ... -OutFile install.ps1; .\install.ps1 -Force`).

## Upgrade an existing installation

1. Prepare the renamed Igris checkout and build both web bundles. Run the new `igris --help` before changing the existing startup configuration.
2. Export the existing Windows sign-in task. Stop it, the launcher monitor, the local API, and the frontend before copying state. Keep any custom ports offline as well.
3. Run the data migration with Python 3.12. Use `--source` and `--destination` if you use custom state paths.

   ```powershell
   py -3.12 .\deploy\windows\migrate-igris-state.py --apply
   ```

   The script copies and verifies the state without overwriting an existing destination. It keeps the source for rollback. Set `IGRIS_HOME` to the new path if it is customized, and update any separately configured absolute paths. Use the same browser origin to migrate local preferences and chat history.
4. Register startup from the new checkout with `.\deploy\windows\igris-startup.ps1 install -RegisterOnly`. Add `-OpenBrowser` if the previous registration opened the web app at sign-in or you want that behavior. A successful registration disables the previous full-stack task. Use the full-stack task or the backend-only service for port 8000.
5. Start Igris. Check the API, web app, connected sources, reminders, and voice. Verify sign-in and both scheduled briefing slots before retiring the old task, folders, and rollback copy.

When preparing the new environment, include `--extra browser` alongside your existing extras if you use Playwright browser automation. Use an npm version supported by `frontend/package.json`. npm 11.19.0 was verified for the Windows source build.

## Manual scheduled-task setup

If you skipped the prompt during install, you can register / inspect /
remove the task with `igris-service.ps1`:

```powershell
$srv = "$env:LOCALAPPDATA\Igris\src\deploy\windows\igris-service.ps1"

# install (idempotent — replaces existing)
powershell -ExecutionPolicy Bypass -File $srv install

# status
powershell -ExecutionPolicy Bypass -File $srv status

# remove
powershell -ExecutionPolicy Bypass -File $srv uninstall
```

The task runs as the current user with `LogonType=Interactive` and
`RunLevel=Limited`. It restarts up to 3 times on failure (1-minute
gap), has no execution-time limit, and starts when available (catches
up if missed).

## Loopback vs LAN-exposed

By default the scheduled task binds `127.0.0.1` — reachable only from
this machine, no API key required. This matches launchd parity (see
`deploy/launchd/com.igris.plist`).

To expose on your LAN:

```powershell
# 1. Generate an API key. The server REFUSES to bind 0.0.0.0 without one.
$env:IGRIS_API_KEY = (uv run igris auth generate-key)

# 2. Re-register the task with -ListenHost 0.0.0.0.
powershell -ExecutionPolicy Bypass -File $srv install -ListenHost 0.0.0.0
```

`igris-service.ps1 install` refuses `-ListenHost 0.0.0.0` if
`$env:IGRIS_API_KEY` is unset — same guard as the systemd unit's
`EnvironmentFile=/etc/igris/env`.

## Parity table

| Concern | systemd | launchd | Windows |
|---------|---------|---------|---------|
| Service definition | `deploy/systemd/igris.service` | `deploy/launchd/com.igris.plist` | `deploy/windows/igris-service.ps1` (cmdlet-driven) |
| Default bind | `0.0.0.0` (with API key) | `127.0.0.1` (no API key) | `127.0.0.1` (no API key) |
| Restart on failure | `Restart=on-failure RestartSec=5` | `KeepAlive=true` | `RestartCount=3 RestartInterval=PT1M` |
| Auto-start | `multi-user.target` | `RunAtLoad=true` | `AtLogOn` trigger |

## Igris recovery monitor

From the repository root, run `.\deploy\windows\igris-startup.ps1 run` and leave the
window open. The launcher checks Ollama, the API, and the browser frontend every
30 seconds. After two failed checks it attempts recovery if the service port
is free. Recovery attempts are spaced at least two minutes apart per service.
An occupied port is logged without stopping the process that owns it.

Use `.\deploy\windows\igris-startup.ps1 install` to run the monitor automatically
at sign-in. Use `run -Once` for a one-time start without monitoring. Press Ctrl+C
to stop a foreground monitor before intentionally shutting down services.

## Updating

To pull the latest:

```powershell
cd "$env:LOCALAPPDATA\Igris\src"
git pull --ff-only
uv sync --extra desktop --group desktop-native
```

Or re-run the installer with `-Force`:

```powershell
irm https://raw.githubusercontent.com/myself-dominator/Igris-The-Personal-Assistant/Master/deploy/windows/install.ps1 | iex
# (then re-run with the file directly, passing -Force)
```

## Uninstall

```powershell
powershell -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\Igris\src\deploy\windows\igris-service.ps1" uninstall
Remove-Item -Recurse -Force "$env:LOCALAPPDATA\Igris"
```

Uninstalling does NOT remove `uv` (it's a separate tool — you may have
other Python projects using it).
