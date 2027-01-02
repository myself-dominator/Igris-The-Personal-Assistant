# Igris

Igris is a local-first personal assistant for chat, voice, notifications, and desktop automation. It pairs a native Tauri app with a local API and supports local models through Ollama and other inference engines. Optional cloud models and connected services use the accounts and settings you choose.

## Chat and voice

Igris streams supported replies, saves conversations, and can recall saved facts. It can transcribe microphone recordings, read replies aloud, and use a global voice shortcut while the desktop app is running. The chat interface can keep a request queued while a reply or task is in progress. The home screen shows active tasks, background jobs and connected source status. Voice users can adjust the command pause and local transcription model.

## Desktop tasks and reminders

Igris can manage tasks, timers, local notes, reminders and background briefings, work with permitted files, run reviewed local scripts, and carry out supported Windows desktop and browser actions. It can save a timer and a task together while a scheduled briefing runs. Actions that need permission appear in the approval queue. The Windows app can stay active in the system tray and can start its local backend when opened.

## Connected sources and notifications

Igris can index or monitor supported sources such as Gmail, Google Calendar, Google Drive, YouTube, and Telegram. It periodically checks connected Gmail, Google Calendar and Google Tasks sources. It flags stale results and saves retry deadlines across restarts. Its notification center brings together alerts, approvals, and background task results. Support and setup vary by connector and operating system.

## Architecture

The desktop combines a React interface with a Tauri shell. A FastAPI backend handles chat, connectors, speech, task routing, and local state. Rust supports selected backend and desktop operations. The [Igris Q&A](questions_and_answers.md) contains setup, troubleshooting, versioning, verification, and project history.
