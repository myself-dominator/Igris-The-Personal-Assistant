# Igris

Igris is a Windows-first personal assistant with local model chat, voice commands, reminders, scheduled briefings, and optional connectors.

## Start on Windows

Run these commands from the directory where you want to create the `Igris` checkout. The project uses Python, uv, Node.js, npm, and Ollama.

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

Open [Igris in your browser](http://127.0.0.1:5173/). For start-up, troubleshooting, and configuration details, see the [Windows setup notes](deploy/windows/README.md) and [Igris system guide](Jarvis.md).

Keep the launcher window open to monitor and recover local services. Use `run -Once` for a one-time launch or `install` to register monitoring at Windows sign-in.

## What it does

- Runs chat with a local Ollama model and supports voice input and output.
- Delivers reminders and daily briefings at 1 PM and 9 PM IST.
- Uses connected Gmail and Calendar accounts when authorized.
- Performs supported Windows desktop tasks with approval for sensitive actions.

## Credits

Igris is maintained by the Igris contributors.

### Upstream source and license

Igris includes code from the [OpenJarvis project](https://github.com/open-jarvis/OpenJarvis) by its upstream contributors. The [Apache 2.0 license and original copyright notice](LICENSE) accompany that code.
