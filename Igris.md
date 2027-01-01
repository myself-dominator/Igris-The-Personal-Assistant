# Igris System Guide

Comprehensive reference for the local Igris installation covering backend configuration, task routing, managed agents, desktop/file/email tools, security & approvals, speech/TTS, frontend UI, and CLI operations.

---

## Rename and migration

Igris uses `igris` for the Python package and CLI, `igris_rust` for the native extension, and `com.igris.desktop` for Windows desktop packaging. New source checkouts can use an `Igris` directory. The Windows full-stack startup task is `Igris` and the optional backend-only installer task is `Igris API`. Use one startup method for a given port.

For existing data, stop the launcher and local services before running the [Windows migration](deploy/windows/README.md#upgrade-an-existing-installation). The script checks the copy and SQLite databases before putting the data in the new directory. Keep the original private data as a rollback copy until you verify the new installation. Browser settings migrate at the same origin. The desktop copies each previous key into the Igris credential store when the key is first used. Older deep links and timezone headers can still be read.

Verification covered 212 frontend tests, 67 focused Python tests, the Igris CLI help and version entry points, both web bundles, PowerShell parsing, lockfile metadata, and a migration with synthetic SQLite and connector files. Antigravity installed the locked desktop and voice Python dependencies and received HTTP 200 for the API and proxied web smoke tests against synthetic state. After installing Visual Studio Build Tools and the Windows SDK, Antigravity built and imported the native extension and repeated the synthetic API and web checks successfully.

On 2026-12-28 IST, the source installation moved to an Igris-named checkout at revision `ec85b885`. The migration verified 38 files, and the running API uses `~/.igris`. The `Igris` scheduled task launches the API, web app, voice hotkey helper, and sign-in briefing player. The former task is disabled, with its export and the earlier checkout and data available for rollback. The new task starts in the background. To restore opening the browser at sign-in, add `-OpenBrowser` when registering it.

The live checks confirmed app load, migrated task and memory state, connected-source status, speech endpoint health, hotkey registration, and briefing configuration at 1 PM and 9 PM IST. Re-registration restored `-OpenBrowser` on the `Igris` task while keeping `Igris-OpenJarvis` disabled, and `--extra browser` (`playwright==1.65.1`, Chromium `1254`) passed a read-only `_BrowserSession` check against `http://127.0.0.1:5173/`. The IMAP API/UI difference is expected: `/v1/connectors` reports both `gmail` and `gmail_imap` connected (`sync_state.db` has 8 and 12 synced items), `DataSourcesPage.tsx` merges them into one Gmail card via `preferredGmailConnector()`, and the disconnected `Email (IMAP)` card is the separate generic `imap` connector. The legacy `OpenJarvis:` briefing email filter regex, `igris-startup.ps1` title regex, `mkdocs.yml` author attribution, and misleading `Igris` download/install links pointing at upstream OpenJarvis releases were repaired (verified with 19 passing briefing tests, clean PowerShell parsing, and zero misleading doc links; the running API loads the updated filter regex on next restart). Browser history in the regular profile, actual mic capture and audible speech, the hotkey trigger, toast and email delivery, real sign-in, and both scheduled runs still need observation. The independent Tauri Windows installer attempt was blocked by the shell's connection to the Cargo registry. The published source revision has no release tag on the fork, so a fresh environment can display a development version that includes its commit ID.

The root README and default Bash and Windows source installers use the Igris fork’s `Master` branch. Use `Test` for development and verification. The optional GitHub issue-reporting recipe targets the Igris repository. Seventy-seven focused briefing and Twitter bot tests passed with synthetic inputs.

The public SDK uses `Igris`, `IgrisSystem`, and `IgrisConfig` as its primary Python names. Existing SDK imports and the older model-picker environment variable remain compatible. Package metadata, the documentation site, and the app's About page identify the Igris contributors. The original upstream copyright and license remain in the repository. The Igris credits were verified in a production web build. All 212 frontend tests and 105 focused Python tests passed. Three SDK streaming tests did not complete in the restricted test session and were excluded from the focused result.

Repository documentation now uses `Igris.md` for setup and troubleshooting. Public contribution forms, their instructions, and the issue self-assignment workflow were retired. The Apache 2.0 license, upstream attribution, development instructions, and build and test workflows remain available.

## Build 1.27.33.1

- The README maps the backend, editable action folders, frontend, native app and deploy scripts. Windows and Bash installers default to `Master` for fresh remote clones. The existing development branch and local-source installer support remain available.
- On Windows, use “check WinGet updates” or “run WinGet updates.” Direct WinGet upgrades use fixed arguments, a one-time approval and a background job. “Update all apps” retains the reviewed Multifunction.bat option. An installer or AppX error appears in the result even when other packages succeeded.
- On Linux, use “check Linux package updates,” “dry run Linux package updates,” and “update Linux packages.” Igris detects APT, DNF, Pacman or Zypper in system directories. Updates use `IGRIS_LINUX_PACKAGE_UPDATES=1` or `[tasks] linux_package_updates = true`, one-time approval, and existing privileges. Checks can use cached package metadata. Igris returns an elevation-required result when it lacks package-manager permissions. Never run the entire assistant as administrator just to update packages.
- New YouTube notifications name the channel from the feed, the saved Takeout label, or the tracked handle/ID. An HTTP 503 without a provider retry hint can use the channel’s public uploads playlist. The same-channel check and persistent deduplication still apply. A continuing service error stays visible with backoff.
- Settings → About and `igris --version` report the application build number from `src/igris/VERSION`. The right panel shows CPU temperature where supported. The native shell initializes signed updates only when its bundle supplies updater settings. The web service worker lets `/companion` reach the backend.

## 1. System Architecture

Igris pairs a FastAPI backend with a React interface packaged inside the Tauri
desktop app. Open the installed app from the system menu or run `igris gui`.
The desktop shell starts its managed backend after setup or connects to an
existing backend. The server keeps its API, local automation services, and
paired phone activity view.

| Layer | Location | Purpose |
|---|---|---|
| FastAPI App & Middleware | [app.py](src/igris/server/app.py), [middleware.py](src/igris/server/middleware.py) | HTTP server startup, CORS, auth, CSP, agent runtime state |
| Chat & OpenAI-Compat Routes | [routes.py](src/igris/server/routes.py) | `/v1/chat/completions`, `/v1/models`, `/v1/tools`, telemetry & memory injection |
| Managed Agents & SSE Loop | [agent_manager_routes.py](src/igris/server/agent_manager_routes.py) | Streaming tool-call orchestration, desktop & file agents, trace logging |
| Approval Queue Routes | [approval_routes.py](src/igris/server/approval_routes.py) | `/v1/approvals/pending`, `/approve`, `/deny` |
| Speech & API Routes | [api_routes.py](src/igris/server/api_routes.py) | `/v1/speech/synthesize`, `/v1/speech/tts/health`, connectors, research |
| Ollama Engine Adapter | [ollama.py](src/igris/engine/ollama.py) | `/api/chat` client, streaming tool-call parsing, malformed tool arg sanitization |
| Desktop interface | [frontend/src](frontend/src) | React UI, task router, queued input, early-start TTS, system panel, approvals |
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
`planChatTask()` classifies each new prompt automatically before dispatch:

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

# Run desktop interface tests and build the bundle in frontend/dist:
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

Enter the phone number associated with your Telegram account, including its country code. Igris allows sign-in requests to follow a Telegram data-center redirect. If a code expires, start the login command again and enter the newest code. A login retry takes effect immediately and can run while the Igris service is open.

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

## 9. Activity Watches, Scoped File Edits, Notification Bridge & App Updates (2026-12-28)

- **YouTube public uploads-feed watcher** ([activity_watches.py](src/igris/tasks/activity_watches.py), [store.py](src/igris/tasks/store.py), [task_manage.py](src/igris/tools/task_manage.py), [tasks_routes.py](src/igris/server/tasks_routes.py)):
  - Fixed the public Atom endpoint from `/xml/feeds/videos.xml` (which returned an empty 463-byte static file) to `https://www.youtube.com/feeds/videos.xml?channel_id=...`, and replaced the 1 MB HTML limit with a streaming early-stop parser (4 MB cap) so real `@handle` pages resolve without exceeding the limit.
  - Added durable baseline seeding of older upload IDs (`personal_activity_seen` + `baseline_at`, while still delivering uploads published at/after watch creation exactly once), cached `resolved_channel_id`, canonical `youtube:<channel_id>` deduplication across `@handle` and `UC...` watches (plus reusing existing resolved watches), and persisted per-watch exponential backoff respecting HTTP 429/503 `Retry-After` (404/permanent errors back off 15 minutes).
  - Added deterministic LLM-free command routing (`parse_watch_request`, `POST /v1/tasks/watches/command`, `GET/POST/DELETE /v1/tasks/watches`, `POST /v1/tasks/watches/import`) requiring affirmative watch intent and rejecting negated/hypothetical/question phrasing. Asking only for `"my account"` / `"my channel"` asks which channel or whether the user wants all subscriptions; asking for `"all subscriptions"` (selected by Yashvant) offers explicit Takeout CSV, OPML XML (accepting both `/feeds/videos.xml` and `/xml/feeds/videos.xml`, rejecting DOCTYPE/ENTITY), or plain-list import with clear coverage limits (no cookies, no Data API key, public Atom feeds only).
  - `send_windows_toast` now passes `CREATE_NO_WINDOW` and keeps the honest `"dispatched"` status; activity notifications record `quiet_hours` and `voice.status = "suppressed_quiet_hours"` when quiet hours are active.
- **Scoped local file and folder commands** ([file_edit.py](src/igris/tools/file_edit.py), [\_\_init\_\_.py](src/igris/tools/__init__.py), [\_paths.py](src/igris/tools/_paths.py), [laptop_files_agent.toml](src/igris/agents/templates/laptop_files_agent.toml), [agent_manager_routes.py](src/igris/server/agent_manager_routes.py), [chat-actions.ts](frontend/src/lib/chat-actions.ts)):
  - Added `FileEditTool` (`file_edit`) using OS file APIs only (no desktop takeover): exact `add_line` / `remove_line` preserving detected encoding (`utf-8`, `utf-16-le/be`, `utf-32-le/be`, strict `cp1252`), BOM, and original CRLF/LF/CR endings byte-for-byte on untouched lines with same-directory atomic replace (`ReplaceFileW` on Windows to preserve ACLs, pre-replace stat-identity and SHA-256 conflict detection), and duplicate/missing/ambiguous/locked feedback.
  - Added single-level `create_child` / `remove_child` validating child names (rejecting separators, `..`, reserved Windows device names, symlinks, Windows NTFS junctions/reparse points, unsupported UNC/root trash targets, sensitive files, and paths outside `security.allowed_dirs`). `remove_child` binds its per-target `TIER_HIGH` approval in `ApprovalStore` to `(st_dev, st_ino, st_size, st_mtime_ns)` and defaults to reversible Windows Recycle Bin removal (`SHFileOperationW` with `FOF_ALLOWUNDO`); `permanent` requires its own approval key.
  - Relative ambiguous targets clarify with matching paths rather than guessing.
- **WhatsApp and Instagram sender-only alerts** ([notification_bridge.py](src/igris/tasks/notification_bridge.py), [deploy/windows/notification-bridge/](deploy/windows/notification-bridge/README.md)):
  - Documented Windows `UserNotificationListener` requirement: package identity (sparse MSIX with `uap3:Capability Name="userNotificationListener"`) plus one-time user consent in Windows Settings. Shipped minimal C# bridge (`IgrisNotificationBridge.cs`), `AppxManifest.xml`, placeholder PNG icons under `Assets/`, and `build-and-register.ps1` (excluding `\Facade\` WinMD to avoid `CS1704`; never auto-registered, never changes privacy settings).
  - Bridge and ingest require anchored official native package identities (rejecting spoofed app IDs and ambiguous browser notifications), forward only fresh notifications (startup floor in daemon mode, bounded `--max-age-seconds` on `--once`), re-check `GetAccessStatus()` on every poll, only mark seen after ingest succeeds (retrying transient failures), and read/allowlist only app identity and the first header line (sender); `body`/`text`/`message`/`preview` fields are dropped and never stored. Hidden/generic previews are rejected rather than guessed. Loopback ingest requires `X-Igris-Bridge-Token` stored at `0o600` in `<config_dir>/notification_bridge.json` and rejects browser `Origin`/`Sec-Fetch-Site` headers. Push-only `whatsapp_sender`/`instagram_sender` watches are skipped by polling.
  - Status clearly distinguishes `supported_ready`, `package_identity_required`, `permission_denied`, `permission_unspecified`, `bridge_not_running`, `absent_desktop_app`, and `unattributable_hidden_preview`; Android `NotificationListenerService` local pairing remains documented as an opt-in fallback only when Windows notifications are unavailable or unattributable.
- **App updates (`Multifunction.bat` option 2 one-shot)** ([app_updates.py](src/igris/tasks/app_updates.py), [multifunction-winget-oneshot.patch](deploy/windows/multifunction-winget-oneshot.patch), [InputArea.tsx](frontend/src/components/Chat/InputArea.tsx)):
  - Backed up `C:\Users\yashv\Documents\Attachments\Scripts\Multifunction.bat` to `Multifunction-backups\Multifunction-20261228-233528-742.bat` and added a `--igris-winget-update` noninteractive guard before the auto-backup and UAC elevation check that jumps straight to the existing option 2 `:WINGET` handler, skips `cls`/`timeout`/`goto MENU`, calls `winget` with `call`, adds `--silent` only in the oneshot branch (preserving interactive option 2 flags and options 1 and 3–9), and emits/exits with the exact `IGRIS_WINGET_EXIT` status (9009 if WinGet is missing). Exact unified diff saved in `deploy/windows/multifunction-winget-oneshot.patch`.
  - `AppUpdateRunner` dispatches only that exact allowlisted script (refuses unpatched/symlinked/other scripts), uses `[absolute cmd.exe, "/d", "/c", str(batch_path), "--igris-winget-update"]` (tested with spaces in folder path) with `CREATE_NO_WINDOW`, `stdin=DEVNULL`, bounded timeout + child-tree kill, separate `_STATE_LOCK` and `_EXEC_LOCK` plus OS file lock (`app_updates.lock`) so `get_app_update_status()` never blocks while WinGet runs, classifies `completed`/`no_updates`/`failed`/`winget_missing`/`timed_out` (handling WinGet `0x8A15002B`/`-1978335189`, `3010`/`1641` without forcing reboot, and `1223`/`5` installer/elevation prompts), and publishes via `PersonalService.publish_app_update_notification` (`kind="app_update"`, persistent feed + SSE + quiet-hours-aware voice suppression).
  - Plain requests (`"update all apps"`, exact `Multifunction.bat` path with `go to` or `goto` and optional quotes) route directly to `POST /v1/tasks/app-updates/run` with `X-Igris-Client: web`; the route enforces loopback, `X-Igris-Client`, non-cross-site `Sec-Fetch-Site`, and trusted loopback `Origin` (rejecting unrelated origins with 403).
- **Verification & remaining limitations**:
  - Passed 56/56 `unittest` tests (`tests/tasks/test_new_igris_features.py`, `test_telegram_account.py`, `test_personalization.py`, `test_personal_tasks_and_briefings.py`), all 6 tests in `tests/tasks/test_activity_watches.py` (including the original post-creation restart/dedup regression via minimal `pytest` shim because `pytest` is absent in `.venv`), 38/38 Vitest files (214/214 tests, keeping `'Open YouTube and watch this video'` -> `'browser'`), `npx tsc --noEmit`, `py_compile`, FastAPI route origin/header rejection tests, `IgrisNotificationBridge.cs` compilation via `.NET Framework csc.exe` + `Windows.winmd`, `makeappx.exe` sparse MSIX packing with `Assets/`, exact byte-for-byte `multifunction-winget-oneshot.patch` verification, and live public YouTube Atom feed + `@GoogleDevelopers` handle smoke test (`UC_x5XG1OV2P6uZZ5FSM9Ttw`, 15 entries).
  - Real `Multifunction.bat` bulk upgrade was NOT run; patched script was tested only on a temporary copy inside a folder containing spaces with a fake `winget.cmd` (`0` completed, `0` no_updates, `5` failed, `9009` missing, verifying `--silent` argument and emitted `app_update` notifications).
  - Codex independently passed all 214 frontend tests, TypeScript checking, a production web build, and 26 focused Python tests with synthetic data. It also verified both accepted batch-request phrases, rejection of an unrelated browser origin, WinGet exit-code reporting with a fake executable, and compilation and unsigned MSIX packaging of the Windows bridge. The [Igris engineering manual](https://app.notion.com/p/4414f73f72fd81c2918bd7aff9e2abb2) records the setup and checks.
  - The live service still needs the new API and web bundle. Import the subscription CSV to activate YouTube alerts. Windows sender alerts require bridge registration and user consent, followed by a real message check for each app. Visible Windows toast delivery is pending.

## 10. Background Voice, Local Script Discovery & Bridge Validation (2026-12-29)

- **Background voice for all Igris updates** ([personal_service.py](src/igris/tasks/personal_service.py), [store.py](src/igris/tasks/store.py)):
  - Diagnosed why live Telegram alerts appeared only in the browser tab: `windows_playback_is_idle()` returned `False` while an unrelated Windows audio session was active (`active_sessions=1`), `recent_voice_notifications()` applied `LIMIT 20` before filtering already-heard unacknowledged rows (starving newer burst alerts), and `Windows.SystemToast.StartupApp` has `Enabled = 0` in Windows notification settings (left unchanged).
  - Updated `_play_pending_windows_voice()` so `activity`, `script_result`, `app_update`, and `reminder` alerts speak over unrelated active Windows audio sessions by default (while preserving quiet hours, mute/voice preferences, sender-only privacy, browser/Windows double-speak claim coordination, and 1 PM/9 PM IST briefings). Scheduled `briefing` notifications still wait for idle audio; setting `personal_preferences.defer_activity_over_audio = true` defers activity alerts as well without dropping them. `last_voice_wait_reason` records `"active_windows_audio_session"` whenever any alert in a tick is deferred (with throttled 120s logging) and clears once playback proceeds with no deferred items.
  - Added startup `_voice_floor` in `_run_windows_voice()` so service startup never replays stale pre-startup unacknowledged alerts.
  - Updated `TaskStore.recent_voice_notifications()` to inspect up to 500 unacknowledged rows within the 10-minute window and filter out disabled voice, `suppressed_quiet_hours`, and already-heard SHA-256 keys (including `updates` arrays and briefing follow-ups) **before** applying `limit`.
  - Added `PersonalService.publish_script_result_notification()` (`kind="script_result"`) reusing the persistent task feed, SSE stream, Windows toast call, quiet-hours suppression, and background Kokoro playback path.
- **Static local script discovery & reviewed runner** ([local_scripts.py](src/igris/tasks/local_scripts.py), [tasks_routes.py](src/igris/server/tasks_routes.py), [web-blocking-list-oneshot.patch](deploy/windows/web-blocking-list-oneshot.patch), [chat-actions.ts](frontend/src/lib/chat-actions.ts), [InputArea.tsx](frontend/src/components/Chat/InputArea.tsx)):
  - Added static read-only inspection of `C:\Users\yashv\Documents\Attachments\Scripts` (`GET /v1/tasks/scripts`, `POST /v1/tasks/scripts/command`, `POST /v1/tasks/scripts/run`) recognizing batch menus, PowerShell menus, embedded PowerShell checkbox UIs, single-action scripts, and explicit `# IGRIS-OPTION:` metadata without running unknown scripts.
  - Separated safe discovery inventory from `DEFAULT_REVIEWED_OPTIONS`. Execution rejects paths outside the configured root, path separators/`..`/colons, reparse points/symlinks, unreviewed options, and hash mismatches; checks the pinned SHA-256 **before** delegating `update_all_apps` to `AppUpdateRunner`; runs longer scripts off the FastAPI event loop via `asyncio.to_thread`; requires `X-Igris-Client` and trusted loopback `Origin` on `POST /v1/tasks/scripts/run`; and routes destructive, installer, elevation, network, or external side-effect options through `ApprovalStore` (`TIER_HIGH`).
  - `match_script_task()` requires affirmative whole-alias command intent and rejects prose, quotes, explanations, negations, and non-read-only questions. Ordinary chat commands such as `"show blocked websites"` and `"list my scripts"` route deterministically without invoking an LLM or requiring the word `"script"`.
  - **Currently reviewed executable options (2 of 5 scripts discovered):**
    - `Multifunction.bat` option 2 (`update_all_apps`, `--igris-winget-update`, delegated to `AppUpdateRunner`).
    - `WEB Blocking.ps1` option 2 (`show_blocked_urls`, `--igris-list-blocked`, read-only "Show blocked URLs"): backed up to `WEB Blocking-backups\WEB Blocking-20261229-135016-549.ps1` and patched to move `Get-BlockedDomains` and `Show-BlockedWebsites` ahead of backup/UAC/menu with an optional `--hosts-file` override for isolated fixture tests. Block/unblock (`option_1`) remains unreviewed and outside automatic execution. Exact unified diff saved at `deploy/windows/web-blocking-list-oneshot.patch`.
    - `Free Space Cleaner.bat`, `Under review.bat`, and `YT Video Downloader.bat` remain discovery-only (`reviewed=False, executable=False`).
  - **Extension path for adding another reviewed script option:** (1) add a fixed noninteractive flag/branch before any interactive menu, backup, or elevation check (leaving interactive behavior unchanged), (2) add a matching `# IGRIS-OPTION: id=<id> | label=<label> | arg=<flag> | side_effect=<safe|installer|destructive|network|external>` header comment, (3) register the script name, option ID, flag, aliases, side-effect class, and exact SHA-256 in `DEFAULT_REVIEWED_OPTIONS` in `src/igris/tasks/local_scripts.py`, and (4) add an isolated synthetic test (no live destructive/network/system mutation) before reloading the service.
- **WhatsApp & Instagram Windows bridge validation (read-only audit + synthetic E2E)**:
  - Built and packed the unsigned sparse MSIX package (`IgrisNotificationBridge.msix` with `AppxManifest.xml`, `Assets/Square44x44Logo.png`, `Assets/StoreLogo.png`, `Assets/Square150x150Logo.png`, `AppxBlockMap.xml`, `[Content_Types].xml`), and embedded the matching Win32 application manifest (`IgrisNotificationBridge.exe.manifest` via `csc /win32manifest`, verified with `mt.exe`: `packageName="Igris.NotificationBridge"`, `publisher="CN=IgrisLocalDev"`, `applicationId="IgrisNotificationBridge"`, matching `AppxManifest.xml`). Running `IgrisNotificationBridge.exe --once` unpackaged correctly exited `3` (`package_identity_required`) and updated `/v1/tasks/notifications/bridge/status` accordingly. Updated `deploy/windows/notification-bridge/README.md` with bundled icons, registration/consent gates, and status/exit-code checks.
  - Read-only Windows check found `5319275A.WhatsAppDesktop` v`2.2649.103.0` (`Status Ok`) and `Facebook.InstagramBeta` v`42.0.23.0` (`Status Ok`), `ConsentStore\userNotificationListener = Allow`, Developer Mode keys absent/disabled, no `Igris.NotificationBridge` AppX registered, `5319275A.WhatsAppDesktop_cv1g1gvanyjgm!App` present under `Notifications\Settings` (`Enabled` unset), `Facebook.InstagramBeta` not yet listed under `Notifications\Settings`, Phone Link entries present for `com.whatsapp` and `com.instagram.android` (not auto-accepted until toast header format is verified), and `Windows.SystemToast.StartupApp Enabled = 0`.
  - No package was installed, no Windows privacy/security setting was changed, no consent was granted, and no real message text or real `hosts` entries were read or stored.
- **Verification & live service state**:
  - Passed `py_compile`, 64/64 `unittest` tests (`test_background_voice_and_scripts.py`, `test_new_igris_features.py`, `test_telegram_account.py`, `test_personalization.py`, `test_personal_tasks_and_briefings.py`), including the 25-notification burst regression, mixed activity+briefing `last_voice_wait_reason` check, `WEB Blocking.ps1` fixture `--hosts-file` subprocess test, pinned-hash check before delegation, and authenticated synthetic WhatsApp/Instagram ingest-to-voice tests.
  - Passed 9/9 test cases (6 test functions) in `tests/tasks/test_activity_watches.py` via a minimal `pytest` shim (`pytest` is not installed in `.venv`).
  - Passed 38/38 Vitest files (214/214 tests), `npx tsc --noEmit`, `vite build --outDir .igris-web`, PowerShell AST parse check (`PS_PARSE_ERRORS=0`), and exact `difflib` text match for `deploy/windows/web-blocking-list-oneshot.patch`.
  - Earlier isolated Kokoro + `winsound` smoke test synthesized `"Igris voice check."` (1.60s 24 kHz mono WAV) and completed playback cleanly.
  - Reloaded the idle `igris serve` API cleanly via detached WMI launch (`PID 33812`, replacing `PID 23800`, verified still alive after shell exit): `/health` returns `ok`, OpenAPI publishes 26 `/v1/tasks/*` routes (including `/v1/tasks/scripts`, `/v1/tasks/scripts/command`, `/v1/tasks/scripts/run`), `/v1/tasks/scripts` returns 5 discovered scripts (2 reviewed executable options), `POST /v1/tasks/scripts/command` (`"list my scripts"`) returns `handled=true`, and `/v1/tasks/notifications/bridge/status` reports `state="package_identity_required"`, `delivery_supported=false`. `vite preview` serves the rebuilt `.igris-web` bundle on `127.0.0.1:5173`.
- **Remaining gates / limitations**:
  - Real WhatsApp/Instagram alerts require signing (or Developer Mode), registering the sparse MSIX package, confirming one-time `userNotificationListener` consent, ensuring `Facebook.InstagramBeta` emits desktop notifications, and verifying one real inbound message per app.
  - Windows toast banners are suppressed while `Windows.SystemToast.StartupApp` remains `Enabled = 0`.
  - `pytest` and `ruff` are not installed in `.venv`. Live audible verification of background Telegram speech and real-world `WEB Blocking.ps1 --igris-list-blocked` execution against the user's hosts file were intentionally left to Yashvant. The Notion engineering manual is maintained separately by Codex.

## 11. Modular `functions/` Package, Rust Policy Bridge, Detached Jobs & Native Toast Identity (2026-12-29)

- **Root cause of `"list my scripts"` -> `"I only manage reminders"` in normal chat**:
  - `src/igris/server/static` held an outdated bundle (`index-l7LdfmK2.js`, 2026-12-28 01:21 AM) lacking `/v1/tasks/scripts/command`, and Chrome (`PID 9324`, started 13:33:54) held the previous Workbox precached service worker from before `.igris-web` was rebuilt at 13:52:02.
  - Requests therefore hit `POST /v1/chat/completions` directly (confirmed in `server.log`), which had no deterministic script/file interception and forwarded `"list my scripts"` to the local LLM whose system prompt mentions `task_manage` reminders.
  - Fixed at both layers:
    1. `frontend/vite.config.ts` enables `skipWaiting: true`, `clientsClaim: true`, and `cleanupOutdatedCaches: true`; `frontend/src/main.tsx` calls `reg.update()` and reloads once on `controllerchange`. Both `frontend/.igris-web` and `src/igris/server/static` are rebuilt to `index-IQtSI7_U.js`.
    2. `frontend/src/components/Chat/InputArea.tsx` routes direct script/procedure/dry-run/job/exact-path-file commands whenever `actionMode !== 'windows'` and surfaces HTTP errors honestly rather than falling through to the LLM.
    3. `src/igris/server/routes.py` (`POST /v1/chat/completions`, both streaming SSE and non-streaming JSON) now runs `igris.functions.command_router.handle_direct_command()` before invoking the LLM or server agent, guaranteeing stale tabs or direct API callers never receive a false `"I only manage reminders"` reply.
- **Compiled Rust component (`igris_rust`)**:
  - Added [script_policy.rs](rust/crates/igris-security/src/script_policy.rs) (exported from [igris-security/src/lib.rs](rust/crates/igris-security/src/lib.rs) and exposed via PyO3 in [igris-python/src/lib.rs](rust/crates/igris-python/src/lib.rs)) providing `validate_script_filename`, `validate_script_entrypoint_arg`, `validate_script_param_value`, `sha256_bytes_hex`, and `classify_igris_command`.
  - Built release wheel with `maturin build --release` and installed into `.venv` (`igris_rust-0.1.0-cp312-cp312-win_amd64.whl`). `rust_backend_active()` returns `True` in runtime and tests.
- **Functional units index (`src/igris/functions/`)**:

  | Functional unit | File | Primary entry points |
  |---|---|---|
  | Index | [\_\_init\_\_.py](src/igris/functions/__init__.py) | `FUNCTION_UNITS` and re-exports |
  | Rust policy bridge | [rust_bridge.py](src/igris/functions/rust_bridge.py) | `validate_script_filename`, `validate_script_entrypoint_arg`, `validate_script_param_value`, `sha256_bytes_hex`, `is_sensitive_path`, `classify_igris_command`, `rust_backend_active` |
  | Editable script procedures | [script_procedures.py](src/igris/functions/script_procedures.py) | `ScriptProcedure`, `ScriptProcedureStore` (`~/.igris/script_procedures.json`), `validate_procedure_payload` |
  | Exact file operations | [file_operations.py](src/igris/functions/file_operations.py) | `create_file_exact` (no overwrite, readback verified), `edit_file_exact` (preserves encoding/BOM/EOL, readback verified), `parse_direct_file_command` |
  | Harmless dry runs | [dry_run.py](src/igris/functions/dry_run.py) | `dry_run_app_updates` (temp copy + fake `winget.cmd`, never touches real apps), `dry_run_procedure` (supports fixture `--hosts-file`) |
  | Detached job runner | [job_runner.py](src/igris/functions/job_runner.py) | `JobManager` (`~/.igris/jobs.db`), `TERMINAL_STATUSES` |
  | Native Windows toasts | [windows_toast.py](src/igris/functions/windows_toast.py) | `IGRIS_AUMID` (`Igris.Desktop`), `ensure_desktop_app_identity`, `query_user_notification_state`, `send_native_toast`, `clear_toast_dedup_cache` |
  | Direct command router | [command_router.py](src/igris/functions/command_router.py) | `handle_direct_command`, `format_inventory_reply`, `format_procedures_reply`, `format_jobs_reply` |

- **New API routes** ([tasks_routes.py](src/igris/server/tasks_routes.py)):
  - `GET/POST /v1/tasks/scripts/procedures`, `DELETE /v1/tasks/scripts/procedures/{procedure_id}`
  - `POST /v1/tasks/scripts/dry-run` (plus `?dry_run=true` on `POST /v1/tasks/app-updates/run` and `dry_run: true` on `POST /v1/tasks/scripts/run`)
  - `GET /v1/tasks/jobs`, `GET /v1/tasks/jobs/{job_id}`, `POST /v1/tasks/jobs/{job_id}/cancel`
  - `POST /v1/tasks/files/create`, `POST /v1/tasks/files/edit`
  - `GET /v1/tasks/scripts` now includes `procedures`, `rust_backend_active`, `recent_jobs`, and `store_path`.
  - [PersonalNotifications.tsx](frontend/src/components/PersonalNotifications.tsx) displays a **Background Jobs** section subscribed to `job_updated` SSE events with Cancel buttons for `queued`/`running` jobs.
- **Detached job lifecycle & boundaries**:
  - Accepted script, dry-run, and file jobs run on backend threads inside `JobManager` (`~/.igris/jobs.db`, WAL), completely independent of browser tab/SSE disconnects.
  - On startup recovery (`recover_on_startup()`), any job left `queued` or `running` is marked `interrupted_uncertain` — uncertain side effects are never auto-retried. Explicit cancellation stops waiting jobs cleanly and records `cancelled`.
  - Ordinary LLM chat streams still run inside the HTTP request coroutine; explicit interactive desktop UI control remains focus-dependent. Voice rendering, prefetch, stop/resume, and 1 PM / 9 PM IST briefings are unchanged.
- **Native Windows toast identity & startup recovery**:
  - Replaced disabled `Windows.SystemToast.StartupApp` (`DisabledForApplication`) with Igris's own per-user desktop AppUserModelId `Igris.Desktop` (display metadata only under `HKCU\Software\Classes\AppUserModelId\Igris.Desktop` — zero changes to Windows notification permissions, Focus Assist, DND, or privacy settings).
  - Honors DND/Focus Assist/presentation mode via `shell32.SHQueryUserNotificationState` (`QUNS_RUNNING_D3D_FULL_SCREEN`, `QUNS_PRESENTATION_MODE`, `QUNS_QUIET_TIME`), handles PowerShell WinRT null `.Setting` safely, deduplicates popups per key, and records honest outcomes (`delivered_native`, `suppressed_dnd`, `suppressed_duplicate`, `blocked_by_windows_setting`, `timeout`, `error`).
  - Verified live: first call returned `status='delivered_native'`, `setting='Enabled'`, `quns='QUNS_ACCEPTS_NOTIFICATIONS'`, `aumid='Igris.Desktop'`; duplicate returned `status='suppressed_duplicate'`.
  - Updated [igris-startup.ps1](deploy/windows/igris-startup.ps1) to wait briefly for `/health` before reporting a launcher exit-code failure so boot recovery doesn't emit false failures while `igris.exe start` is finishing initialization; `Igris` scheduled task remains `Ready` with `-WindowStyle Hidden` and `127.0.0.1` loopback binding.
- **Verification & limitations**:
  - Passed 4/4 Rust `script_policy` unit tests (`cargo test -p igris-security script_policy`), release wheel build (`maturin build --release`), `py_compile`, 72/72 `unittest` tests (`test_functions_and_jobs.py`, `test_background_voice_and_scripts.py`, `test_new_igris_features.py`, `test_telegram_account.py`, `test_personalization.py`, `test_personal_tasks_and_briefings.py`), 9/9 `test_activity_watches.py` cases via `pytest` shim, 38/38 Vitest files (214/214 tests), `npx tsc --noEmit`, both web builds (`index-IQtSI7_U.js`), and `igris-startup.ps1` parse check (`STARTUP_PS_ERRORS=0`).
  - Live Chrome PWA reload/tab behavior depends on the existing tab refreshing once to pick up the new `skipWaiting` service worker; meanwhile server-side `/v1/chat/completions` interception prevents wrong reminder-only replies even before tab refresh. Real `Multifunction.bat` bulk upgrades and real `hosts` edits were intentionally never executed.
  - Note: Live API reloaded cleanly via detached WMI launch (`PID 34264`, started `14:28:53`, after `dry_run.py` mtime `14:25:28`; replacing `PID 10932`, verified alive after shell exit with no extra toast banners emitted). Both `http://127.0.0.1:5173/` and `http://127.0.0.1:8000/` serve `index-mqQQ5sQA.js`. Proxied live checks confirmed `rust_backend_active=true`, 5 scripts, 2 verified procedures, missing `procedure_id` dry-run rejected (`status="unreviewed_recipe"`, `ok=false`), `"list my scripts"` returns 903 chars (no reminder error), and prior detached dry-run job `c16371403f054593` (`status="dry_run_completed"`, `path_isolated_to_system32=true`, `modified_real_apps=false`, `silent_flag_verified=true`, `notification_id="c59bc3666cab"`) persisted cleanly. Mock check confirmed reassigned hashes cannot launch either dry-run subprocess (`SUBPROCESS_CALLS=0`).
  - Pre-deploy hardening: [job_runner.py](src/igris/functions/job_runner.py) now treats `ok: false`, `dry_run_failed`, and any unknown/non-success status as `failed` (never defaulting unknown statuses to `completed`); [dry_run.py](src/igris/functions/dry_run.py) requires a 64-hex reviewed SHA-256, writes the exact verified `raw` bytes (no second read/TOCTOU), restricts child `PATH` strictly to the fake WinGet temp dir + `System32`, **pins subprocess dry-run fixtures strictly to the built-in reviewed hashes** (`MULTIFUNCTION_SHA256` for `Multifunction.bat` and `WEB_BLOCKING_SHA256` for `WEB Blocking.ps1`, so reassigned hashes cannot launch either subprocess), and requires fake WinGet to receive both `source update` and `upgrade --all` with `--silent` for `dry_run_completed` (already committed inside `e7d6bbe6`); [command_router.py](src/igris/functions/command_router.py) and [tasks_routes.py](src/igris/server/tasks_routes.py) reject absent/disabled reviewed recipes instead of bypassing hashes (and `tasks_routes.py` imports `Path`); [file_operations.py](src/igris/functions/file_operations.py), [script_policy.rs](rust/crates/igris-security/src/script_policy.rs), and [chat-actions.ts](frontend/src/lib/chat-actions.ts) accept empty file creation (`create [empty] file "<abs>"`). Rebuilt/installed `igris_rust` wheel (`4/4` Rust tests, `10/10` `test_functions_and_jobs.py` tests, `38/38` Vitest files / `214/214` tests, `tsc` + both Vite builds exit `0`).
  - Live evidence:
    - Browser verification at `http://127.0.0.1:5173/` loaded `Igris` (`System · Online`, `qwen3.5:4b`, `Auto Switch`), sent `"list my scripts"`, rendered all 5 discovered scripts with zero `"only manage reminders"` error, zero console errors, zero HTTP 4xx/5xx, and showed dry-run completion receipts inside **Tasks & Briefings** (scrolled below `Remaining Tasks` / `Background Jobs`).
    - Earlier Vite `EADDRINUSE 127.0.0.1:8000` errors were traced to `7,896` `TIME_WAIT` sockets on port `8000` (`11,872` total TCP sockets) during heavy background polling; zero new `frontend.err.log` lines occurred during our live check (`7401` -> `7401`).
    - `Windows.UI.Notifications.ToastNotificationManager.History.GetHistory('Igris.Desktop')` confirmed **8** real native Windows toast entries (including both dry-run completions and the identity checks).
    - `deploy\windows\igris-startup.ps1 install -RegisterOnly -OpenBrowser` succeeded idempotently (`IGRIS_TASK_COUNT=1`, `Igris` `Ready`, `Igris-OpenJarvis` `Disabled`, `STARTUP_SHORTCUT=False`).
    - `Igris` scheduled task `LastTaskResult` was `3221225786` (`0xC000013A`, terminated) from the earlier boot session; persistence across the next sign-in awaits reboot observation. Remote `igris/Test` remains diverged (both histories preserved, no force-push). Codex handles the Notion engineering manual.

## 12. Reliability, Latency, App Catalog & Loop Fixes (2026-12-29)

- **Evidenced root causes & fixes**:
  - **System panel infinite fetch loop & ephemeral-port exhaustion** ([SystemPanel.tsx](frontend/src/components/Chat/SystemPanel.tsx), [SystemPanel.test.tsx](frontend/src/components/Chat/SystemPanel.test.tsx)): `useEffect(..., [isStreaming, savings, fetchData])` combined with `setSavings(savingsRes.value)` when `fetched.total_tokens >= current.total_tokens` replaced the Zustand object on every unchanged poll and immediately re-triggered 4 HTTP requests (`/v1/telemetry/energy`, `/v1/telemetry/stats`, `/v1/savings`, `/v1/managed-agents`). Measured **15,429 `TIME_WAIT` sockets** on port `8000` (with `server.log` at ~987 MB; 3,772 of 3,797 tail requests were those 4 endpoints). Added `shouldUpdateSavings()` (updates only on first load or strict token/call increase), removed `savings` from the effect dependencies, added an in-flight guard, paused polling while `document.hidden`, and increased the poll interval from 2s to 5s. Rebuilt both `src/igris/server/static` and `frontend/.igris-web` (`index-COUTWve7.js`).
  - **Fast Win32 `list_windows` & Windows app catalog fallback** ([windows_desktop.py](src/igris/tools/windows_desktop.py)): Baseline `WindowsDesktopTool(action="list_windows")` took **9,631.9 ms** because every call spawned PowerShell, loaded UI Automation assemblies, compiled C# (`Add-Type -TypeDefinition`), and walked cross-process UIA elements. Added pure-Python Win32 `EnumWindows` with `DWMWA_CLOAKED`, zero-area, and `WS_EX_TOOLWINDOW` filtering (preserving `"Taskbar"` and falling back to PowerShell UIA if Win32 returns `None`/empty), cutting `list_windows` to **0.84–1.17 ms** (~8,000–11,000× faster). Also moved `list_windows` ahead of C# compilation on the PowerShell fallback path, added `Shell.Application NameSpace('shell:AppsFolder')` fallback when `Get-StartApps` throws or returns zero entries (still returning `app_catalog_unavailable` if both fail), skipped the ~1,471 ms recursive `.lnk` scan when Start/AppsFolder already finds a Rank 1/2 match, quoted `$request.file` values containing spaces, and matched `ApplicationFrameHost` titles against aliases (`calc` -> `Calculator`, `msstore` -> `Microsoft Store`).
  - **Detached job cancel race** ([job_runner.py](src/igris/functions/job_runner.py)): Verified a race where `cancel_job()` wrote `cancelled`, then the finishing worker thread emitted a duplicate `cancelled` `job_updated` event and still fired `notify_fn` (and could overwrite `cancelled` with `failed` if the worker raised). Added terminal DB status checks (`_already_cancelled()`) before worker notifications and terminal updates, and made `submit_job()` raise `RuntimeError` after `close()`.
  - **Direct command router redundant scanning** ([command_router.py](src/igris/functions/command_router.py)): Skipped `discover_scripts()` and unnecessary `ScriptProcedureStore` reads for `list_procedures`, `job_list`, `job_status`, `job_cancel`, `dry_run_app_updates`, `file_create`, `file_edit`, and non-script normal chat turns (checking reviewed aliases in memory and scanning disk only for `list_scripts` or explicit unreviewed command verbs).
  - **Isolated `/v1/savings` DB resolution & desktop follow-up scoping** ([routes.py](src/igris/server/routes.py), [agent_manager_routes.py](src/igris/server/agent_manager_routes.py)): Updated `/v1/savings` to honor `config.telemetry.db_path` / `get_config_dir()` instead of import-time `DEFAULT_CONFIG_DIR`, preventing isolated `IGRIS_HOME` instances from reading user telemetry. Added `paint`, `obsidian`, `chatgpt`, `claude`, `slack`, `whatsapp`, `telegram`, `snipping tool`, `task manager`, and `settings` to `_is_desktop_followup()`'s standalone-app list so commands like `"also open Paint"` do not inherit stale browser history (preserving existing uncommitted `apply_patch`/`file_edit` diffs in `agent_manager_routes.py`).
- **Windows app catalog investigation & safe live verification**:
  - In this Windows session, `Get-StartApps` returned **185 entries in 837.5 ms** and `Shell.Application NameSpace('shell:AppsFolder')` returned **185 entries in 572.2 ms** (including `Calculator`, `Notepad`, `Paint`, `ChatGPT` -> `OpenAI.Codex_2p2nqsd0c76g0!App`, `Google Chrome`, `Microsoft Edge`). The previously documented empty catalog did not reproduce outside the restricted Codex session.
  - Ran an **isolated** updated service instance (`IGRIS_HOME` temp directory, ephemeral loopback port, never disrupting live API `PID 34264` or its active `Multifunction.bat --igris-winget-update` / `winget.exe` `PID 39632` job): `/v1/savings` returned `total_tokens=0, total_calls=0`, direct exact-path file creation job completed with verified contents, warm `qwen3.5:4b` math returned `'42'` in **538.8 ms** (HTTP end-to-end), `open_app(application="calculator", check_installed=True)` cold-launched via the Windows app catalog and verified visible window `"Calculator"` (**13,178.8 ms** including cold launch/idle settle), multi-step UIA sequence (`Clear` -> `Seven` -> `Multiply by` -> `Nine` -> `Equals` -> `inspect`) observed `CalculatorResults = "Display is 63"`, and a live managed-agent SSE run (`POST /v1/managed-agents/{id}/messages`, warm `qwen3.5:4b`, **40,654.3 ms**) executed `list_windows` -> `open_app("calculator")` -> `inspect(window="Calculator")` and honestly reported the observed `"Display is 0"` on that freshly opened window. Closed the test `CalculatorApp` process afterwards.
- **Verification & benchmarks**:
  - **Python tests**: `93/93` `unittest` passed (`14.511s`, including 4 new regression tests in [test_functions_and_jobs.py](tests/tasks/test_functions_and_jobs.py), [test_windows_desktop_actions.py](tests/tools/test_windows_desktop_actions.py), and [test_desktop_orchestration.py](tests/server/test_desktop_orchestration.py)), plus `5/5` [test_task_router.py](tests/learning/test_task_router.py), `9/9` [test_activity_watches.py](tests/tasks/test_activity_watches.py) (pytest shim), and `6/6` [test_managed_agent_resolved_tools.py](tests/server/test_managed_agent_resolved_tools.py) (pytest shim).
  - **Frontend tests & builds**: `38/38` Vitest files (`215/215` tests, `+1` `shouldUpdateSavings` regression test), `npx tsc --noEmit` exit `0`, static and `.igris-web` Vite builds exit `0` (`index-COUTWve7.js`).
  - **Route & model timings (before -> after)**: `list_windows` `9,631.9 ms -> 0.84–1.17 ms`; `http_local_list_jobs` avg `5.79 ms -> 2.63 ms`; `http_local_normal_chat` avg `6.29 ms -> 4.21 ms`; `http_local_auto_coding` avg `6.89 ms -> 5.26 ms` (after-run overlapped briefly with test execution; baseline `warm_qwen_code` `508.1 ms`, `warm_qwen_ok` `199.8 ms`, `warm_qwen_math` `1,798.6 ms`, `ollama_api_tags` avg `25.59 ms`).
  - **Recall/resume probes (synthetic)**: `JobManager` restart recovery transitioned `queued`/`running` jobs to `interrupted_uncertain` with `second_recover=0`; `TaskStore` persisted due-reminder claim, activity event dedup, and heard-fingerprint dedup across reopen; `SessionStore` retained capped last 20 turns across reopen and ignored missing-row appends.
- **Unverified / remaining limitations**:
  - Live API (`PID 34264`) was intentionally **not** restarted because `Multifunction.bat --igris-winget-update` (`PID 30428` / `winget.exe` `PID 39632`) remained active; the updated backend routes/tools take effect on the live port `8000` instance after that job finishes and the service restarts. Existing browser tabs must reload once to pick up the rebuilt `SystemPanel.tsx` bundle (`index-COUTWve7.js`) and halt the fetch loop.
  - `pytest` and `ruff` are not installed in `.venv`; `tests/security/test_file_policy.py` was skipped (requires parameterized pytest fixtures).
  - Warm-model reuse check kept `task_router.py` unchanged: `coding` currently selects `hermes3:8b` (`4.66 GB`) over warm `qwen3.5:4b` (`3.27 GB` VRAM), while `nvidia-smi` showed only `1,528 MiB` free of `8,188 MiB`. `hermes3:8b` was not cold-loaded so the user's warm `qwen3.5:4b` session was not evicted; switching heuristics remain unverified against `hermes3:8b` coding accuracy.
  - `~/.igris/server.log` (~987 MB) was left untouched per data-preservation rules. No commit or push was performed per user instructions.

## 13. App-Update, Website-Blocker & General Script Routing Workflows (2026-12-29)

- **Evidenced intent-routing failures reproduced across 34 synthetic prompts**:
  - `"upgrade all my apps"` matched Rust `app_updates` and `is_app_update_request()` but returned `handled=False` in `handle_direct_command()` (missing alias and no explicit `app_updates` branch).
  - `"run Multifunction.bat option 2"` hit the unreviewed menu row (`status="unreviewed"`) instead of `update_all_apps`.
  - Natural phrasings (`"update installed apps"`, `"update my installed apps"`, `"update all software"`, `"update all programs"`, `"update all windows apps"`, `"update microsoft store apps"`, `"check for app updates"`, `"update apps"`, `"update everything on my laptop"`, `"use Multifunction.bat to update apps"`) fell through to the LLM.
  - All website-blocking prompts (`"block this website"`, `"block youtube.com"`, `"block https://example.com"`, `"unblock youtube.com"`, `"use WebBlocker.ps1 to block example.com"`) were unhandled, and `task_router.py` misrouted URL/domain prompts to **`browser`**.
  - Script-discovery prompts (`"find a script to block websites"`, `"which script updates my apps"`) and `"download this youtube video https://..."` were unhandled (with the video URL misrouted to `browser`).
- **Implemented workflows & fixes**:
  - **Approval-gated website blocker ([web_blocker.py](src/igris/functions/web_blocker.py), exported from [\_\_init\_\_.py](src/igris/functions/__init__.py))**: Read-only inspection of `C:\Users\yashv\Documents\Attachments\Scripts\WEB Blocking.ps1` (left unmodified on disk to keep its reviewed SHA-256 intact; no separate `WebBlocker.ps1` exists in the Scripts folder). Uses explicit idempotent `block`/`unblock` (never toggles blindly), exact `# Web Handler by IGRIS: <domain>` marker compatibility with `WEB Blocking.ps1` option 2 (and removes legacy `# CodexSiteBlocker:` entries on unblock), strict domain validation (rejects `localhost`, IPs, single-label names, `.local`/`.internal`, and Igris hostnames), clarification asking for **site and scope** when unspecified (`"block this website"`), honest `unsupported_scope` reporting for browser-only requests, `TIER_HIGH` action-time `ApprovalStore` gating bound to `(action, domain, hosts_file)`, atomic backup + readback verification, honest `elevation_required` reporting (never silently triggers UAC), and injectable `hosts_path`/`backup_dir`/`is_admin_fn`/`dns_flush_fn` for isolated tests. Added `GET /v1/tasks/web-blocker/status` and `POST /v1/tasks/web-blocker/apply` in [tasks_routes.py](src/igris/server/tasks_routes.py).
  - **Scoped app-update workflows ([app_updates.py](src/igris/tasks/app_updates.py), [command_router.py](src/igris/functions/command_router.py), [tasks_routes.py](src/igris/server/tasks_routes.py))**: Added `parse_app_update_intent()` (`"check"`, `"msstore"`, `"all"`), `APP_UPDATE_SCOPE_SUMMARY`, read-only `check_app_updates()` (`winget upgrade`, no `--all`/install flags), and Store-scoped `run_msstore_app_updates()` (`winget upgrade --all --source msstore --silent`, never running overly broad `--all` when Store-only was requested). Fixed `app_updates` handling in `command_router.py` so absent/disabled/changed recipes always fail honestly instead of falling through to an LLM, added `JobManager` tracking when injected/applicable, and appended exact scope to `POST /v1/tasks/app-updates/run` responses.
  - **General script discovery & routing ([local_scripts.py](src/igris/tasks/local_scripts.py), [task_router.py](src/igris/learning/routing/task_router.py), [chat-actions.ts](frontend/src/lib/chat-actions.ts))**: Added `update_all_apps` phrasing aliases (including `"upgrade all my apps"` and `"multifunction.bat option 2"`), read-only `find_matching_scripts()`, YouTube-video-download unreviewed matching (`YT Video Downloader.bat` without executing), `isWebBlockCommand()` in `chat-actions.ts`, broadened `isAppUpdateRequest()` / `isLocalScriptCommand()` (still rejecting questions, negations, quotes, and keeping `"update me about Gmail"` routed to Tasks & Reminders), and prevented `block`/`unblock` and `download ... youtube video` from routing to `browser`. Note: an accidental unmocked probe run briefly launched read-only `winget.exe upgrade --accept-source-agreements --disable-interactivity` (`PID 23200`, no `--all`, no app modified); it was terminated immediately and all probes were re-run with 100% mocks. Earlier live `winget.exe` (`PID 39632`) had exited on its own.
- **Verification**:
  - **Python `unittest`**: `100/100` passed in `7.751s` (including new [test_update_and_blocker_workflows.py](tests/tasks/test_update_and_blocker_workflows.py) covering phrasing variants, scoped mocked `check_app_updates`/`run_msstore_app_updates`, disabled-recipe honesty, `web_blocker` approval/domain/elevation/idempotency/backup/unblock/readback on temp fixtures, script discovery, browser-misroute prevention, and FastAPI 403/LLM-bypass checks).
  - **Isolated 34-prompt intent matrix**: `34/34` routed accurately with 100% mocks (`13/13` app-update phrasings handled, `10/10` website-blocking phrasings handled, `7/7` script-discovery/unreviewed phrasings handled, `4/4` negated/quoted/how-to/explanation prompts left unhandled).
  - **Frontend**: `38/38` Vitest files (`215/215` tests) passed in `2.72s`, `npx tsc --noEmit` exit `0` (fixed matching regex grouping bug in both `app_updates.py` and `chat-actions.ts` where `"update installed apps"` initially failed because `installed` sat inside `(?:all ...)?`). Both web bundles rebuilt (`BUILD_STATIC=0`, `BUILD_WEB=0`).
- **Remaining limitations / unverified**:
  - Live API `PID 34264` was intentionally not restarted; reload the service and refresh existing browser tabs to activate the updated workflows and rebuilt web bundle.
  - Real `drivers\etc\hosts` writes, DNS cache flushes, real Microsoft Store/WinGet upgrades, and unreviewed scripts (`Free Space Cleaner.bat`, `YT Video Downloader.bat`, `Under review.bat`) were intentionally never executed. Live `WEB Blocking.ps1` edits were avoided so its reviewed SHA-256 remains unchanged.
  - Compiled `igris_rust` wheel was not rebuilt (Python-side routing in `command_router.py` handles the expanded intents cleanly while keeping `rust_backend_active() == True` and Rust's negation/quote checks intact). No commit or push was performed per user instructions.

## 14. Approval-Boundary Audit, Hard-Stubbed Verification & Safe Live Reload (2026-12-29)

- **Audit hardening & demonstrated bugs fixed**:
  - **Atomic single-use non-expired approval claims** ([approval_store.py](src/igris/tools/approval_store.py)): Added `claim_approved_action(action_id, *, action_type, permission_key)` executing an atomic conditional SQLite `UPDATE` (`status='executed' WHERE id=? AND status='approved' AND action_type=? AND permission_key=? AND expires_at > ?`), closing concurrent TOCTOU replay and missing `expires_at` enforcement.
  - **Web-blocker approval binding, pre-flight ordering & UTF-8 safety** ([web_blocker.py](src/igris/functions/web_blocker.py)): Bound resolved `hosts_path` into `_web_block_permission_key()`, cross-checked non-empty payload fields (`action`, `domain`, `scope`, `hosts_path`), added symlink/reparse checks on `hosts_path` and `backup_dir`, checked `status`, `action_type`, `permission_key`, and `expires_at` **before** `hosts_missing`/`elevation_required` (so denied/expired approvals always return `approval_denied` even when non-elevated, while valid non-expired approvals are never burned by pre-flight failures), switched mutation consumption to `claim_approved_action()`, defaulted fixture `backup_dir` to `target_hosts.parent / "hosts-backups"` instead of the real Scripts folder, and preserved UTF-8 bytes in `_atomic_write_hosts_with_backup()`.
  - **Local script replay & expiry protection** ([local_scripts.py](src/igris/tasks/local_scripts.py)): Switched `LocalScriptRunner.run()` approval consumption to `store.claim_approved_action()`.
  - **App-update scope, lock sharing, pinned SHA-256 & tightened parsing** ([app_updates.py](src/igris/tasks/app_updates.py), [command_router.py](src/igris/functions/command_router.py), [tasks_routes.py](src/igris/server/tasks_routes.py), [chat-actions.ts](frontend/src/lib/chat-actions.ts)): Removed bare `"update all"` / `"upgrade everything"` matches and required polite `can/could/would you ...?` for trailing `?` questions; removed the stale compiled-Rust `intent == "app_updates"` fallback in `command_router.py` (caught during live verification when `"update all apps?"` routed to `app_updates_all` before reloading the fix); added `_EXEC_LOCK` + `app_updates.lock` + `_LAST_RESULT` tracking to `run_msstore_app_updates()`; added `expected_sha256` to `AppUpdateRunner` and enforced `MULTIFUNCTION_SHA256` in `run_default_app_updates()`; enforced `script_name == "Multifunction.bat"` and `MULTIFUNCTION_SHA256` in `command_router.py` and `POST /v1/tasks/app-updates/run` even when `app_update_run_fn` is injected; and required `p.enabled` on `POST /v1/tasks/scripts/run` with `dry_run=True`.
- **Hard-stubbed adversarial tests & frontend rebuild**:
  - Added [test_approval_and_boundary_audit.py](tests/tasks/test_approval_and_boundary_audit.py) hard-stubbing `subprocess.Popen`, `subprocess.run`, `os.system`, and `os.startfile` to raise `AssertionError` (preventing any unmocked `winget` escape). Fixed two fixture assertions (`write_bytes`/`read_bytes` avoiding Windows `\r\r\n` newline translation; traversal/absolute paths asserting `unsafe_path` and bare unreviewed names asserting `unsafe_path` or `unreviewed`), added an expired-approval check for `local_script_run`, and added `handle_direct_command()` assertions for every rejected app-update phrase.
  - **Results**: **104/104** Python `unittest` tests passed (`8.514s`), followed by **31/31** affected tests (`2.097s`) after removing the Rust `app_updates` fallback; `py_compile` exit `0`; **38/38** Vitest files (**215/215** tests, `4.58s`), `npx tsc --noEmit` exit `0`, and both web bundles rebuilt (`index-Dvma_cmF.js` in `src/igris/server/static` and `frontend/.igris-web`).
- **Safe live API restart & non-mutating verification**:
  - Confirmed idle state beforehand (all 4 managed agents `idle`, only 2 old `dry_run_completed` jobs, `app-updates/status` `timed_out`, no `winget.exe`/`Calculator`, `TIME_WAIT` on port `8000` at 29).
  - Replaced only the Igris API (`PID 14900` / `34264`) without disturbing VoiceStudio (`PID 38592`, `27128`, `36160` on `127.0.0.1:3900`, `14180` on `::1:3901`), Ollama (`30488`), the web preview (`1792`), or the voice hotkey (`3544`). Note: invoking `igris.exe start` inside a transient command shell caused the spawned child (`26160` / `22504`) to terminate with the shell's job object; launched detached via WMI `Win32_Process.Create` (`ShowWindow=0`) with scratch stdout/stderr capture (`cmd.exe` `40000` -> `41636` -> `36068`), healthy in ~15s (`GET /health` -> `{"status":"ok"}`). (An intermediate WMI launch `27132`/`33808` became healthy at ~80s just as it was replaced for log capture.)
  - Verified live non-mutating behavior on `PID 36068`: both `http://127.0.0.1:8000/` and `http://127.0.0.1:5173/` serve `assets/index-Dvma_cmF.js`; OpenAPI exposes all `/v1/tasks/web-blocker/*`, `/v1/tasks/app-updates/*`, and `/v1/tasks/scripts/*` routes; `GET /v1/tasks/web-blocker/status` reports `scope="hosts_file"` and `WEB Blocking.ps1`; `POST /v1/tasks/scripts/command` returns `needs_clarification` for `"block this website"`, `script_matches` for `"find a script to block websites"` and `"which script updates my apps"`, `handled=False` for `"update all apps?"`, `"update all"`, `"upgrade everything"`, and `"don't update all apps"`, and `job_list`/`list_procedures` cleanly; `POST /v1/chat/completions` intercepts `"block this website"` and `"find a script to block websites"` without calling the LLM; `Origin: https://evil.example` returns HTTP `403` on both `/v1/tasks/web-blocker/apply` and `/v1/tasks/app-updates/run`; zero `winget.exe` or `Calculator` processes launched.
- **Rollback & remaining unverified items**:
  - **Rollback**: Stop only the detached API PIDs (`36068`, `41636`, `40000`), revert only this task's targeted hunks (never overwriting pre-existing uncommitted work or `questions_and_answers.md`), rebuild `frontend` if reverting `chat-actions.ts` / `SystemPanel.tsx`, and relaunch via detached WMI (`.\.venv\Scripts\python.exe -m igris.cli serve --host 127.0.0.1 --port 8000 --engine ollama --agent orchestrator`).
  - **Still unverified / untouched**: `tests/security/test_file_policy.py` skipped (no `pytest` in `.venv`), `ruff` not installed, `igris_rust` wheel not rebuilt (`script_policy.rs` still accepts trailing `?` on `app_updates`, bypassed safely by Python `command_router.py`), `hermes3:8b` cold-load/coding accuracy unverified (avoided evicting warm `qwen3.5:4b`), real `hosts`/DNS/WinGet/Store/unreviewed scripts unexecuted by policy, existing browser tabs must refresh once to load `index-Dvma_cmF.js` (and fully halt any lingering `SystemPanel` fetch loop), and `~\.igris\server.log` (~1.01 GB) was left untouched. No commit or push was performed per user instructions.

## 15. Local VoiceStudio TTS Integration ("My Voice") — Mock-Verified Only (2026-12-29)

- **Read-only inspection of VoiceStudio** (`C:\Users\yashv\Documents\Repos\VoiceStudio`, unmodified; currently stopped on port `3900`):
  - Local OpenAI-compatible audio endpoints: `GET /health` (`status == "ok"` when ready, `503` while starting), `GET /v1/audio/voices` (lists saved profiles with `id`, `voice_id`, `name`, `type="profile"`, `language`, `addressable_by_name`), and `POST /v1/audio/speech` (`model="tts-1"` maps to active local engine, `voice` accepts exact profile ID or unique case-insensitive name, `response_format="wav"` returns WAV without requiring `ffmpeg`, loopback requests pass `require_consumer` without an API key).
  - Read-only SQLite metadata inspection of `%APPDATA%\OmniVoice\omnivoice.db` confirmed saved clone profile `name="My Voice"`, `id="<profile-id>"`, `ref_audio_path="<profile-id>.webm"` (`203,677` bytes), `language="Auto"`, `is_demo=0`, `has_ref_text=True` (no reference transcript text read or stored).
- **Minimal Igris integration (no audio generation started; live `~/.igris/config.toml` left on `kokoro` / `bm_george`)**:
  - **New loopback-only backend** ([voicestudio_tts.py](src/igris/speech/voicestudio_tts.py), registered in [\_\_init\_\_.py](src/igris/speech/__init__.py)): `VoiceStudioTTSBackend` (`backend_id="voicestudio"`) strictly validates loopback origins (`127.0.0.1`, `localhost`, `::1`; no credentials, path prefix, query/fragment, or redirects), provides read-only `health()` and `list_profiles()`/`available_voices()`, resolves saved profile names (default `"My Voice"`) to their exact unique profile ID (`"<profile-id>"`) and fails closed on missing or ambiguous names (never picking `"Demo Voice"` or OpenAI aliases), parses RIFF WAV sample rate/duration, clamps speed to `[0.25, 4.0]`, never auto-starts VoiceStudio, and performs no warm-up synthesis.
  - **Discovery, config & local fallback** ([_tts_discovery.py](src/igris/speech/_tts_discovery.py), [config.py](src/igris/core/config.py), [api_routes.py](src/igris/server/api_routes.py), [tasks_routes.py](src/igris/server/tasks_routes.py), [personal_service.py](src/igris/tasks/personal_service.py), [serve.py](src/igris/cli/serve.py)):
    - Added `"voicestudio"` to `TTS_BACKEND_ORDER` after `"kokoro"` (preserving Kokoro as default) and `"voicestudio": "My Voice"` to `BACKEND_DEFAULT_VOICE`. Left `_LOCAL_TTS_BACKENDS` in `_voice_chat.py` as `{"kokoro"}` so warm-up never sends unsolicited synthesis to VoiceStudio.
    - Added optional `voicestudio_url: str = "http://127.0.0.1:3900"` and `voicestudio_model: str = "tts-1"` to `SpeechConfig`.
    - Updated `POST /v1/speech/synthesize` so `body.personal=True` accepts local `{"kokoro", "voicestudio"}` (still rejecting cloud backends with HTTP `503`), resolves `voicestudio` config URL/model when configured (falling back to `kokoro` if offline), falls back **once** to local `kokoro` with `"bm_george"` (`X-Fallback-From: voicestudio`) if VoiceStudio synthesis fails at runtime (never leaking `"My Voice"` or `"<profile-id>"` to Kokoro), and exposes `available_voices()` in `/v1/speech/tts/health`.
    - Relaxed `PUT /v1/tasks/preferences` `voice_id` validation to allow interior spaces for saved profile names like `"My Voice"` while continuing to reject empty/whitespace-only values, leading/trailing spaces, slashes, quotes, and control characters.
    - Added optional `tts_backend`, `voicestudio_url`, and `voicestudio_model` to `PersonalService` (wired from `serve.py`), falling back to `KokoroTTSBackend` (`"bm_george"`) whenever VoiceStudio is offline or fails.
  - **Concurrent approval-store fix** ([approval_store.py](src/igris/tools/approval_store.py)): Added `self._lock = threading.RLock()` around `claim_approved_action()` after `test_web_blocker_prevents_cross_hosts_expired_tampered_and_concurrent_replay` caught `sqlite3.DatabaseError: cannot start a transaction within a transaction` on concurrent threads sharing one connection.
- **How to enable when ready (NOT applied yet while audio generations are canceled)** & rollback:
  - Enable in `~\.igris\config.toml` under `[speech]` (with VoiceStudio running locally): set `tts_backend = "voicestudio"` and `voice_id = "My Voice"` (or `"<profile-id>"`), plus optional `voicestudio_url = "http://127.0.0.1:3900"` and `voicestudio_model = "tts-1"`, then reload the idle Igris API.
  - Rollback: restore `tts_backend = "kokoro"` and `voice_id = "bm_george"` in `~\.igris\config.toml` (or revert only the targeted files listed above and remove `src/igris/speech/voicestudio_tts.py` / `tests/speech/test_voicestudio_tts.py`), leaving unrelated uncommitted changes untouched.
- **Verification (100% isolated mocks; zero audio generation started)**:
  - `py_compile` exit `0` across all modified/added Python files.
  - New [test_voicestudio_tts.py](tests/speech/test_voicestudio_tts.py): **9/9 OK** (loopback URL validation, read-only health/listing with redirects disabled, `"My Voice"` -> `"<profile-id>"` resolution + missing/ambiguous refusal, mocked WAV synthesis payload & corruption check, discovery/no-warm-up/no-voice-leakage, FastAPI `personal=True` local gating + runtime Kokoro fallback + cloud 503 block + preferences validation, `PersonalService._play_windows_item` fallback).
  - Existing `unittest` suite (`test_background_voice_and_scripts`, `test_personalization`, `test_personal_tasks_and_briefings`, `test_approval_and_boundary_audit`): initially `39/40` (caught the `ApprovalStore` concurrent-transaction race); after adding `self._lock`, `test_voicestudio_tts` + `test_approval_and_boundary_audit` passed **13/13 OK** (`0.601s`).
  - Existing pytest-style speech tests via minimal shim (no `pytest` in `.venv`): `test_voice_selection` + `test_speech_routes` + `test_text_to_speech` passed **44/45**; the lone failure (`test_tts_tool_registered`) is a pre-existing registry double-registration (`ToolRegistry.register_value("text_to_speech", TextToSpeechTool)` right after importing the already-decorated class, reproducible alone in a fresh process).
- **Limitations / not performed**:
  - Zero real audio generation or live VoiceStudio synthesis was executed per user instruction; VoiceStudio itself was offline (`127.0.0.1:3900` refused connection) and unmodified.
  - Live Igris API (`PID 36068`) and `~\.igris\config.toml` were intentionally left untouched while audio generations are canceled.
  - VoiceStudio multi-sentence streaming/non-streaming behavior for inputs >1 sentence, real Kokoro-to-VoiceStudio switching, and latency/quality of `"My Voice"` remain unverified until the user re-enables synthesis.
  - Frontend text-first rendering, prefetch, pause/stop/resume, and approval controls were left unchanged. No commit or push was performed.

## 12. Conversation memory, notification delivery, and tracking controls (2026-12-29)

- Chat uses the recent history from the selected conversation even if the routing subject changes. Each browser or desktop profile retains its own transcripts. `Remember that …` writes a verified fact directly to the local saved-memory service, and existing automatic extraction still runs. Saved memory is shared by clients that use the same backend.
- New alerts enter the notifications inbox before the native banner is dispatched. Windows banners are silent and carry the saved notification ID. Once the desktop build is installed and launched, Windows uses its Igris URL handler. The local web inbox is the fallback. Opening an update marks it as seen. Older updates can be loaded from the same inbox.
- The speech worker waits until system playback is idle. Announcements identify the source. Unseen important updates become eligible for one follow-up after 15 minutes. Reminders, direct-sender watches, and task outcomes requiring attention can be important by default. Unseen items can also be marked important in the inbox. An acknowledgement or completion prevents the repeat.
- The Windows Core Audio probe in `rust/crates/igris-python/src/windows_audio.rs` replaces PowerShell startup when the rebuilt Rust extension is installed. The older extension can use the conservative PowerShell probe. In the measured Windows session, the probes agreed that audio was unavailable or busy. The Rust probe averaged about 3 ms and the PowerShell path about 457 ms.
- Under **Data Sources**, use **Activity Tracking** to pause or resume saved YouTube channels, Telegram channels or senders, and supported WhatsApp and Instagram senders. Chat uses the same watch store. YouTube Takeout imports keep the channel title and preserve paused rows. Gmail and Google Calendar provide briefing source controls. Google Drive remains a search connector. Personal messaging delivery still depends on the individual connection or Windows bridge.
- The Tauri desktop source can reuse the local backend, remain in the tray, and accept validated Windows notification links. Linux source support includes freedesktop banners through `notify-send` and background speech through a supported PulseAudio or PipeWire session. Linux banners have no application-opening action.
- Verified in isolation with temporary data and the rebuilt Rust extension. The local web production build and Rust activation parser passed. A live toast attempt from the restricted shell was denied by Windows, so an end-to-end click in the installed desktop app stays unverified. The complete installer build needs access to the Cargo registry. This Windows host lacks a Linux environment, so Linux packages were not run locally.
- The public README credits Yashvant as the maintainer. Required upstream notices remain in `LICENSE` and `NOTICE`. The GitHub default branch is `Master`. CI branch filters now match `Master` and `Test` in this checkout. GitHub recorded no checks on the eight dependency PRs, so branch cleanup remains pending.

Verification passed with 123 focused Python tests, 11 subtests, 218 frontend tests, TypeScript, the web build, and the Rust build. The 63-channel Takeout file was inspected, but the live service could not be reached from the managed shell for import or rollout. Git index writes are restricted in this session, so the code remains in the working copy and the GitHub issues remain open pending publication and live verification.

## 13. Notification latency and two-branch maintenance (2026-12-29)

- Telegram checks run in their own worker on a 15-second target cadence and retain Telegram backoff. YouTube keeps a separate polling worker. An activity notification uses its actual delivery time in the inbox.
- Saved notifications wake the background speech worker immediately. The worker still checks quiet hours, speaker activity, acknowledgement, and heard state before playing. Important unseen notifications retain the 15-minute follow-up. Desktop and inbox delivery precede optional SMTP.
- The desktop PR workflow builds a Linux Debian package and inspects its executable and bundled notices. A Linux desktop session is needed to exercise the tray, banners, and sound.
- `questions_and_answers.md` is updated with each project change. `Test` receives development commits. `Master` receives reviewed merges. The Dependabot configuration stops routine version PRs. Security alerts and security PR settings are managed separately by GitHub.
- `NOTICE` identifies the OpenJarvis copyright and upstream URL alongside Yashvant's Igris maintainer credit. The Apache license accompanies the inherited source and packaged binaries.

Verified 82 focused Python tests, 80 subtests, 218 frontend tests, and TypeScript. The Python checks include prompt speech wake-up while SMTP is pending and Telegram delivery while a YouTube feed is stalled. These tests use synthetic notification data. Live Windows banner timing, live sender delivery, and installed desktop behavior require separate checks.

The verified source snapshot reached `Test` at `10754ba9`, preserving both remote histories. [PR #16](https://github.com/myself-dominator/Igris-The-Personal-Assistant/pull/16) built and inspected `Igris_1.0.1_amd64.deb` on Ubuntu 22.04 and passed its Windows ARM64 installer job. The live Windows API returned healthy and served the updated activity tracking and notification endpoints after the approved reload. A 20-alert synthetic benchmark reached the mocked playback call at a median of 16 ms, excluding network polling, synthesis, and system audio.

Restored the Bash install test fixture from `b54e9ec6` so it supplies the renamed `igris` executable. The old fixture caused multiple installer tests to fail before their assertions. The release PR remains open while the restored fixture and other CI checks are reviewed. Track the installer and audit failures in [issue #17](https://github.com/myself-dominator/Igris-The-Personal-Assistant/issues/17).

On December 30, Antigravity closed the eight superseded dependency PRs and removed their branches after review. GitHub listed only `Master` and `Test`. Targeted lockfile fixes for the frontend advisories and the UltraJSON advisory were published independently of the discarded bundles.

The Bash checks now run on pushes to both branches, including changes to their own workflow. The capability inventory explicitly preserves the previous administrator floor for five new tools, including the existing tool-specific requirements. The Windows installer converts a local `file:` URL to its native path before cloning. Installer and regression fixtures now match the `Test` branch, Igris command name, Ollama context setting, and built-in task defaults. The focused Windows run passed 239 tests and skipped 15 platform-specific cases. The full release workflow still needs verification.

The background file creation and editing routes now compute the filename before formatting the job title. This restores Python 3.11 imports while preserving names from Windows and POSIX paths. Python 3.11 parsed all 720 source modules, and 20 file job, reminder, and route tests passed on Windows.

The audit changes also passed an independent run of 55 activity watch, notification, and script tests with 11 subtests. The new module imports follow the existing lint rules. Both modules passed the Python 3.11 syntax check.

Removed the three exact-version Cargo audit exceptions that no longer match the desktop lockfile. The checked-in audit configuration generator accepted both Rust lockfiles with those exceptions removed. Cargo Deny still checks the updated versions.

Closed Dependabot PRs `#2`–`#9` without merging, preserved their PR comments, and deleted all eight remote Dependabot branches so only `Master` and `Test` remain. Applied compatible lockfile-only dependency audit fixes with all audit gates unchanged: updated `frontend/package-lock.json` (`es-toolkit` `1.45.1` → `1.54.0`, `hast-util-from-html` `2.0.3` → `2.1.0`, `parse5` `7.3.0` → `8.1.1`, `entities` `6.0.1` → `9.0.0`, `semver` `6.3.1` → `6.3.2`) and `uv.lock` (`ujson` `5.13.0` → `6.1.0`; `uv` also re-sorted the `igris` package entry). Clean disposable `npm@11.19.0 ci` reported 0 vulnerabilities, audit policy tests passed 5/5, `check-audit.mjs` exited 0, frontend tests passed 218/218 (39/39 files), `tsc --noEmit` passed, `vite build` succeeded, and `uv lock --check` passed (only `ujson` changed semantically).

Remediated the four PR #16 Semgrep findings with real defensive changes (no scanner suppressions) and updated the compatible desktop Rust advisories: added `defusedxml>=0.7.1` (`pyproject.toml`, `uv.lock`) and switched `src/igris/tasks/activity_watches.py` to `defusedxml.ElementTree`, replaced stdlib `ElementTree` XML serialization in `src/igris/functions/windows_toast.py` with explicit escaped toast XML generation (no `xml.*` imports), and hardened `src/igris/functions/dry_run.py` to resolve System32 via `GetSystemDirectoryW` instead of `os.environ["SystemRoot"]`, construct a minimal allowlisted child environment, pass the constant `WEB_BLOCKING_LIST_FLAG`, and invoke `subprocess.run` with `shell=False` and explicit arguments. Updated `frontend/src-tauri/Cargo.lock` (`zbus` `5.16.0` → `5.19.1` and `6.3.0` → `6.9.0`, `field-offset` `0.3.6` → `0.3.8`, plus required compatible transitive crates). Verified 46/46 focused Python tests, explicit toast XML escaping and feed/OPML XXE rejection checks, `uv lock --check`, and 51/51 desktop `cargo test --locked` checks. Remaining blockers with no compatible patched release keep all audit gates enforced: `pillow==13.0.0` (`GHSA-rr9w-vmjp-9cg9`, `patched: null`), `transformers==5.17.0` (`GHSA-p9cj-vqc4-6qf6` patched in `5.25.0`, blocked by `datasets==5.0.1`, pinned `litellm==1.109.1`, and `tokenizers==0.23.2` capping `huggingface-hub<2.0`), and backend `eventsource-stream==0.2.3` (`RUSTSEC-2026-0733`, latest on crates.io via `rig-core 0.31.0`, `patched: []`).

## YouTube uploads and phone pairing

In **Data Sources → Activity Tracking → YouTube**, open the import drawer. Choose the Takeout `subscriptions.csv` or paste its text, then select **Import**. Choosing a file previews its contents before the import. Existing paused subscriptions keep their state.

Open `http://127.0.0.1:8000/companion` on the Igris PC to create a one-time code. On a phone connected through a private HTTPS address for the same backend, open `/companion` and enter the code within five minutes. The companion displays task titles, job states, and notification titles from the PC. **Revoke paired devices** disconnects devices and invalidates the current code. Paired sessions remain valid for up to 30 days.

For remote access, keep the main Igris API bound to loopback. A private HTTPS proxy should forward only `GET /companion`, `GET /companion/client.js`, `GET /companion/session`, `GET /companion/activity`, and `POST /companion/redeem`. Preserve the external host and HTTPS scheme. Keep the pairing-code and revocation routes local. Set up the private HTTPS route separately. The admin interface and browser chat transcripts stay on the PC.

The paired API passed a test with simulated PC and phone clients, covering HTTPS, one-time code reuse, device revocation, shared activity, and the response fields. The combined regression run passed 60 tests and 26 subtests. Antigravity built Windows x64 MSI and NSIS packages and ran 42 layout checks across portrait, landscape, and desktop sizes.

Antigravity deployed the dark frontend and CSV chooser to the live API and the local browser preview. Both served the file chooser. The live Ollama inventory retained `qwen3.5:4b` after removing unused `hermes3:8b`. GitHub About now describes the local assistant.

The native notification API reported successful delivery of one silent synthetic toast. The Windows sender bridge still needs package registration. Registration from the interactive account failed with `0x80073CF6` and the AppX event log reported a missing extension DLL (`0x8007007E`). Unrelated packages showed the same AppX failure. Live WhatsApp and Instagram delivery require further Windows diagnosis and a real incoming message from each source.

The publication review covered both public branch trees and their reachable Git history with a targeted credential scan. It found examples and third-party SDK literals, with no confirmed live user credential. Current source and test fixtures use profile-neutral paths and example identifiers.

## Frontend minimatch advisory update (2026-12-30)

GitHub Test Frontend CI run `52679186528` failed `check-audit.mjs` on transitive dev dependency `minimatch` `11.0.10` (`GHSA-p9q2-3w37-w9wr`, moderate, patched in `11.0.25`; tracked in [issue #17](https://github.com/myself-dominator/Igris-The-Personal-Assistant/issues/17)). Updated only `minimatch` (`11.0.10` → `11.0.31`, satisfying `glob@14.0.7`'s `^11.0.5` range) and its required dependencies in `frontend/package-lock.json` (`@isaacs/nonrecursive-glob-match` `1.1.0` → `1.1.14`, `brace-expansion` `5.0.12` → `5.1.6`) using `npm@11.19.0 update minimatch`; unrelated dependency versions were preserved and the full audit gate remains unchanged.

Verified with `npm@11.19.0 audit --json` (0 vulnerabilities), `node scripts/check-audit.mjs` (exit 0), `node --test scripts/check-audit.node-test.mjs` (5/5 passed), Vitest (39/39 files, 219/219 tests passed), `npx tsc --noEmit` (exit 0), and a disposable `npx vite build`. Also note from the preceding live verification pass: `Test` commit `369893f8` reloaded the API on `127.0.0.1:8000` with healthy `/health`, `/companion`, and CSV picker checks, while native `igris-desktop.exe` click-through remains blocked by an unconditional `tauri_plugin_updater::Builder::new().build()` initialization panic after `plugins.updater` was removed from `frontend/src-tauri/tauri.conf.json`, and Windows `DISM`/`sfc` checks await an elevated session (read-only WER logs showed `WindowsWcpOtherFailure3` / `c0070306` in `delta_library.cpp`). Remaining unpatched upstream blockers (`pillow==13.0.0`, `transformers==5.17.0`, backend `eventsource-stream==0.2.3`) keep `Master` gated.

## Build 1.27.33.2: self-update branch alignment and Linux CI fixture fixes (2026-12-30)

- Public `igris self-update` defaults (`src/igris/cli/_install_detect.py`) now target `https://github.com/myself-dominator/Igris-The-Personal-Assistant.git@Master`, matching the public Bash and PowerShell installers.
- Editable Git self-updates (`src/igris/cli/self_update_cmd.py`) detect the active branch with `git symbolic-ref --quiet --short HEAD`: `Master` and `Test` checkouts update strictly along their own branch (`git pull --ff-only <repo> <branch>`), while detached HEAD and unknown branches fail closed before fetching, pulling, or rebuilding.
- Fixed the 5 Linux CI fixture failures from `Test` commit `df96efbd` (jobs `163043931951` / `163043931838`): `test_version_history.py` initializes its fixture repo on `PROJECT_BRANCH` (now `Master`), `test_cross_platform_app_updates.py` mocks `_resolve_winget_exe` on Linux for the `winget_all` approval-gate route test, and `test_desktop_orchestration.py` calls `ensure_registries_populated()` before patching `igris.tools.windows_desktop.sys` / `WindowsDesktopTool._run_ps` so registry reload cannot clear the patch (no global `sys.platform` mutation).
- Incremented `src/igris/VERSION` to `1.27.33.2`. PR `#16` remains open and audit gates remain enforced.

## Build 1.27.33.3 verification candidate

- In chat, say “Rename yourself to Nova”. The validated one-line command saves an assistant display name in the local Igris profile, works without a selected model, and appears in Settings → About. The Windows app, CLI, product name, and files retain their normal Igris identifiers.
- Browser tabs and the desktop app on the same local Igris backend share completed chat turns through `chat_history.db` in Igris Home. Open each old browser origin or profile once to import its existing history. Message IDs prevent duplicate imports and deleted rows cannot return from an older tab. New history endpoints require a loopback peer and host, a trusted client header and browser origin, and any configured Igris API key. The phone companion does not expose chat transcripts.
- Chat keeps rendering from in-memory state, writes drafts at most twice per second, and sends the completed reply to history once. The desktop checks for a ready local backend before starting Ollama, looking for `uv`, or cloning source. When it needs a fresh source checkout, it clones `Master`.
- The native Windows installer supplies the desktop shell and UI. An existing local backend and model can be reused. A fresh standalone setup needs a Python backend and inference source. Read the [README](README.md#what-the-desktop-installer-contains) for the installer and source roles.
- Asking for an Igris status or build, including “any update?”, returns the running backend build without contacting an inference model or starting a system update. Explicit WinGet, Linux, Android and tracking requests continue through their own routes. See [issue #26](https://github.com/myself-dominator/Igris-The-Personal-Assistant/issues/26).
- The two red stars identify the chat welcome screen, browser and installed desktop icons. The loading path opens secondary screens on demand. The minified entry asset fell from about 1.31 MB to 0.91 MB in the same production configuration. CLI command modules also load research and memory dependencies when a command needs them. In an isolated comparison using the same dependencies, the median of five fresh CLI processes reporting the version fell from 2.36 seconds to 0.88 seconds.
- Unheard announcements remain eligible for up to a day during the current worker run and are checked every five seconds while the speaker is busy. Important alerts retain the one-time 15-minute follow-up. Focused tests cover idle recovery from the previous ten-minute expiry, acknowledgement, quiet hours, and the source names.
- Frontend verification passed 224 tests, TypeScript and the production build. Antigravity's focused Python suite passed 132 tests and 55 subtests. The native Rust suite passed 51 tests. Antigravity verified chat sharing, rename and stale-delete handling across two independent browser sessions against a temporary backend. It also built test Windows x64 MSI and NSIS packages, unpacked the MSI, and launched the native window without the earlier updater crash or a duplicate backend. The package metadata uses SemVer separately from the four-part backend build. The Windows test launch exposed an unused shortcut for the macOS overlay. The source now registers it only on macOS. The configurable voice shortcut is separate.
- The previous live build `1.27.33.2` listed three WinGet upgrades and reached the high-tier approval gate. AppX reported `0x8007007E`. A warm and cold native protocol launch reached the exact synthetic notification. Elevated DISM RestoreHealth and SFC completed successfully. SFC repaired corrupt Windows files, but subsequent AppX registration for Igris still reported `0x80073CF6` and `0x8007007E`. A post-repair synthetic silent notification reached Windows Notification Center. After the Windows restart, Antigravity ran Microsoft's signed Windows App Runtime 2.6.4 x86 installer and verified that the notification bridge registered and reported ready. A silent Windows toast and its activation passed in an isolated test. The live busy-audio check also held the speech queue and scheduled another check five seconds later. Antigravity later verified audible idle speech. Two live QA alerts verified Windows activation. A Notification Center click opened and acknowledged its exact Igris item. With Windows Do Not Disturb off, a separate silent native banner appeared at the upper-right of the test desktop and its exact Igris item was acknowledged. Both synthetic rows were removed after acknowledgement. The Settings switch was already off before the visible test and was left as found. Incoming WhatsApp and Instagram delivery still needs a real message from each app. The approved live WinGet job ran through Igris and completed with exit 0 in 123 seconds. It upgraded 7-Zip and Teams. Adobe Express Photos installed successfully and changed from `6.11.0.0` to `6.11.11.0`. The follow-up preview still lists the Adobe catalog version `2026.1202.658.0`. PowerToys was already current when the job started.
- The [Linux service guide](docs/deployment/systemd.md) describes a loopback-bound deployment from Master with an SSH tunnel or a private HTTPS companion connection. Disposable Linux upgrade testing is separate from the existing package-manager fixtures and GitHub's Linux CI. The elevated retry staged the WSL2 Virtual Machine Platform without a default distribution and reported a required restart. Antigravity verified an official Debian 13 image and imported a disposable WSL2 guest. It exercised opt-in, dry-run, and privilege checks, then ran a real approved APT upgrade. All 58 available packages changed version, the follow-up preview showed zero remaining upgrades, and the reused approval was denied. The upgrade requested a restart inside the guest only. The companion issue was closed after the Test branch passed the isolated pairing test included in its Linux CI suite.
- The dependency checks drove changes to the PDF reader, native agents, and desktop transport. The native Rust agents now call the existing Igris inference engines through one shared prompt path, without the former `rig-core` adapter. The backend lockfile no longer contains `eventsource-stream`. Python constructors, built-in tools, agent loops, and conversation roles retain their existing behavior. The full Rust workspace tests passed in an isolated checkout, including a regression for prompt order and temperature. The PyO3 package also passed a compile check with Rust 1.89. The candidate replaces Pillow-dependent PDF extraction with pypdf and uses native Windows screenshot capture and annotation. The locked Python audit reported zero unaccepted findings across 323 packages. Fifty-four PDF extraction, ingestion, and connector attachment tests passed. Non-Windows PDF and desktop extras carry mss to preserve screen capture after removing Pillow. The CLI can fall back to supported system capture commands and removes the temporary image after reading it. All eight capture tests passed. Antigravity verified both mss and scrot against a live virtual Linux display and checked the error on a headless host. macOS coverage uses fixtures.
- The desktop candidate backports Linux single-instance activation from [Tauri PR #3759](https://github.com/tauri-apps/plugins-workspace/pull/3759) and removes the unused Tauri notification dependency. Both Rust advisory and source scans passed with the CI-pinned cargo-deny 0.21.0. All seven Linux D-Bus tests passed. The Windows desktop source passed 51 Rust tests after applying the backport. Antigravity tested a disposable x64 NSIS install, verified its Start Menu shortcut and native startup, and checked second-instance activation. It also built an x64 MSI and verified its files and shortcut table from an administrative extraction. The disposable Debian 13 guest passed 52 desktop Rust tests. Tauri built an unsigned amd64 `.deb` after the Ayatana development package was installed. Package inspection verified the executable, launcher, legal files, dependencies, and runtime linking. CI now uses Tauri's recommended `libayatana-appindicator3-dev` package. [Issue #10](https://github.com/myself-dominator/Igris-The-Personal-Assistant/issues/10) tracks final packaging verification. Full signed-release and remote CI verification remain pending.
- The Windows desktop tool now loads its existing PowerShell program from a packaged `.ps1` resource. The wheel contains the same script bytes as the former inline program. The PowerShell parser, 12 desktop tests, and four subtests passed. The outbound email approval route now imports the executed status it records after a successful send. A mocked approval exercised that transition without sending any email. [Issue #27](https://github.com/myself-dominator/Igris-The-Personal-Assistant/issues/27) tracks the approval fix and the Ruff cleanup. The integrated candidate passes the local repository-wide Ruff lint and format checks. Strict Semgrep CI gives each rule up to 60 seconds. The final Master-baseline scan completed with zero new findings and zero errors. It applied a reviewed 113-file formatting and lint patch without weakening the CI rules. Seventy-six focused Python tests and 20 subtests passed after integration. The integrated Linux run exposed an intermittent approval read on the shared SQLite connection. The store now serializes connection access and reads a claimed approval before completing its transaction. Concurrent test workers verify single-use claims and permission counters. Antigravity reran the full Linux suites after both fixes. The final suites on Python 3.11 and 3.12 each passed 10,435 tests and 143 subtests, with 90 skips. Ten repeated concurrency test runs passed. Ruff 0.17.5 and the high-severity, high-confidence Bandit gate also passed. [Issue #28](https://github.com/myself-dominator/Igris-The-Personal-Assistant/issues/28) tracks final verification. The backend passes strict Clippy and all 442 Rust workspace tests after replacing two checked slice conversions with array chunks. Rust 1.89 also compiles the affected tools crate. GitHub PR #16 also needs to resolve the README difference introduced by the documentation-only Master update. The candidate has not been published or merged.
- Live Windows audio diagnostics (`windows_audio_diag_v3.json`, [issue #12](https://github.com/myself-dominator/Igris-The-Personal-Assistant/issues/12)) found that `Lively.Player.WebView2` kept an `AudioSessionStateActive` session open while silent (`0.0` session peak), and the endpoint meter reported Windows' 1-LSB float mixer floor (`2.32830644e-10`, `-192.6 dBFS`). Both `rust/crates/igris-python/src/windows_audio.rs` and the PowerShell fallback in `src/igris/tasks/windows_audio.py` now keep the zero-sleep fast path when no session is active, and when any session is active they require 5 samples across 440 ms (`110 ms` interval) where the endpoint and every active session's `IAudioMeterInformation::GetPeakValue()` stay finite and within `0.0..=1e-6` (`-120 dBFS`). Unknown, error, negative, `NaN`, `Infinity`, or higher peaks remain busy. Verified on Windows with `rustfmt --check`, `cargo clippy -p igris-python --lib -- -D warnings`, `cargo test -p igris-python --lib windows_audio` (`2/2`), `maturin develop`, `ruff 0.17.5` (`2` files clean), and `pytest` (`26 passed, 4 subtests passed` across `tests/tasks/test_windows_audio.py`, `test_background_voice_and_scripts.py`, and `test_personalization.py`, including compiling and testing the C# fallback helpers via `Add-Type`). Live comparison with silent Lively active returned `True` from both native (`452.6 ms`) and PowerShell fallback (`829.6 ms`). An isolated `PersonalService` + Kokoro run spoke one real announcement (`notif_id=ff8517766d01`, `idle_before=True` at `452.0 ms`, `spoken_count=1`, `192,044` bytes, `4.13 s` playback, `voice_waiting_for_audio=False`), while `16/16` concurrent native probes during playback returned `False` (`1.5–2.3 ms`). Right after playback, Lively briefly emitted `peak=0.0002863407` (`-70.8 dBFS`) while endpoint peak stayed `2.32830644e-10`, and the conservative `1e-6` threshold honestly reported busy rather than loosening the guard.

## Build 1.27.33.4

- On `Test` commit `70e2d6f0`, every GitHub backend, Rust, Bandit, Semgrep (`--timeout 60`), Python and Rust advisory, Linux `.deb` validation, Bash, installer matrix, and Windows Python `3.12`/`3.13` check passed; both `Frontend CI` runs (`52953312026`, `52953316973`) failed on four newly published `glob <15.0.14` advisories (`GHSA-c2rc-mfgr-7g6v`, `GHSA-hp5p-9wvv-f553`, `GHSA-ph72-6qx5-m2gq`, `GHSA-w4g8-mp59-hhc3`) through `vite-plugin-pwa@2.0.0` → `workbox-build@7.4.1` ([issue #17](https://github.com/myself-dominator/Igris-The-Personal-Assistant/issues/17)).
- Upstream `vite-plugin-pwa` (`2.0.0`) and `workbox-build` (`7.4.1`) are already latest, and `workbox-build` is the only consumer of `glob` (calling `globSync` only). Updated the narrowly scoped `frontend/package.json` override from `workbox-build.glob: "^14.0.4"` to `"^15.0.14"` (requiring Node `20 || >=22`, matching `engines.node >=22.22`) and regenerated `frontend/package-lock.json` against the live npm registry (resolving `glob@15.0.20`, `minimatch@11.0.31`, and `path-scurry@4.1.8`).
- Incremented `src/igris/VERSION` to `1.27.33.4`. Clean isolated verification on Node `22.24.0` / npm `11.19.0` passed `npm ci` (`564` packages), live `npm audit --audit-level=low` (`0` vulnerabilities), `npx tsc --noEmit`, `npm test` (`40/40` files, `224/224` tests), and `npm run build` (`precache 33 entries`, `sw.js` and `workbox-9c191d2f.js` verified containing `index.html`, `igris-mark.svg`, JS bundles, and `manifest.webmanifest`). Issue `#17` and PR `#16` stay open until all required remote checks on the new `Test` head pass; actual WhatsApp/Instagram user-message delivery and signed installers remain unverified.

## Build 1.27.33.5

- A backlog of three or more ordinary unread voice alerts produces one short
  summary with counts by source. Each alert remains in the bell. Reminders
  and explicitly prioritized alerts retain individual delivery. Eligible
  watched-message follow-ups can be counted in a summary. The summary marks
  its entries heard together after playback succeeds.
- The backend grants one audio lease to chat speech, the desktop notification
  worker, manual notification playback or a check-in. Browser tabs and the
  native app share that lease on the same backend. Text and audio prefetch
  continue independently. The voice indicator fades between colors and
  respects reduced-motion preferences.
- Personal Preferences offers an opt-in to pause supported media briefly for
  important alerts and resume only the session Igris paused. Linux speech can
  check native PipeWire as well as PulseAudio and can use `pw-play`. Linux
  notifications still depend on the desktop notification service, and media
  pause requires a supported player. Full Linux desktop parity remains open.
- The browser and native app receive a content-free history-change event and
  fetch private revisions from the same local backend. Reconnecting or
  bringing a window forward also refreshes history. Late replies add their
  messages without changing a newer chat title.
- Pull request builds package Windows x64 and ARM64 and Linux x64 desktop
  installers. Local desktop chat sharing uses one user's backend. Native
  Android and remote sync across isolated users remain in the
  [device sync roadmap](docs/deployment/device-sync.md).
- **Verified (local `1.27.33.5` pre-push):** `desktop.yml` YAML parsed cleanly;
  locked `ruff 0.17.5 check` and `format --check` passed on all 10 edited/new
  Python files; focused Python `3.12` suite (`test_linux_notifications.py`,
  `test_chat_history.py`, `test_voice_coordination.py`,
  `test_background_voice_and_scripts.py`, `test_personalization.py`,
  `test_windows_audio.py`, `test_voice_shortcut_bridge.py`,
  `test_voicestudio_tts.py`, `test_speech_routes.py`) passed `72` tests
  (`4` skipped, `7` subtests passed). Frontend (Node `22.24.0`) passed
  `tsc --noEmit`, Vitest `40/40` files (`228/228` tests), and production
  `vite build` (`precache 33 entries`). Static Windows WinRT enumeration
  succeeded read-only (`SESSION_COUNT=1`, SHA-256 fingerprint populated;
  nonexistent/empty-fp/bad-base64 inputs rejected via env vars with no source
  interpolation). Disposable WSL2 `dbus-run-session` + `busctl` (`systemd 257`)
  completed an isolated fake MPRIS `Pause`/`Play` round-trip and skipped `Play`
  when already playing. Local NSIS `7z x` check confirmed `igris-desktop.exe`,
  `legal/LICENSE`, and `legal/NOTICE`; local `.deb` (`Igris_1.0.1_amd64.deb`)
  confirmed `Exec=igris-desktop %U` and zero missing `ldd` libraries. Real
  Windows live-player `TryPauseAsync`/`TryPlayAsync`, signed installers, and
  real WhatsApp/Instagram user-message delivery remain unverified.

### Published 1.27.33.5 preview checks

GitHub passed all six workflows for Test commit
`83c6b1273afcdf672c06d2f05b0a1abe5a0f1279`, including the Windows x64,
Windows ARM64, and Linux x64 preview packages and the dependency/security
checks. The Linux record covers a disposable Debian guest and package
inspection. The preview packages are unsigned.

## Build 1.27.33.6

- Igris starts as a native desktop app. The backend root directs users to the
  installed app. Product builds, the Python wheel, and Docker images omit
  browser chat and service-worker assets. Existing history files stay on
  disk. This upgrade does not import old browser profiles. The separately
  paired phone activity endpoint remains available.
- The chat window adapts to portrait layouts and panel changes. It uses one
  microphone control, automatic prompt routing, immediate text rendering,
  a logo on assistant replies, and device-local time. Hover or focus the
  clock for hours, minutes, and seconds. Generation speed excludes the time
  to first token when the stream reports that time.
- The bell displays notifications and approvals. Unread alerts stay above
  seen alerts, and bulk read works through the backend. Open a source when
  there is a validated link, or view the notice in Igris. Briefing scheduling
  and example announcements are accessible from the app.
- Logs retain the last 7 or 30 days of desktop activity, up to 5,000 entries.
  Chat text, search text, tool arguments, and raw tool errors stay out of
  this log. Backend service logs remain separately available via the host's
  service log or log files.
- Add, edit, or delete saved memories from **Data Sources → Memory**.
  Memory settings affect desktop chat retrieval and honor the server-wide
  context setting. Configure Telegram private bot chat on the backend and
  verify its status under **Messaging Channels**. Opening that tab no longer
  creates a managed agent automatically.
- Approvals and notifications share a speech lease with chat replies. Replies
  can queue behind an existing announcement for up to 15 seconds while the
  text stays usable. This does not require disabling the speaker or closing
  the desktop window.
- Local TypeScript, frontend tests, production UI build, and Windows startup
  script parsing passed during development.
- **Verified (local `1.27.33.6` pre-push):** locked `ruff 0.17.5 check` and
  `format --check` passed on all `15` changed/new Python files; focused
  Debian Python `3.12` suite (`test_desktop_entry.py`, `test_routes.py`,
  `test_channel_routes.py`, `test_packaging.py`, `test_gui_cmd.py`,
  `test_notification_center_127336.py`, `test_personal_tasks_and_briefings.py`,
  `test_background_voice_and_scripts.py`, `test_voice_coordination.py`,
  `test_personalization.py`, `test_approval_routes.py`, `test_chat_history.py`,
  `test_linux_notifications.py`) passed `180` tests (`4` skipped). Clean
  isolated `npm@11.19.0 ci` (`Node v22.24.0`, `264` packages added, `271`
  audited) and `npm audit --audit-level=low` reported `0` vulnerabilities;
  `tsc --noEmit`, Vitest `41/41` files (`232/232` tests), and
  `npm run build:tauri` (`89` files in `dist/`) passed. Notification source
  links reject custom HTTPS ports (including explicit `:443`), credentials,
  redirect/auth paths or query keys, and non-YouTube/Telegram hosts; footer
  shows `Igris Desktop` plus the Desktop alerts toggle; tone sample preview
  supports opt-in playback through leased TTS. Existing local `.deb`
  (`Igris_1.0.1_amd64.deb`) passed `Exec=igris-desktop %U` and `ldd` checks
  (`0` missing libraries). The approved Windows Notification Bridge
  (`Igris.NotificationBridge_r9fadbk17c7fe`, `PID 17592`) was restored under
  its existing registration with metadata-only heartbeat advancing `+10.09s`
  (`supported_ready`, `watched_senders=0`). Portrait/landscape live browser
  click smoke (no headless Chromium cached in WSL2), final package launch on
  the new commit, live Windows speaker interruption, Telegram round-trip,
  signed installers, and live WhatsApp/Instagram sender cases remain
  unverified.

### Performance and packaging plan

1. Record cold and warm startup time, median and p95 time to first token, speech start, notification receipt, peak memory and idle CPU on Windows and Linux. Use the existing [benchmark harness](docs/user-guide/benchmarks.md) for inference latency and throughput. Keep model, prompt samples and context fixed when comparing versions. Time the automation job separately so package downloads and inference do not obscure Igris latency.
2. Keep one persistent service, reuse warmed Ollama sessions, and start connectors and indexing after the UI can accept a request. Pay the Python and model initialization cost once per session. Keep the frontend on its existing streaming protocol and measure the history write throughput.
3. To ship a simpler desktop install, bundle or provision a signed, versioned backend runtime for each OS. Have the native shell attach to the existing backend and expose installer health and readiness. Cache the local model separately. Build the Linux package in CI and smoke-test Ubuntu/Fedora and a real display session when available.
4. Move CPU-heavy parsing, large-file scanning and scheduler hot paths into the existing Rust extension only when profiling shows they are significant. A larger redesign would make a Rust service own process startup, SQLite/IPC and event fan-out. Keep Python integrations and ML dependencies in replaceable worker processes. Migrate one interface at a time and compare the same startup and latency benchmarks before retiring each old path.

## Build 1.27.33.7

The desktop package updates the active Linux single-instance D-Bus dependency to `zbus` 6.12.0 for RUSTSEC-2026-0752. The audit policy and installed credential stores are unchanged. The separate Rust audit prints bounded diagnostics when a check fails. The three updated package entries and their dependency constraints were checked against the crates.io registry index. Test CI verifies the resulting lockfile before promotion to Master.

The [desktop updater guide](docs/desktop-auto-update.md) explains manual updates for unsigned Test previews and in-app updates for builds on the signed stable channel.

## Build 1.27.33.8

- The Windows startup monitor waits up to 120 seconds for the detached API
  after launching `igris start`. A launcher exit alone does not establish
  that the API failed. If readiness times out, the monitor reports a known
  launcher exit code or explains why the code is unavailable. The live
  server recovered on the affected laptop and later logged HTTP 200 for
  its health endpoint. The updated launcher was checked with simulated
  delayed readiness and timeout.
- **Data Sources → Gmail (second account)** accepts a Gmail app password for
  a second mailbox. It stores that account separately and indexes full text
  under its own source, even when message IDs match the primary inbox.
  Indexed email can be searched and summarized from chat.
- Say `delete email from:sender@example.com subject:receipt` to request a
  move to Gmail Trash. The search must match exactly one message. Review the
  mailbox and subject in the approval bell before approving.
  Gmail OAuth with modification access is required for this action. The
  second IMAP account supports search and summaries. Live mailbox setup and
  Trash operations require the user's own Gmail authorization.
- The first Python CI run exposed an invalid context-manager mock in the
  Gmail Trash test. The fixture now uses a context-manager mock so the test
  can verify that approval runs once and removes the indexed copy.

## Build 1.27.33.9

- The Windows app appears as **Igris**. `Ctrl+Alt+I` brings the app forward
  and opens voice input. It uses the saved shortcut and honors the
  speech-to-text setting. When global registration is unavailable, Igris
  can still handle the shortcut while its own window has focus.
- **Refresh view**, `F5`, and `Ctrl+R` refresh the visible desktop page. The
  native app and backend stay running, and the chat composer and active
  reply stay mounted.
- The Windows source installer registers a sign-in backend only with
  `-Service`. For an existing desktop setup, run
  `deploy/windows/igris-startup.ps1 desktop` from PowerShell to disable old
  Igris sign-in tasks and back up Startup shortcuts. The managed backend
  starts with Igris without a console window.
- Local frontend tests, the Windows Rust tests and a synthetic PowerShell
  startup migration passed. The live hotkey and Task Scheduler changes
  need verification on the installed app. Auto-updates require a signed
  stable desktop installer with the update feed configured.
