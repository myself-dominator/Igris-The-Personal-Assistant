# Igris System Guide

Comprehensive reference for the local Igris installation covering backend configuration, task routing, managed agents, desktop/file/email tools, security & approvals, speech/TTS, frontend UI, and CLI operations.

---

## Rename and migration

Igris uses `igris` for the Python package and CLI, `igris_rust` for the native extension, and `com.igris.desktop` for Windows desktop packaging. New source checkouts can use an `Igris` directory. The Windows full-stack startup task is `Igris` and the optional backend-only installer task is `Igris API`. Use one startup method for a given port.

For existing data, stop the launcher and local services before running the [Windows migration](deploy/windows/README.md#upgrade-an-existing-installation). The script checks the copy and SQLite databases before putting the data in the new directory. Keep the original private data as a rollback copy until you verify the new installation. Browser settings migrate at the same origin. The desktop copies each previous key into the Igris credential store when the key is first used. Older deep links and timezone headers can still be read.

Verification covered 212 frontend tests, 67 focused Python tests, the Igris CLI help and version entry points, both web bundles, PowerShell parsing, lockfile metadata, and a migration with synthetic SQLite and connector files. Antigravity installed the locked desktop and voice Python dependencies and received HTTP 200 for the API and proxied web smoke tests against synthetic state. After installing Visual Studio Build Tools and the Windows SDK, Antigravity built and imported the native extension and repeated the synthetic API and web checks successfully.

On 2026-12-28 IST, the source installation moved to an Igris-named checkout at revision `ec85b885`. The migration verified 38 files, and the running API uses `~/.igris`. The `Igris` scheduled task launches the API, web app, voice hotkey helper, and sign-in briefing player. The former task is disabled, with its export and the earlier checkout and data available for rollback. The new task starts in the background. To restore opening the browser at sign-in, add `-OpenBrowser` when registering it.

The live checks confirmed app load, migrated task and memory state, connected-source status, speech endpoint health, hotkey registration, and briefing configuration at 1 PM and 9 PM IST. Re-registration restored `-OpenBrowser` on the `Igris` task while keeping `Igris-OpenJarvis` disabled, and `--extra browser` (`playwright==1.65.1`, Chromium `1254`) passed a read-only `_BrowserSession` check against `http://127.0.0.1:5173/`. The IMAP API/UI difference is expected: `/v1/connectors` reports both `gmail` and `gmail_imap` connected (`sync_state.db` has 8 and 12 synced items), `DataSourcesPage.tsx` merges them into one Gmail card via `preferredGmailConnector()`, and the disconnected `Email (IMAP)` card is the separate generic `imap` connector. The legacy `OpenJarvis:` briefing email filter regex, `igris-startup.ps1` title regex, `mkdocs.yml` author attribution, and misleading `Igris` download/install links pointing at upstream OpenJarvis releases were repaired (verified with 19 passing briefing tests, clean PowerShell parsing, and zero misleading doc links; the running API loads the updated filter regex on next restart). Browser history in the regular profile, actual mic capture and audible speech, the hotkey trigger, toast and email delivery, real sign-in, and both scheduled runs still need observation. The independent Tauri Windows installer attempt was blocked by the shell's connection to the Cargo registry. The published source revision has no release tag on the fork, so a fresh environment can display a development version that includes its commit ID.

The installation guides use the Igris fork's `Test` branch. If an Igris package is unavailable, build from that source. The optional GitHub issue-reporting recipe targets the Igris repository. Seventy-seven focused briefing and Twitter bot tests passed with synthetic inputs.

The public SDK uses `Igris`, `IgrisSystem`, and `IgrisConfig` as its primary Python names. Existing SDK imports and the older model-picker environment variable remain compatible. Package metadata, the documentation site, and the app's About page identify the Igris contributors. The original upstream copyright and license remain in the repository. The Igris credits were verified in a production web build. All 212 frontend tests and 105 focused Python tests passed. Three SDK streaming tests did not complete in the restricted test session and were excluded from the focused result.

Repository documentation now uses `Igris.md` for setup and troubleshooting. Public contribution forms, their instructions, and the issue self-assignment workflow were retired. The Apache 2.0 license, upstream attribution, development instructions, and build and test workflows remain available.

## 1. System Architecture

Igris runs as a local FastAPI backend paired with a React + Vite frontend (served from `src/igris/server/static` in production or `frontend/` in dev mode via `igris gui`) and an Automation Workbench feed.

| Layer | Location | Purpose |
|---|---|---|
| FastAPI App & Middleware | [app.py](src/igris/server/app.py), [middleware.py](src/igris/server/middleware.py) | HTTP server startup, CORS, auth, CSP, agent runtime state |
| Chat & OpenAI-Compat Routes | [routes.py](src/igris/server/routes.py) | `/v1/chat/completions`, `/v1/models`, `/v1/tools`, telemetry & memory injection |
| Managed Agents & SSE Loop | [agent_manager_routes.py](src/igris/server/agent_manager_routes.py) | Streaming tool-call orchestration, desktop & file agents, trace logging |
| Approval Queue Routes | [approval_routes.py](src/igris/server/approval_routes.py) | `/v1/approvals/pending`, `/approve`, `/deny` |
| Speech & API Routes | [api_routes.py](src/igris/server/api_routes.py) | `/v1/speech/synthesize`, `/v1/speech/tts/health`, connectors, research |
| Ollama Engine Adapter | [ollama.py](src/igris/engine/ollama.py) | `/api/chat` client, streaming tool-call parsing, malformed tool arg sanitization |
| Frontend Web App | [frontend/src](frontend/src) | React UI, task router, queued input, early-start TTS, system panel, approvals |
| Automation Workbench Sync | [sync_workbench.py](scripts/sync_workbench.py), [workbench_sync.py](src/igris/server/workbench_sync.py) | Exports live state to `%USERPROFILE%\Documents\automation-workbench-feed.js` |

---

## 2. Backend Configuration & Runtime State (`~/.igris`)

### Main Config (`~/.igris/config.toml` & [config.py](src/igris/core/config.py))
- **`[engine]`**: `default = "ollama"`, `[engine.ollama] host = "http://localhost:11434"`. Supports Ollama (`qwen3.5:4b`, `hermes3:8b`, etc.), vLLM, SGLang, MLX, and cloud providers.
- **`[intelligence]`**: `default_model = "qwen3.5:4b"`, `temperature = 0.7`, `max_tokens = 1024`.
- **`[agent]`**: `default_agent = "simple"`, `max_turns = 10`, `context_from_memory = true`.
- **`[server]`**: `host = "127.0.0.1"`, `port = 8000`, `agent = "orchestrator"`.
- **`[memory]`**: `enabled = true`, `backend = "local"`, `max_facts = 1000` (auto-extracts user facts into `memory_facts.jsonl`).
- **`[tools.mcp]`**: `enabled = true`; **`[tools.storage]`**: `default_backend = "sqlite"`.
- **`[security]`**: `enabled = true`, `mode = "warn"`, `scan_input = true`, `scan_output = true`, `secret_scanner = true`, `pii_scanner = true`, `enforce_tool_confirmation = true`, `ssrf_protection = true`, `allowed_dirs = []`.
- **`[speech]`**: STT `faster-whisper` (`base`, `float16`), TTS `kokoro` (`voice_id = "bm_george"`).

### Persistent Databases & Files (`~/.igris/`)
- `agents.db` — Managed agents, message history, checkpoints, and `agent_learning_log` (`AgentManager` in [manager.py](src/igris/agents/manager.py)).
- `approvals.db` — Pending/approved/denied command confirmations (`ApprovalStore` in [approval_store.py](src/igris/tools/approval_store.py)).
- `memory_facts.jsonl` & `memory.db` — Persistent user facts and memory storage.
- `knowledge.db` & `sync_state.db` — Hybrid search corpus & synced connector status (`gmail_imap`, `gcalendar`, `gdrive`, `hackernews`).
- `telemetry.db`, `traces.db`, `audit.db`, `digest.db` — Inference telemetry, agent traces, security/tool execution audit log, and digests.
- `connectors/` — Saved OAuth tokens (`gmail.json`, `gdrive.json`, `gcalendar.json`) and Gmail App Password config (`gmail_imap.json`).

---

## 3. Task Handling & Routing

### Desktop launch and action verification

- The desktop operator looks up installed apps from the goal, waits for a matching window in its bounded native launch check, and reports ambiguous matches separately from missing apps. An unavailable Windows app catalog produces a lookup failure and prevents automatic web fallback. Ordinary browser windows with browser-branded titles do not count as installed app windows.
- Follow-up UI work uses the verified window. An unverified action requires a later observation in its own window even if other windows have been checked. Title-only window listings cannot upgrade an unverified app launch. Delete shortcuts and common submit shortcuts in messaging windows use the existing approval queue.
- In the Codex Windows session, the app catalog returned zero entries and Calculator returned only a launch request. Live ChatGPT cold launch and multi-step desktop execution through the updated running service remain unverified. The project virtual environment could not start from this session.

### Frontend Smart Routing ([chat-actions.ts](frontend/src/lib/chat-actions.ts) & [InputArea.tsx](frontend/src/components/Chat/InputArea.tsx))
When **Auto Switch** is enabled (and Action Target is set to `Auto`), `planChatTask()` classifies every prompt before dispatch:

| Task Type | Trigger Examples | Routed Target | Model Selection |
|---|---|---|---|
| Data Sources Status | `"Which connectors are attached?"` | Instant connector summary (`describeConnectedSources`) | N/A |
| Laptop Files & Share | `"See files on Desktop"`, `"how many folders in C:\..."`, `"Send report.pdf to reader@example.com"` | **Files & Share Agent** (`laptop_files_agent`) | Tool-tuned model |
| Desktop & Browser Actions | `"Open Notepad and make igris_notes.txt"`, `"Open YouTube and search..."`, `"make it full screen"`, `"pause the video"` | **Windows Operator** (`desktop_actions: true`) | Tool-tuned model |
| Personal Data Research | `"What is on my calendar today?"`, `"Deep research on..."` | **Deep Research** (`/api/research`) | Thinking / larger model |
| Coding / Reasoning / Quick Chat | Code snippets, trade-off analysis, short questions, `"whats latest news"` | `/v1/chat/completions` (`OrchestratorAgent`) | Best match (`coder`, `thinking`, or `fast`) |

Users can also override the target manually with the **Auto / Windows Desktop / Files & Share** selector or toggle **Deep Research**.

### Execution-First Behavior (No Unsolicited How-To Tutorials)
- Both Main Chat ([InputArea.tsx](frontend/src/components/Chat/InputArea.tsx)) and managed agents ([agent_manager_routes.py](src/igris/server/agent_manager_routes.py)) instruct the model to **execute tasks directly with tools** and **never** respond with manual step-by-step `"how you can do this yourself"` instructions unless the user explicitly asks `"how to"`.
- If a task fails or lacks capability, the agent reports only what was attempted and why it failed.

### Non-Blocking Chat Queue ([store.ts](frontend/src/lib/store.ts) & [InputArea.tsx](frontend/src/components/Chat/InputArea.tsx))
- The chat input stays editable while Igris is working (`disabled={modelLoading}` only).
- Pressing `Enter` or clicking **Send** during an active stream appends a `QueuedChatMessage` to `queuedMessages` and shows a **Queued** banner above the input box with `Edit` and `Remove` buttons (plus `Send` when idle).
- Once the active reply completes normally (`!wasAborted && !hadStreamError`), `shiftQueuedMessage` pops the next queued message for that conversation and dispatches it automatically. Clicking the red **Stop** button halts the active run without auto-firing queued items.

### Multi-Step, Low-Context & Long-Task Execution ([agent_manager_routes.py](src/igris/server/agent_manager_routes.py))
- Web chat scopes model history to the latest clear topic change while retaining the visible transcript. A named pivot such as “What about Doomsday?” after Dune starts a new context. It can retain a prior news or release-date intent without retaining the old title. Referential follow-ups such as “What about its cast?” keep the current context, and explicit new subjects cannot inherit an earlier connector lookup through generic follow-up phrases.
- **Low-context & follow-up isolation:** `_is_desktop_followup()` keeps up to 18-word follow-ups with anaphora/continuation cues (`limit=6`, preserving up to 300 chars of prior context) while keeping standalone app/URL/file requests isolated from stale browser/YouTube runs.
- **Context budget protection:** Non-desktop agents replay `limit=16` messages with `_replay_history_messages(..., max_tool_result_chars=1200)`, and live tool outputs fed into `messages_for_llm` are capped at `12,000` chars so large directory listings cannot overflow local 4B/8B model contexts.
- **Task-scoped guardrails & YouTube search routing:** `_build_desktop_guardrail()` loads general multi-step desktop, file, and context-gathering rules and appends YouTube-specific rules only when `_mentions_youtube()` matches. `_youtube_search_url()` converts natural YouTube search+play phrasings (e.g. `"open youtube search for <query> then open/play/should play latest video..."`) directly into a Upload-Date-sorted (`sp=CAI=`) search URL.
- **Google Calendar routing, control-first clicking & browser tab tracking ([windows_desktop.py](src/igris/tools/windows_desktop.py), [agent_manager_routes.py](src/igris/server/agent_manager_routes.py)):**
  - `click` / `double_click` / `right_click` / `move` resolve `control_id` / `control_name` before `(x, y)` coordinates, strip conflicting `(x, y)` in desktop orchestration when the named control is unambiguous, and use `(x, y)` only for raw coordinate clicks or disambiguating duplicate UIA matches.
  - `open_url` matches Google Calendar `/calendar/u/<n>/` redirects and returns the opened `window` title; `FindWindow` matches updated multi-segment browser subtitles (`Google Calendar - ... - Google Chrome`, `Google Docs`, `Google Sheets`, `Google Drive`, `Gmail`), and desktop receipts refresh `inspected["window"]`.
  - `_calendar_action_url()` / `_extract_calendar_date()` start explicit Google Calendar creation requests directly on `https://calendar.google.com/calendar/r/day/<YYYY>/<M>/<D>` when a date is specified, while `_calendar_save_attempted()` prevents premature completion claims before `Save` is invoked (verified in synthetic `unittest` suites; live browser end-to-end execution after restarting the running service remains pending).
- **Direct URL short-circuit safety:** `_resolve_direct_open_url()` skips multi-step instructions containing `,`, `;`, `and`, `then`, `after that`, or `> 6` words so complex instructions run inside the full multi-turn loop.
- **Completion reviews & clean reporting:** Desktop runs enforce `max_turns >= 40`, `max_tokens >= 2048`, and up to 5 completion-review checks. `_desktop_reply()` suppresses transient intermediate failures that later recovered (or were superseded by post-error verification + clean summary) while retaining substantive model summaries, and `_persist_final()` records executed `tool_calls` even if a stream stops early.
- **Tool history sanitization:** `_coerce_ollama_tool_args()` and `_normalize_ollama_tool_args()` in [ollama.py](src/igris/engine/ollama.py) repair malformed/concatenated historical tool-call JSON before sending to Ollama `/api/chat`.

---

## 4. Agents & Tools

### Built-in & Seeded Agents
- **Files & Share Agent** ([laptop_files_agent.toml](src/igris/agents/templates/laptop_files_agent.toml)) — Browses folders across the laptop with `file_explore(depth=1)` (never raw `shell_exec` directory dumps), finds files, searches text, reads text/code/PDFs, saves created files in `~/Documents`, enforces command approvals via `AgentExecutor(confirm_callback=...)` ([executor.py](src/igris/agents/executor.py)), and emails/sends files or summaries to anyone.
- **Windows Operator** ([windows_operator.toml](src/igris/agents/templates/windows_operator.toml)) — Automates signed-in Windows UI (`windows_desktop`), creates/reads/explores files (`file_write` defaulting to `~/Documents`, `file_read`, `file_explore`), searches the web (`web_search`), and proposes terminal commands (`shell_exec`, gated by user approval).
- **My Assistant** (`personal_deep_research`) — Searches personal synced data (`knowledge_search`, `knowledge_sql`, `scan_chunks`).
- **Browser Operator**, **Inbox Triager**, **Code Reviewer**, **Research Monitor** — Built-in agent templates in [src/igris/agents/templates](src/igris/agents/templates).

### Key Tools (`src/igris/tools/`)
| Tool | ID | Capabilities |
|---|---|---|
| Laptop Explorer | `file_explore` ([file_explore.py](src/igris/tools/file_explore.py)) | `locations`, `list` (accurate `depth=1..3` without overflow, `[DIR]` first, `folders`/`files` totals, auto-inferred `action`), `find`, `search_content`, `read` (text/PDF), `info`; blocks sensitive files |
| File Read / Write | `file_read`, `file_write` ([file_read.py](src/igris/tools/file_read.py), [file_write.py](src/igris/tools/file_write.py)) | Reads/writes text files; managed agents default bare filenames into `~/Documents` |
| Send Message / Email | `send_message` ([send_message_tool.py](src/igris/tools/send_message_tool.py)) | `status`, `send` via configured Gmail (`gmail_imap.json` / SMTP) or active channels, with file attachments up to 20 MB |
| Windows Desktop UI | `windows_desktop` ([windows_desktop.py](src/igris/tools/windows_desktop.py)) | `list_windows` (includes `Taskbar`), `inspect` (DPI-aware `(x, y)` center coords, `query` search filter, `Invoke`/`Toggle`/`SelectionItem`/`ExpandCollapse`/`Value`/`Text` patterns, unique-only IDs), `screenshot` (live screen capture + Set-of-Marks boxes + grid sent to local VLM `qwen3.5:4b` to visually identify buttons & coordinates), `open_app` (Windows lookup first, known website fallback after no match, optional `file`), `open_url` (`--new-window` isolation when `Igris` is in Chrome/Edge), `focus_window`, `invoke`, `click`, `double_click`, `right_click`, `move`, `scroll` (by exact/partial `control_name`, `control_id`, or physical `(x, y)` coords), `set_value`, `send_keys`; blocks self-targeting `Igris` tabs and tolerates badge prefixes / duplicate window titles |
| Web & Live News Search | `web_search` ([web_search.py](src/igris/tools/web_search.py)) | Unrestricted real-time web/news lookup: Google News RSS + DuckDuckGo News for live headlines; You.com/Tavily/Serply/Firecrawl/DDGS for web queries |
| Shell Command Exec | `shell_exec` ([shell_exec.py](src/igris/tools/shell_exec.py)) | Runs shell commands **only after explicit user approval** (`requires_confirmation = True`) |

---

## 5. Security & Command Approval Flow

1. **Always ask before executing commands:** Any tool with `requires_confirmation = True` (including `shell_exec`) triggers `_await_tool_approval()` across both SSE streaming runs and `AgentExecutor` immediate ticks (`approvals.db` uses `busy_timeout=15000`, `WAL` check, and lock-retry handling in [approval_store.py](src/igris/tools/approval_store.py)).
2. The request writes a `HIGH`-tier `PendingAction` into `~/.igris/approvals.db` and waits for user action.
3. [ApprovalBell.tsx](frontend/src/components/ApprovalBell.tsx) polls every **1.5 seconds** while an agent is streaming and auto-opens the approval popover with **Approve** / **Deny** controls.
4. Clicking **Approve** authorizes that single execution; clicking **Deny**, closing the stream, or timing out cancels without running the command.
5. **Sensitive File Protection:** `is_sensitive_file()` blocks `.env`, private keys (`.pem`, `.key`), and credential files from `file_explore`, `file_read`, `file_write`, and `send_message` attachments.

---

## 6. Voice Output (TTS) & UI Highlights

- Igris gives the result first, then asks one short question tailored to the result. Model prompts encourage respectful, understated humor and keep serious situations plain. The web chat adds a context-specific closing for results without one and preserves exact-output requests, existing meaningful questions, and approval prompts. The normal speech pipeline reads the same closing as the displayed reply.

- The voice star and halo are cool at idle, orange while generating, transcribing, or preparing speech, and red while a tool or agent runs. Audio level drives animation size only. The listening and speaking labels still indicate voice state.

- **Voice command shortcut:** Configure the key combination under **Settings → Speech → Voice command shortcut**. The default is Ctrl+Alt+I once Speech-to-Text is enabled. Press the shortcut, speak, and pause to submit through normal chat routing and approvals. Press it again to submit sooner or Esc to cancel. The packaged desktop uses its native global shortcut plugin. On Windows, the launcher starts `deploy/windows/igris-voice-hotkey.ps1` to relay the shortcut to a background web tab over the local API. Keep the tab open and grant microphone access. A suspended browser tab cannot record. Voice commands read the reply aloud when Text-to-Speech is enabled, even if normal autoplay is off. Keyboard capture in Settings enables Speech-to-Text.
- Background shortcut verification covered local-only event delivery to one browser, duplicate protection, and a temporary Windows hotkey registration. The running backend did not yet expose the bridge routes. Its project launcher returned Windows access denied, so a live background recording and spoken reply remain unverified.
- The local Faster-Whisper backend retries on CPU if CUDA libraries fail at model load or during transcription. A live synthetic test reproduced a missing `cublas64_12.dll` before the fallback. Automated tests cover the CPU retry, silence detection, and blocked check-ins during playback. Native desktop hotkey delivery, live microphone capture and audible background playback were not verified end to end.
- The chat composer includes a **Start voice command** button alongside microphone dictation. If the browser level meter misses a quiet utterance, Igris attempts local transcription and puts the result in the composer for review instead of silently discarding it or auto-running uncertain speech. Faster-Whisper filters silence, and the browser upload uses the recorder's actual container extension.
- Transcription has a 25-second server deadline and a 30-second client deadline. **Cancel transcription** or Esc returns the composer to idle and discards a cancelled result. Health checks run off the API event loop. The API reports busy until a timed-out native Whisper worker finishes, which avoids piling up requests behind it.

- **Early Voice Start ([tts.ts](frontend/src/lib/tts.ts) & [ChatArea.tsx](frontend/src/components/Chat/ChatArea.tsx)):**
  - TTS health is checked whenever voice output or autoplay is active. This resolves the backend but does not guarantee that the first synthesis is already warm.
  - `takeSpeechChunk()` uses sentence and clause boundaries, with a short opening phrase around 48 characters. Long complete replies also split before synthesis. Later chunks cap long runs around 120 characters, with an earlier 64-character fallback during streaming. Speech runs at `1.35x`. Text renders as it arrives, independently of audio.
  - Upcoming audio is prefetched during playback and when advancing to a pending chunk. Stop cancels queued audio. Resume restarts the interrupted audio chunk, which may be a phrase within a sentence.
  - When `tts.available === true`, chunks enqueue synchronously without extra async health-probe latency. Pressing `Esc` interrupts voice cleanly.
- **System Panel ([SystemPanel.tsx](frontend/src/components/Chat/SystemPanel.tsx)):** Displays Session Uptime, persisted Total Tokens Used, live running agents (click-to-preview), persisted Device metrics (`GPU Temp`, `Power`, `Energy`), and the analog clock across restarts (`telemetry.db` backing `/v1/telemetry/stats`, `/v1/telemetry/energy`, and `/v1/savings` without resetting to 0 on server restart).
- **Saved Memories ([SettingsPage.tsx](frontend/src/pages/SettingsPage.tsx)):** Lets you view, edit, and delete stored user facts in `memory_facts.jsonl`.

---

## 7. Running, Restarting & Testing

```powershell
# Start / restart / stop Igris from repository root:
.\.venv\Scripts\jarvis.exe start
.\.venv\Scripts\jarvis.exe restart
.\.venv\Scripts\jarvis.exe stop

# Run backend unit tests:
.\.venv\Scripts\python.exe -m unittest tests/tools/test_web_search_news.py tests/tools/test_windows_desktop_actions.py tests/tools/test_file_explore_and_send.py tests/server/test_desktop_orchestration.py -v

# Run frontend unit tests & build static bundle (outputs to src/igris/server/static):
Push-Location frontend
npm test
npm run build
Pop-Location

# Sync Automation Workbench feed:
.\.venv\Scripts\python.exe scripts/sync_workbench.py
```

---

## 8. Documentation Maintenance Policy

- The desktop bundle now declares Igris as its product and tray name with the `com.igris.desktop` identifier. The installer includes the upstream license. First-run backend setup uses the project fork's `Test` branch and prefers Igris-named checkouts. The public API title is Igris and new clients send `X-Igris-Timezone`; the server also accepts the previous header.
- Fresh state defaults to `~/.igris` or `$XDG_DATA_HOME/igris`. If the old default directory exists and the new directory has not been prepared, the app reads and writes the existing directory. `IGRIS_HOME` takes precedence over the legacy environment override. The desktop uses the same directory selection for inference and overlay settings. Running the app does not move existing state. Stop the stack and secure a consistent SQLite and connector backup before a deliberate state migration.
- Fresh sign-in registration uses the Igris task name. Existing installations reuse the legacy task name to keep a single trigger. The launcher prefers `igris.exe` and can still use the existing executable until the environment is synced. Both frontend bundles must be rebuilt when preparing a source upgrade.
- Local desktop builds have no update feed. The desktop release workflow uses the fork's release feed with the `IGRIS_UPDATER_PUBLIC_KEY` repository variable and matching signing secrets. Current downloads are linked through Igris releases. The new Windows bundle identity, signed updater, deep-link registration, and the running user's task and state migration need live verification.

- The visible app name is Igris in setup, Windows launcher messages, the desktop window and overlay, CLI banners and status, troubleshooting text, and new connector setup labels. The `igris` command is an alias for the existing CLI. An existing editable environment must run `uv sync` with its normal extras to install the alias. The old `jarvis` command remains available for existing automation.
- The source license and upstream copyright identify the original rights holders. Keep those notices even when renaming the product. A different attribution would require separate rights from the original holders or an independent implementation. The GitHub repo URL, `igris` import and package names, existing state folder, API headers, desktop bundle identity, and Windows task identifiers are compatibility boundaries. Renaming those would require a package and updater migration, versioned client aliases, and a tested settings and startup migration. Upstream installer links retain the actual artifact names until Igris publishes its own builds.
- App recordings use the Faster-Whisper low-latency profile with a single decoding candidate and at most one alternate temperature. Batch and CLI transcription retain their existing decoding defaults. Voice activity detection, language detection, and CPU fallback are retained. PyAV reads a memory stream directly, eliminating temporary-file creation and deletion. A retry receives a fresh stream. Voice commands finalize after one second without detected speech and offer a reviewable draft after six seconds without a detected voice. The timer change removes 500 ms from the normal pause and two seconds from the quiet-draft wait. Full decode latency and accuracy depend on the model and device.
- Verified 211 frontend tests, TypeScript, the Windows web bundle build, 15 Faster-Whisper unit tests with native inference mocked, CLI entry-point configuration, and Windows launcher syntax. Windows denied access when this session tried importing the PyAV native DLL, so live microphone timing, recognition accuracy, and end-to-end cancellation with native recognition remain unverified. The native desktop installer and updater were not rebuilt.
- The Igris README, documentation landing page, browser title, installed web app label, and Settings About section use the Igris name. The text setup guides replace the inherited promotional demo and showcase screenshots. The Apache 2.0 license, copyright attribution, code identifiers, and technical architecture diagram remain available.
- The frontend type check, 211 frontend tests, and the Windows web build passed. The generated page and manifest identify Igris. The source license matched the checked-in version, and no references to the removed media remained. A full documentation-site build was unavailable because MkDocs is missing from this environment.

### File edits and activity watches

For an existing UTF-8 text, Markdown, or code file, give Igris the filename and the exact change. The file agent reads the file, applies a focused patch, and checks the resulting text. Existing directory restrictions and sensitive-file protection apply.

Use chat to save or stop watches. Example requests include “Notify me when this YouTube channel uploads,” “Notify me when `@channel` posts on Telegram,” and “Notify me when `@sender` messages me in my Telegram inbox.” Give Igris the channel link or exact username when the subject is ambiguous. Say “List my activity watches” to see saved watches and any source errors.

Watches run in the background while the Igris service is running. They use the existing notification feed, Windows toast, and voice settings. Igris remembers each watch and delivered event in its local task database. Alerts begin with new activity after the watch is created. Telegram private messages produce sender-only alerts. Telegram polling reads the recent history of the selected channel or exact private chat and may miss older activity after extended downtime.

YouTube uses the public uploads feed. A channel ID or `/channel/UC…` link also works when YouTube does not resolve an `@handle`. Personal Telegram uses a separate local account session. Enable the `telegram-inbox` extra and run the login from the same Windows account and Igris data directory used by the service. Obtain the required application API ID and hash from Telegram. [Telegram API application setup](https://core.telegram.org/api/obtaining_api_id)

```powershell
.\.venv\Scripts\python.exe -m igris.tasks.telegram_account login
.\.venv\Scripts\python.exe -m igris.tasks.telegram_account status
```

Enter your credentials, login code, and any Telegram two-step verification password directly in the terminal when prompted. The status command reports local availability without printing secrets. Session files remain local and are protected from Igris file tools.

Verification covered 213 frontend tests, a production frontend build, and 137 focused Python tests covering managed file edits, watch persistence, deduplication, synthetic Telegram activity, and existing reminder behavior. A live public YouTube request reached the feed endpoint, which returned an empty feed in this environment. Live personal Telegram delivery still requires a locally authorized account.

### Tasks, reminders and briefing preferences

- Optional idle check-ins ask "Can I help with anything?" while the local Igris app remains open. Background and unfocused windows are eligible. Check-ins require voice output, roughly 15 minutes since the last interaction with Igris, an idle chat and microphone, and a two-hour cooldown. Quiet hours and the **Offer help when Igris is idle** preference apply. Normal spoken notifications can interrupt a check-in. A browser can delay background checks or suspend an inactive tab.
- The Windows audio gate checks active playback sessions on all active render devices in the local console session. It does not record audio. Unsupported sessions and probe failures suppress the prompt. The local probe executed successfully and withheld speech in the observed session. The running API publishes the check-in route. An audible end-to-end check-in remains unverified.

- In chat, ask Igris to mute or unmute automatic updates about a source or topic. `task_manage` stores the preference independently of chat and applies it to sign-in and scheduled briefings. Explicit reminders still run for muted topics. If a reminder request omits the time, Igris asks for it.
- Unseen reminders and briefings have one follow-up after 15 minutes. The scheduler requests a Windows toast, refreshes the app feed, and makes an audible follow-up eligible when quiet hours and audio availability permit. The feed shows the persisted follow-up marker, including after reconnect. No follow-up email is sent. Marking an update seen or completing or deleting its task stops automatic voice and pending repeats. The briefing follow-up adds a short unread nudge while preserving deduplication for items already heard.
- The Windows API process checks recent unread reminders and scheduled briefings for up to 10 minutes. It gives the browser at least 20 seconds to claim playback, then can read the notification locally with Kokoro and the Windows audio device, including when the browser is closed. Both delivery paths share a playback claim and mark items heard only after completion. Windows fallback waits for idle console audio and respects quiet hours, mute filters, and the configured Kokoro voice. It runs independently of the reminder scheduler. A scheduled briefing with no items to read can still announce that it is ready.
- Briefing emails include a plain-text fallback and a styled HTML version with a date, IST slot, and short unread inbox, upcoming Calendar, and pending-task sections. Rows include available times, and unavailable sources have a separate message from empty results. Gmail uses an unread Inbox query and the IMAP fallback uses a read-only UNSEEN search. The briefing skips automated Igris and legacy OpenJarvis reminder and briefing subjects when reading the unread inbox. Filtering requires no mailbox migration. Background mailbox indexing keeps its existing scan rules. Email still uses the existing self-recipient and sensitivity approval checks.
- Eleven focused personalization tests passed, including unread filtering, read-only IMAP selection criteria, and both MIME alternatives rendered with synthetic data. Live Gmail rendering and delivery were not tested.
- Eight focused personalization tests passed with native audio mocked and the sandbox's unavailable optional PyTorch and IST time-zone files substituted in the test runner. The frontend type check, 211 tests, and Windows bundle build passed. The live database showed previously claimed follow-ups, but that does not verify toast display. A restart and a live Windows sound test are still needed.
- The startup player waits until the frontend is ready, then gives the desktop 30 seconds before requesting speech. It checks that the personal API is ready. Automatic delivery on the updated live service and actual Windows sign-in are still unverified.
- Verification covered muted headlines, explicit reminders, a persisted one-time follow-up across a database reopen, acknowledgment and task completion, and preserving speech deduplication while resurfacing an unseen briefing. The focused personalization and frontend routing suites passed, as did TypeScript checking and startup-script parsing.

- The Windows sign-in launcher starts a local speech player after the backend is ready. It speaks recent email, calendar, and active task updates from the existing briefing sources. Sign-in adds voice delivery. The existing 1 PM and 9 PM IST schedules keep their established in-app, toast, voice, and self-email behavior, including approval for sensitive outbound content. Sign-in and scheduled personal speech require local Kokoro.
- Settings → Personalization lets the user choose a voice, briefing tone, first source priority, and quiet hours in IST. Preferences are stored in the local task database and can be reviewed, changed, or cleared. Quiet hours suppress automatic speech. An explicit Play action still works. Other delivery channels and the scheduled times continue as configured.
- The task panel and `task_manage` support one-time reminders and daily reminders at an explicit HH:MM IST. Daily reminders advance to the next occurrence. Done and deleted tasks retain the existing lifecycle and per-task purge approval.
- Sign-in and scheduled speech share an item-level history. Only successfully finished items are marked heard. A playback interruption leaves unfinished items eligible for a later briefing. Changed calendar or task details produce new update keys.
- Earlier validation covered frontend tests, TypeScript, a production build, synthetic backend tests with a fixed IST offset, and PowerShell parsing. The backend environment blocked full HTTP integration testing.

Repository-level `AGENTS.md` requires updates to this guide whenever project behavior changes. Record verification and unresolved limitations, and exclude credentials and private content.

### Task storage and scheduled delivery

- **Chat-Independent Tasks & Reminders ([store.py](src/igris/tasks/store.py), [task_manage.py](src/igris/tools/task_manage.py)):**
  - Saved in `~/.igris/tasks.db` (`personal_tasks` & `task_notifications`) independently of frontend chat history (`localStorage`).
  - Registered `task_manage` in [tools/\_\_init\_\_.py](src/igris/tools/__init__.py) and `_DEFAULT_TOOLS` in [serve.py](src/igris/cli/serve.py), with task/reminder prompts routed directly to Main Chat in [chat-actions.ts](frontend/src/lib/chat-actions.ts).
  - Completing or deleting a task marks it deleted (`status = 'deleted'`, `deleted_at` set) with no recovery back to active, leaving only remaining pending tasks in active lists and briefings. Rows are never auto-purged; permanently deleting a record requires its own per-task `TIER_HIGH` approval in `ApprovalStore` / [approval_routes.py](src/igris/server/approval_routes.py) (`ApprovalBell`).
- **Twice-Daily Briefings (`1:00 PM` & `9:00 PM IST`) & Combined Delivery ([personal_service.py](src/igris/tasks/personal_service.py), [tasks_routes.py](src/igris/server/tasks_routes.py), [PersonalNotifications.tsx](frontend/src/components/PersonalNotifications.tsx)):**
  - `PersonalService` runs inside `igris serve` (20s reminder poll + `13:00` and `21:00` IST briefing slots with `30`-minute catch-up and slot deduplication via `personal_state`).
  - Briefings combine recent email headers (`gmail` REST connector first, `gmail_imap` fallback), upcoming `gcalendar` events, and active tasks from `tasks.db`.
  - Combined delivery spans: (1) in-app SSE (`/v1/tasks/events`) + persistent feed (`/v1/tasks/notifications`), (2) Kokoro TTS (`1.35x`) respecting existing pause/stop/`Esc` behavior, (3) native Windows toast via PowerShell WinRT (`send_windows_toast`), and (4) SMTP email strictly to the user's own address configured in `gmail_imap.json` (never guessed if absent). Outbound emails pass through `assess_outbound_sensitivity()` (`SecretScanner`, `PIIScanner`, and consequential-content patterns) and queue `outbound_email_approval` (`TIER_HIGH`) instead of sending automatically if flagged.
- **Ultra-Short Direct Replies:** Updated `[agent].default_system_prompt` in `~/.igris/config.toml`, [InputArea.tsx](frontend/src/components/Chat/InputArea.tsx), [store.ts](frontend/src/lib/store.ts) (`ultraShortReplies`), [SettingsPage.tsx](frontend/src/pages/SettingsPage.tsx), agent templates, and active `agents.db` rows to reply in one short sentence (`<= 15` words) or up to 3 tiny bullets unless detail is requested.
- Synthetic reminder and briefing tests used mocked toast, email, and connector callbacks. Live tests and deployment status are listed below.
### Desktop verification history
- Earlier live tool checks reused and inspected an existing ChatGPT window and reported a synthetic missing app. Scripted model turns exercised multi-step orchestration. Those checks did not exercise ChatGPT cold launch or live multi-step model control.
- The current native lookup checks existing app windows, visible taskbar targets, the Windows app catalog, and Start Menu or Desktop shortcuts. It waits up to 12 seconds for a matching window. Plain goals such as "open ChatGPT" or "launch Obsidian" use installed-app lookup first. Known website fallback requires a confirmed missing app and a request that allows web fallback.
- The latest local pass ran 205 frontend tests and two isolated desktop regression checks. Full backend orchestration and the Pillow screenshot test were blocked by the local Python environment. The running service still needs to load the updated desktop code before live end-to-end verification.

### Long desktop runs and model choice

- Reviewed the OpenUltron source at revision `3fd7ad9bf5674bc1758ddd3f2faf1a9da2704c50`, including its Pilot action loop. Igris adopts the practice of keeping the request and concise tool receipts in context while using the latest screen observation. Its existing local tools and approval flow handle execution. [OpenUltron](https://github.com/codeWithNitish01/OpenUltron/tree/3fd7ad9bf5674bc1758ddd3f2faf1a9da2704c50)
- Long Windows runs compact older context while retaining the original request, the first recorded plan, recent tool receipts, and the latest complete tool exchange. When a model proposes a batch containing a Windows action, the operator executes the first call and asks the model to continue from its result.
- Windows mutations invalidate cached click points. Coordinate clicks require recent UI Automation points or a coordinate pair supplied in the request. Screenshots still help locate controls. If the final desktop change lacks a confirming observation, the reply reports that explicitly.
- Kept the active local default `qwen3.5:4b` after reviewing the prior `9b` reversal. In one simulated workspace task at 8,192 context tokens, Qwen listed two folders, wrote an inventory, and read it back. The run took 58 seconds with the model unloaded between calls. Hermes 3 8B issued no tool calls on the same prompt. Model files and weights were unchanged.
- The long-context regression and seven file-agent tests passed in the bundled Python runtime.

### Connector, voice and startup guidance

- Startup uses the main app without automatically opening the giveaway or analytics dialog. Open **Settings → Privacy → Manage sharing** to review or change sharing preferences. Updating the frontend preserves saved preferences.
- The frontend type check and all 211 frontend tests passed after this change. The Windows startup bundle in `frontend/.igris-web` was rebuilt. A live desktop launch remains unverified.
- Local folder inventories group entries under their actual parent with direct counts. Depth 1 lists direct entries. Depths 2 and 3 include subfolders. Bounded pages report the displayed count and next offset. Unreadable directories are reported as partial. Chat uses the actual tool listing for inventory requests.
- Request live Drive inventories with “List files in Google Drive” or “List files in Google Drive/Projects including subfolders”. The connector lists by parent ID, follows page tokens, and rejects ambiguous folders. Document content searches still use the synced index. Trees cover up to three levels and 100 visited folders, with partial coverage reported explicitly.

- Connector routing recognizes “in drive” and read requests that include “open it and tell”. Short follow-ups such as “what's there” retain the immediately preceding connector request. Explicit desktop actions still use the desktop route.
- Research receives the actual connected-source inventory and indexed chunk counts. Broad requests instruct the agent to search sources separately. A live retrieval test returned 4 Gmail, 5 Drive, and 5 Calendar matches.
- Google Drive exports Google Workspace document text. Other formats currently store filename metadata only. PDF/image contents, including scanned cards, are not extracted. Research must identify this limitation and provide the matching file link instead of denying all Drive access or inventing contents.

- Earlier Kokoro synthesis took about 1.5 seconds for a short test phrase. It measured audio preparation. Audible timing with simultaneous model output remains unverified.
- The Windows launcher uses the prebuilt `.igris-web` bundle on `127.0.0.1:5173` with the API on port 8000. After frontend changes, rebuild from `frontend` with `node node_modules/vite/bin/vite.js build --outDir .igris-web`. If the bundle is missing, the launcher uses Vite development mode. The scheduled task waits 45 seconds after sign-in. The launcher checks Ollama, the API, and the web app every 30 seconds and attempts recovery after two failed checks with a two-minute per-service cooldown. It leaves occupied ports alone and logs recovery outcomes to `%LOCALAPPDATA%\Igris\logs\startup.log`. Use `run -Once` to start without ongoing monitoring.
- PowerShell syntax and five synthetic recovery checks passed. The prior live check showed the API listening while the usual Ollama and frontend ports had no listeners. Port probing is sandbox-blocked here, so live automatic recovery and sign-in registration still need verification.
- The one-shot launcher started the built frontend in Windows PowerShell. The app, proxied `/health`, and proxied `/v1/info` returned HTTP 200. Windows Task Scheduler returned `0x80070003` during registration and Windows would not save the fallback Startup shortcut from this session. Automatic launch and CPU usage at sign-in remain unverified.
- The YouTube play-and-like workflow remains unverified end to end. Search parsing and desktop control handling have been updated, but no completed playback-and-like test is recorded.

### Live verification still pending

- The project `.venv` launcher returned Windows access denied. An isolated Python 3.12 environment used the locked test dependencies and a Rust extension built from the copied source. The broad synthetic backend run selected 10,281 tests and finished with 10,032 passes, 96 failures, 159 skips including collection skips, and one collection error. A targeted rerun after restoring missing test fixtures and making the Rust extension visible to subprocesses produced 123 passes and one failure. The Twitter example tests and all five previously unrun Windows Desktop pytest tests passed in that rerun.
- The managed ChatGPT launch test still failed on rerun. The desktop tool module is reloaded when the test fixture clears the tool registry, which can replace the patched class. The test reached the Windows idle guard and returned `paused_for_user`, leaving the launch unverified. Other broad-run failures include Windows and POSIX tooling assumptions, the added `task_manage` default, and the Ollama context-size expectation. Live, cloud, dataset, and credential-dependent cases were excluded.
- The running API exposed health and speech routes during this review. It did not publish the task, preference, or sign-in speech routes present in the worktree. Loading the updated service and exercising those routes remain pending.
- The previous live speech test returned a valid WAV for synthetic text and Windows SoundPlayer completed playback. Audible output and automatic sign-in speech remain unverified. Neither Startup folder showed an Igris entry, and Task Scheduler lookup failed in the test session.
- Live Windows toast delivery failed in the test session with an app-disabled and access-denied result. The pending checks are live toast display, timed reminders after originating chat deletion and service restart, and scheduled 1 PM and 9 PM IST delivery. A synthetic self-email was prepared for review only. Live email delivery remains unverified.
- An earlier Windows Operator test confirmed Calculator displayed 63 and exercised the human-input pause guard. Live ChatGPT cold launch and multi-step execution through the current build remain unverified.
