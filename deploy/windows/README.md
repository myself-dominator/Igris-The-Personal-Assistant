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
7. Leaves the backend to the desktop app by default. Use `-Service` for a
   separate backend-only sign-in task.

Flags (when invoked directly rather than via `irm | iex`):

| Flag | Effect |
|------|--------|
| `-Service` | Register the backend-only scheduled task |
| `-SkipService` | Keep app-managed launch (the default) even if service install is set in the environment |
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

1. Install Igris and prepare the updated backend checkout. Run the new `igris --help` before changing the existing startup configuration.
2. Export the existing Windows sign-in task. Stop it, the launcher monitor, the local API, and the frontend before copying state. Keep any custom ports offline as well.
3. Run the data migration with Python 3.12. Use `--source` and `--destination` if you use custom state paths.

   ```powershell
   py -3.12 .\deploy\windows\migrate-igris-state.py --apply
   ```

   The script copies and verifies the backend state without overwriting an existing destination. It keeps the source for rollback. Set `IGRIS_HOME` to the new path if it is customized, and update any separately configured absolute paths.
4. From the checkout, run `.\deploy\windows\igris-startup.ps1 desktop` to disable the `Igris`, `Igris API`, and `Igris-OpenJarvis` sign-in tasks if present and back up their Startup shortcuts. The command leaves any current work running. At the next sign-in, the backend starts when you open Igris.
5. Open Igris. Check the API, connected sources, reminders, and voice. Igris stays active in the tray after you close the window. Use **Quit Igris** from the tray to exit the app. To restore independent sign-in startup later, re-enable the task you previously used or restore its shortcut from `%LOCALAPPDATA%\Igris\startup-backup`.

When preparing the new environment, include `--extra browser` alongside your existing extras if you use Playwright browser automation. Use an npm version supported by `frontend/package.json`. npm 11.19.0 was verified for the Windows source build.

## Manual scheduled-task setup

For a separate backend-only sign-in service, register, inspect or remove the
task with `igris-service.ps1`:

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
window open. The launcher checks Ollama and the API every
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
