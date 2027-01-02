# Igris

**Build 1.27.33.14** · Maintained by Yashvant

Igris is a personal assistant that runs on your computer. You can type or speak, manage your day, read alerts and ask Igris to do work in the background. The desktop app uses a dark theme. It has a local service, called the backend, that stores your work and runs commands.

## What you see when you open Igris

- **Chat** shows your conversations on the left. Start a new chat, search old chats or reopen one. The middle of the screen has the message box and shortcuts for a task, timer or note.
- **Tasks** shows unfinished work. You can mark an item complete. **Background** shows recent jobs. You can request a briefing or ask Igris to cancel a running job. **Sources** shows accounts that need attention and when they last updated.
- **Open sessions** is the screen and phone icon at the top. Its number tells you how many windows and companions recently contacted this backend. Open it to see the type of app, operating system, start time and recent activity. The label **This window** marks your session.
- **Refresh view** checks for changes and keeps the chat box open. The smaller refresh button updates the selected activity list. Both turn when you press them. They move less when your system asks for reduced motion.
- **Notifications and approvals** is the bell. It brings together alerts, reminders, job results and actions that need your decision.
- **System** is the panel on the right. It shows voice status, time in this window, token use and available power readings. The clock switches from analog to digital while an agent runs. Select the numbered arrow to see another worker. The panel stays in place without scrolling. Short windows show fewer readings. On narrow screens the panel opens below chat.

## Chat, memory and voice

Igris can use a local model through Ollama or another supported engine. A model is the part that writes answers. Some short commands, such as adding a task, work without one. You can also choose a cloud provider. A cloud request sends the information needed for the answer to that service.

Igris saves chat history and can remember facts you ask it to keep. A saved conversation and a saved memory are separate. Long chats use a selected part of the history for each reply. You can queue a message while Igris is busy.

When the model supports it, words appear while the answer is being written. Voice can start reading the available text while Igris prepares more audio. You can stop speech and use the playback controls. Settings lets you choose the recording shortcut, how long Igris waits after you stop speaking and which local speech model to use.

## Everyday work

| Try this | What Igris does |
| --- | --- |
| Add task Finish lab report | Saves an open task on this computer. |
| Set a timer for 10 minutes | Saves a timer and checks when it is due. |
| Set a ten-minute timer and add lab report to my tasks | Saves this supported pair together. Other combinations may need separate commands. |
| Save note Lab: bring the multimeter | Saves a local text note. Use “Open note Lab” to read it. |
| Show my tasks | Lists your open tasks. |
| Choose Background and then Prepare briefing | Prepares a summary using available inbox, calendar and task data. The result appears under the bell. This button does not send email. |

Igris can also work with permitted files, run reviewed scripts and use supported Windows and browser controls. Check the target and action before approving a request. Some actions need a working app, provider account or operating system permission. A job can finish while the window is hidden if the backend stays awake. Sleep or a full exit can delay reminders.

## What stays in sync

Windows using the same local Igris backend can see saved chat changes, the assistant name, task changes, background jobs, notifications and approvals. Agent and source views also check for updates. Each window can keep its own chat open and keep its own unsent text. A reply in progress is saved for other windows when it finishes. Browser tabs in the same profile and at the same address also pick up saved settings changes.

A paired phone uses the read-only companion. It can see open sessions, recent tasks, jobs and notification titles. It cannot open private chat history or approve commands. Separate computers with their own backends do not share a cloud account. An open session is a recent connection, not proof of who is using a device.

## Connected accounts and privacy

Gmail, Google Calendar, Google Tasks, Drive, YouTube and Telegram have different setup steps and permissions. For example, you can search a connected second Gmail inbox, while moving mail to Trash requires a supported Gmail account and approval. Telegram inbox tracking and the private Telegram bot are separate features. Windows alerts from other apps depend on the notification listener and permissions.

Igris checks scheduled sources, shows the last successful check and waits before retrying a failed connection. It may ask you to reconnect. Alerts can be delayed by the provider or by the computer being offline. Voice announcements depend on your settings and whether audio is already in use.

Igris normally keeps its local data in `~/.igris`. Chat, notes, credentials and account data can be private. Keep this folder out of Git. The session list does not contain passwords, chat text, access tokens or network addresses.

## How the app fits together

React draws the screens. Tauri runs them in a desktop window. FastAPI serves the local features. SQLite stores chat history, tasks and other records in separate files. Rust handles desktop functions and selected checks. Support varies between Windows and Linux.

See [Questions and answers](questions_and_answers.md) for setup, checks, troubleshooting, known limits and earlier builds.
