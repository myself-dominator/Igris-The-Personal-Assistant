# Igris

Igris is a local-first personal assistant for Windows and Linux. It combines chat, voice, reminders, and practical automation in one interface. Run a local model with Ollama and connect only the services you want Igris to use.

## What it does

- **Local model chat and voice.** Use an Ollama model such as Qwen, keep context within a saved conversation, and save durable preferences with “Remember that …”.
- **Reminders and notifications.** Keep reminders, briefings, watch updates, and job results in one feed. On Windows, native notifications open the matching update. Automatic announcements wait for idle audio.
- **Connectors and watches.** Authorize Gmail, Google Calendar, or Google Drive. Under Data Sources, pause or resume each saved tracking target. YouTube uses public channel feeds without a YouTube API key. Telegram watches use a configured Telegram connection.
- **File and task automation.** Create or edit files in allowed locations, run reviewed Windows script options, and check background job results after closing the interface.

## Getting started

Install [Git](https://git-scm.com/), [uv](https://docs.astral.sh/uv/), [Node.js](https://nodejs.org/) with npm, and [Ollama](https://ollama.com/). The project examples use Python 3.12.

```bash
git clone --branch Test https://github.com/myself-dominator/Igris-The-Personal-Assistant.git Igris
cd Igris
```

### Windows

See the [Windows setup guide](deploy/windows/README.md) for the local web app and background startup. The Tauri desktop window can connect to the same local backend.

### Linux

From the repository checkout:

```bash
uv sync --locked --python 3.12 --extra voice --group desktop-native
npm --prefix frontend ci
cd frontend
npm run build -- --outDir ../src/igris/server/static
cd ..
uv run igris serve --host 127.0.0.1 --port 8000 --engine ollama
```

Start Ollama and pull a model that fits your machine. Open [the local web app](http://127.0.0.1:8000/). On Debian or Ubuntu, install `libnotify-bin` for desktop banners and `pulseaudio-utils` for background announcements.

### Desktop build

Install the [Tauri prerequisites](https://v2.tauri.app/start/prerequisites/), including a recent Rust toolchain, Windows WebView2 and C++ Build Tools, or the Linux WebKitGTK, GTK, tray, and D-Bus development packages. From `frontend/`, run `npm ci` and then `npm run tauri -- build`. Linux builds can select `--bundles deb` for a Debian package. Start the local backend from the same checkout before opening the desktop app to reuse its configuration and saved data.

## Current limits

- The local service needs a running computer. Chat transcripts are stored in the browser or desktop profile that created them, and the model receives a bounded history. Saved facts live in the local backend and can be shared by clients using it.
- Local model speed and accuracy depend on your hardware and model. External connectors need authorization and an internet connection.
- Windows-specific script automation, WinGet, desktop control, and the WhatsApp and Instagram notification bridge require Windows. The bridge also needs separate permission and setup.
- Windows controls banner visibility and placement. On Linux, the desktop notification daemon controls presentation, and background speech requires a detectable PulseAudio or PipeWire-compatible audio session. Linux banners do not currently open the matching item on click.
- Only reviewed script options can run automatically. File actions respect allowed directories, and sensitive operations can require confirmation.

See the [system guide](Igris.md) for architecture, configuration, and troubleshooting.

## Credits

Igris is maintained by **Yashvant**.

[Third-party notices](NOTICE)
