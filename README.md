<img src="frontend/public/igris-mark.svg" width="72" height="72" alt="" />

# Igris

A local-first desktop assistant for Windows and Linux. Chat with a local model, get spoken reminders, track updates, and run background jobs.

[Install](#getting-started) · [Desktop packages](#what-the-desktop-installer-contains) · [Server deployment](docs/deployment/systemd.md) · [System guide](Igris.md)

## What it does

- **Local model chat and voice.** Use an Ollama model such as Qwen, keep context within a saved conversation, and save durable preferences with a request such as “Remember that I prefer short replies.”
- **Reminders and notifications.** Keep reminders, briefings, watch updates, and job results in one feed. On Windows, native notifications can open the matching update when desktop activation is registered. Automatic announcements wait for idle audio.
- **Connectors and watches.** Authorize Gmail, Google Calendar, or Google Drive. Under Data Sources, pause or resume each saved tracking target. YouTube uses public channel feeds without a YouTube API key. Telegram watches use a configured Telegram connection.
- **File and task automation.** Create or edit files in allowed locations, run reviewed Windows script options, and check background job results after closing the interface.
- **Package updates.** Ask for a WinGet check or approve an upgrade from the approval bell. On Linux, run a package preview with APT, DNF, Pacman, or Zypper. Linux upgrades require explicit opt-in and appropriate privileges.

## Getting started

| Use case | Start here |
| --- | --- |
| Windows desktop | Install a published Windows package when available. Connect it to a running Igris backend or follow the Windows setup below. |
| Linux desktop | Use a published Linux package when available, or build the native app from source. |
| Self-hosted service | Set up the backend from `Master` and run it under [systemd](docs/deployment/systemd.md). |
| Source development | Clone `Master` and use the platform instructions below. |

For setup from source, install [Git](https://git-scm.com/), [uv](https://docs.astral.sh/uv/), [Node.js](https://nodejs.org/) 22.22 or later with npm 11.19 or later (below 13), a [Rust toolchain](https://rustup.rs/), and [Ollama](https://ollama.com/). The project examples use Python 3.12.

```bash
git clone --branch Master https://github.com/myself-dominator/Igris-The-Personal-Assistant.git Igris
cd Igris
```

### Windows

From the repository root in PowerShell, build the native installer.

```powershell
uv sync --locked --python 3.12 --extra desktop --extra voice --group desktop-native
Push-Location frontend
npm ci
npm run tauri -- build
Pop-Location
```

Install the package from `frontend/src-tauri/target/release/bundle/`. Open Igris from Start. If you use the backend from this checkout, run `.\.venv\Scripts\igris.exe start` before opening Igris. The desktop app can reuse that backend. See the [Windows setup guide](deploy/windows/README.md).

### Linux

Start Ollama and run these commands from the repository checkout. The last command builds a Debian-compatible desktop package.

```bash
ollama pull qwen3.5:4b
uv sync --locked --python 3.12 --extra server --extra voice --group desktop-native
npm --prefix frontend ci
cd frontend
npm run tauri -- build --bundles deb
```

Install the built package and open Igris from your application menu. The backend can also run independently from the checkout with `uv run igris serve --host 127.0.0.1 --port 8000 --engine ollama`. On Debian or Ubuntu, `libnotify-bin` and `pulseaudio-utils` provide optional desktop banners and audio-session detection. A PipeWire desktop can use its PulseAudio-compatible server.

### What the desktop installer contains

The Windows `.exe` installer provides the desktop window and bundled interface. It can connect to a compatible Igris backend that is already running on your PC. A fresh standalone setup also needs the backend, Python dependencies, and an inference engine or configured model endpoint. The source install provides that backend and supports development. Bundled Ollama availability varies by release target, and model weights are downloaded separately. Check [GitHub Releases](https://github.com/myself-dominator/Igris-The-Personal-Assistant/releases) for verified packages.

The Desktop Build & Release workflow also provides unsigned test installers
for Windows x64 and ARM64 and for Debian-compatible Linux x64 systems. Open
the pull request's successful desktop workflow and download the appropriate
package from its **Artifacts** section. Use the test package with your existing
backend on the same machine. See the [device sync roadmap](docs/deployment/device-sync.md)
for the Android client and per-user pairing plan.

### Desktop build

Install the [Tauri prerequisites](https://v2.tauri.app/start/prerequisites/), including a recent Rust toolchain, Windows WebView2 and C++ Build Tools, or the Linux WebKitGTK, GTK, tray, and D-Bus development packages. From `frontend/`, run `npm ci` and then `npm run tauri -- build`. Linux builds can select `--bundles deb` for a Debian package. Start the local backend from the same checkout before opening the desktop app to reuse its configuration and saved data.

On Debian and Ubuntu, install `libayatana-appindicator3-dev` before building the `.deb`. Tauri uses its `pkg-config` metadata to locate the tray library during packaging.

## Run Igris 24/7

Run the backend under systemd on an always-on Linux PC or VPS. Use persistent storage and private access for the desktop app and paired companion. Windows app control and local device announcements still require that Windows session. See the [Linux deployment guide](docs/deployment/systemd.md).

## Where things live

| Folder | Start here for |
| --- | --- |
| [frontend/src/](frontend/src) | Chat, Settings, notifications, and tracking screens |
| [frontend/src-tauri/](frontend/src-tauri) | Native desktop window, tray, notifications, and installers |
| [src/igris/server/](src/igris/server) | Local API, connector endpoints, and the phone companion |
| [src/igris/tasks/](src/igris/tasks) | Reminders, watches, and reviewed background jobs |
| [src/igris/functions/](src/igris/functions) | Individually editable background actions |
| [src/igris/tools/scripts/](src/igris/tools/scripts) | PowerShell implementation of Windows desktop controls |
| [rust/crates/](rust/crates) | Rust engines, storage, and native helpers |
| [deploy/](deploy), [scripts/install/](scripts/install) | Setup and background startup |
| [tests/](tests) | Automated behavior checks |

The four-part build number shown in Settings → About and by `igris --version` is stored in [src/igris/VERSION](src/igris/VERSION).

## Current limits

- The local service needs a running computer. The desktop app stores conversation history and saved facts in the connected backend. Model context remains bounded.
- Local model speed and accuracy depend on your hardware and model. External connectors need authorization and an internet connection.
- Windows script automation, WinGet, native Windows app control, and the WhatsApp and Instagram notification bridge require Windows. The bridge also needs separate permission and setup.
- Windows controls banner visibility and placement. On Linux, the desktop notification daemon controls presentation, and background speech requires a detectable PulseAudio or PipeWire-compatible audio session. Linux banners do not currently open the matching item on click.
- Only reviewed script options can run automatically. File actions respect allowed directories, and sensitive operations can require confirmation.

See the [system guide](Igris.md) for architecture, configuration, and troubleshooting.

## Credits

Igris is maintained by **Yashvant**.

[License](LICENSE) · [Third-party notices](NOTICE)
