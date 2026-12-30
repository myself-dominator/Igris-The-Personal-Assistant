# Igris

Igris is a local-first personal assistant for Windows and Linux. It combines chat, voice, reminders, and practical automation in one interface. Run a local model with Ollama and connect only the services you want Igris to use.

## What it does

- **Local model chat and voice.** Use an Ollama model such as Qwen, keep context within a saved conversation, and save durable preferences with a request such as “Remember that I prefer short replies.”
- **Reminders and notifications.** Keep reminders, daily briefings, watch updates, and job results in the assistant. Desktop notification support depends on the platform and build.
- **Connectors and watches.** Authorize supported services such as Gmail or Google Calendar. The development branch adds individually configurable tracking targets, including public YouTube channel feeds and configured Telegram sources.
- **File and task automation.** Run supported actions with approval controls. Package-update workflows for Windows and Linux are under verification on `Test`.

## Getting started

Install [Git](https://git-scm.com/), [uv](https://docs.astral.sh/uv/), [Node.js](https://nodejs.org/) with npm, and [Ollama](https://ollama.com/). The project examples use Python 3.12.

```bash
git clone --branch Master https://github.com/myself-dominator/Igris-The-Personal-Assistant.git Igris
cd Igris
```

### Windows

From the repository root in PowerShell, build and start the local web app.

```powershell
git clone --branch Test --origin igris https://github.com/myself-dominator/Igris-as-Jarvis.git Igris
Set-Location Igris
uv sync --locked --python 3.12 --extra desktop --extra voice --group desktop-native
Push-Location frontend
npm ci
node node_modules/vite/bin/vite.js build --outDir .igris-web
Pop-Location
.\.venv\Scripts\igris.exe start
.\deploy\windows\igris-startup.ps1 run
```

Open [Igris](http://127.0.0.1:5173/). The [Windows setup guide](deploy/windows/README.md) covers startup and troubleshooting. Follow the branch and repository shown above for a fresh checkout.

### Linux

For the browser app, start Ollama and run these commands from the repository checkout.

```bash
ollama pull qwen3.5:4b
uv sync --locked --python 3.12 --extra server --extra voice --group desktop-native
npm --prefix frontend ci
cd frontend
npm run build -- --outDir ../src/igris/server/static
cd ..
uv run igris serve --host 127.0.0.1 --port 8000 --engine ollama
```

Open [the local web app](http://127.0.0.1:8000/).

### Desktop installer and source build

The Windows installer supplies the native window. It can reuse an existing Igris backend. A new installation also needs a backend and a configured inference engine. Check [GitHub Releases](https://github.com/myself-dominator/Igris-The-Personal-Assistant/releases) for verified installer assets.

Install the [Tauri prerequisites](https://v2.tauri.app/start/prerequisites/), including a recent Rust toolchain, Windows WebView2 and C++ Build Tools, or the Linux WebKitGTK, GTK, tray, and D-Bus development packages. From `frontend/`, run `npm ci` and then `npm run tauri -- build`. Linux builds can select `--bundles deb` for a Debian package. Start the local backend from the same checkout before opening the desktop app to reuse its configuration and saved data.

## Run Igris 24/7

Run the backend on an always-on Linux computer or a VPS. Use `systemd` to start it at boot and restart it on failure. Store the Igris data directory on persistent storage, back it up, and configure inference on the host or through a supported remote model endpoint.

Keep the backend bound to `127.0.0.1` and use an SSH tunnel or a private HTTPS connection protected by a VPN. Keep connector credentials on the host. The server can continue its scheduled jobs while the Windows PC is off. WinGet, Windows app control, and Windows desktop announcements still require the Windows session.

## Where things live

| Folder | Start here for |
| --- | --- |
| [frontend/src/](frontend/src) | Chat, Settings, notifications, and tracking screens |
| [frontend/src-tauri/](frontend/src-tauri) | Native desktop window, tray, notifications, and installers |
| [src/igris/server/](src/igris/server) | Local API and connector endpoints |
| [src/igris/tasks/](src/igris/tasks) | Reminders, watches, and reviewed background jobs |
| [src/igris/functions/](src/igris/functions) | Individually editable background actions |
| [rust/crates/](rust/crates) | Rust engines, storage, and native helpers |
| [deploy/](deploy), [scripts/install/](scripts/install) | Setup and background startup |
| [tests/](tests) | Automated behavior checks |

`Master` is the default branch. `Test` carries newer changes under verification.

## Current limits

- The local service needs a running computer. Chat transcripts are stored in the browser or desktop profile that created them, and the model receives a bounded history. Saved facts live in the local backend and can be shared by clients using it.
- Local model speed and accuracy depend on your hardware and model. External connectors need authorization and an internet connection.
- Operating-system automation and desktop notifications require a compatible device and any applicable permissions.
- Only reviewed script options can run automatically. File actions respect allowed directories, and sensitive operations can require confirmation.

See the [system guide](Igris.md) for architecture, configuration, and troubleshooting.

## Credits

Igris is maintained by **Yashvant**.

Igris includes code from [OpenJarvis](https://github.com/open-jarvis/OpenJarvis). See [LICENSE](LICENSE) for the Apache 2.0 license and upstream copyright notice.
