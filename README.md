# Igris

Igris is a local-first personal assistant for Windows and Linux. It combines chat, voice, reminders, and practical automation in one interface. Run a local model with Ollama and connect only the services you want Igris to use.

## What it does

- **Local model chat and voice.** Use an Ollama model such as Qwen, keep context within a saved conversation, and save durable preferences with a request such as “Remember that I prefer short replies.”
- **Reminders and notifications.** Keep reminders, briefings, watch updates, and job results in one feed. On Windows, native notifications can open the matching update when desktop activation is registered. Automatic announcements wait for idle audio.
- **Connectors and watches.** Authorize Gmail, Google Calendar, or Google Drive. Under Data Sources, pause or resume each saved tracking target. YouTube uses public channel feeds without a YouTube API key. Telegram watches use a configured Telegram connection.
- **File and task automation.** Create or edit files in allowed locations, run reviewed Windows script options, and check background job results after closing the interface.
- **Package updates.** Ask for a WinGet check or approve an upgrade from the approval bell. On Linux, run a package preview with APT, DNF, Pacman, or Zypper. Linux upgrades require explicit opt-in and appropriate privileges.

## Getting started

Install [Git](https://git-scm.com/), [uv](https://docs.astral.sh/uv/), [Node.js](https://nodejs.org/) with npm, and [Ollama](https://ollama.com/). The project examples use Python 3.12.

```bash
git clone --branch Master https://github.com/myself-dominator/Igris-The-Personal-Assistant.git Igris
cd Igris
```

### Windows

See the [Windows setup guide](deploy/windows/README.md) for the local web app and background startup. The Tauri desktop window can connect to the same local backend.

### Linux

For the browser app, start Ollama and run these commands from the repository checkout.

```bash
ollama pull qwen3.5:4b
uv sync --locked --python 3.12 --extra voice --group desktop-native
npm --prefix frontend ci
cd frontend
npm run build -- --outDir ../src/igris/server/static
cd ..
uv run igris serve --host 127.0.0.1 --port 8000 --engine ollama
```

Open [the local web app](http://127.0.0.1:8000/). On Debian or Ubuntu, install the optional desktop helpers with `sudo apt install libnotify-bin pulseaudio-utils` from your local terminal. They provide desktop banners and audio-session detection. A PipeWire desktop can use the PulseAudio-compatible server.

### Desktop build

Install the [Tauri prerequisites](https://v2.tauri.app/start/prerequisites/), including a recent Rust toolchain, Windows WebView2 and C++ Build Tools, or the Linux WebKitGTK, GTK, tray, and D-Bus development packages. From `frontend/`, run `npm ci` and then `npm run tauri -- build`. Linux builds can select `--bundles deb` for a Debian package. Start the local backend from the same checkout before opening the desktop app to reuse its configuration and saved data.

## Where things live

| Folder | Start here for |
| --- | --- |
| [frontend/src/](frontend/src) | Chat, Settings, notifications, and tracking screens |
| [frontend/src-tauri/](frontend/src-tauri) | Native desktop window, tray, notifications, and installers |
| [src/igris/server/](src/igris/server) | Local API, connector endpoints, and the phone companion |
| [src/igris/tasks/](src/igris/tasks) | Reminders, watches, and reviewed background jobs |
| [src/igris/functions/](src/igris/functions) | Individually editable background actions |
| [rust/crates/](rust/crates) | Rust engines, storage, and native helpers |
| [deploy/](deploy), [scripts/install/](scripts/install) | Setup and background startup |
| [tests/](tests) | Automated behavior checks |

The four-part build number shown in Settings → About and by `igris --version` is stored in [src/igris/VERSION](src/igris/VERSION).

## Current limits

- The local service needs a running computer. Chat transcripts are stored in the browser or desktop profile that created them, and the model receives a bounded history. Saved facts live in the local backend and can be shared by clients using it.
- Local model speed and accuracy depend on your hardware and model. External connectors need authorization and an internet connection.
- Windows script automation, WinGet, native Windows app control, and the WhatsApp and Instagram notification bridge require Windows. The bridge also needs separate permission and setup.
- Windows controls banner visibility and placement. On Linux, the desktop notification daemon controls presentation, and background speech requires a detectable PulseAudio or PipeWire-compatible audio session. Linux banners do not currently open the matching item on click.
- Only reviewed script options can run automatically. File actions respect allowed directories, and sensitive operations can require confirmation.

See the [system guide](Igris.md) for architecture, configuration, and troubleshooting.

## Credits

Igris is maintained by **Yashvant**.

[Third-party notices](NOTICE)
