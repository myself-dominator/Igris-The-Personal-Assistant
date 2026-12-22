# OpenJarvis (Igris) System Guide

Comprehensive reference for the local OpenJarvis installation covering backend configuration, task routing, managed agents, desktop/file/email tools, security & approvals, speech/TTS, frontend UI, and CLI operations.

---

## 1. System Architecture

OpenJarvis runs as a local FastAPI backend paired with a React + Vite frontend (served from `src/openjarvis/server/static` in production or `frontend/` in dev mode via `jarvis gui`) and an Automation Workbench feed.

| Layer | Location | Purpose |
|---|---|---|
| FastAPI App & Middleware | [app.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/server/app.py), [middleware.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/server/middleware.py) | HTTP server startup, CORS, auth, CSP, agent runtime state |
| Chat & OpenAI-Compat Routes | [routes.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/server/routes.py) | `/v1/chat/completions`, `/v1/models`, `/v1/tools`, telemetry & memory injection |
| Managed Agents & SSE Loop | [agent_manager_routes.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/server/agent_manager_routes.py) | Streaming tool-call orchestration, desktop & file agents, trace logging |
| Approval Queue Routes | [approval_routes.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/server/approval_routes.py) | `/v1/approvals/pending`, `/approve`, `/deny` |
| Speech & API Routes | [api_routes.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/server/api_routes.py) | `/api/speech/synthesize`, `/api/speech/tts/health`, connectors, research |
| Ollama Engine Adapter | [ollama.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/engine/ollama.py) | `/api/chat` client, streaming tool-call parsing, malformed tool arg sanitization |
| Frontend Web App | [frontend/src](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/frontend/src) | React UI, task router, queued input, early-start TTS, system panel, approvals |
| Automation Workbench Sync | [sync_workbench.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/scripts/sync_workbench.py), [workbench_sync.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/server/workbench_sync.py) | Exports live state to `C:\Users\yashv\Documents\automation-workbench-feed.js` |

---

## 2. Backend Configuration & Runtime State (`~/.openjarvis`)

### Main Config (`~/.openjarvis/config.toml` & [config.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/core/config.py))
- **`[engine]`**: `default = "ollama"`, `[engine.ollama] host = "http://localhost:11434"`. Supports Ollama (`qwen3.5:4b`, `hermes3:8b`, etc.), vLLM, SGLang, MLX, and cloud providers.
- **`[intelligence]`**: `default_model = "qwen3.5:4b"`, `temperature = 0.7`, `max_tokens = 1024`.
- **`[agent]`**: `default_agent = "simple"`, `max_turns = 10`, `context_from_memory = true`.
- **`[server]`**: `host = "127.0.0.1"`, `port = 8000`, `agent = "orchestrator"`.
- **`[memory]`**: `enabled = true`, `backend = "local"`, `max_facts = 1000` (auto-extracts user facts into `memory_facts.jsonl`).
- **`[tools.mcp]`**: `enabled = true`; **`[tools.storage]`**: `default_backend = "sqlite"`.
- **`[security]`**: `enabled = true`, `mode = "warn"`, `scan_input = true`, `scan_output = true`, `secret_scanner = true`, `pii_scanner = true`, `enforce_tool_confirmation = true`, `ssrf_protection = true`, `allowed_dirs = []`.
- **`[speech]`**: STT `faster-whisper` (`base`, `float16`), TTS `kokoro` (`voice_id = "bm_george"`).

### Persistent Databases & Files (`C:\Users\yashv\.openjarvis\`)
- `agents.db` — Managed agents, message history, checkpoints, and `agent_learning_log` (`AgentManager` in [manager.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/agents/manager.py)).
- `approvals.db` — Pending/approved/denied command confirmations (`ApprovalStore` in [approval_store.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/tools/approval_store.py)).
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

### Frontend Smart Routing ([chat-actions.ts](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/frontend/src/lib/chat-actions.ts) & [InputArea.tsx](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/frontend/src/components/Chat/InputArea.tsx))
When **Auto Switch** is enabled (and Action Target is set to `Auto`), `planChatTask()` classifies every prompt before dispatch:

| Task Type | Trigger Examples | Routed Target | Model Selection |
|---|---|---|---|
| Data Sources Status | `"Which connectors are attached?"` | Instant connector summary (`describeConnectedSources`) | N/A |
| Laptop Files & Share | `"See files on Desktop"`, `"how many folders in C:\..."`, `"Send report.pdf to name@gmail.com"` | **Files & Share Agent** (`laptop_files_agent`) | Tool-tuned model |
| Desktop & Browser Actions | `"Open Notepad and make igris_notes.txt"`, `"Open YouTube and search..."`, `"make it full screen"`, `"pause the video"` | **Windows Operator** (`desktop_actions: true`) | Tool-tuned model |
| Personal Data Research | `"What is on my calendar today?"`, `"Deep research on..."` | **Deep Research** (`/api/research`) | Thinking / larger model |
| Coding / Reasoning / Quick Chat | Code snippets, trade-off analysis, short questions, `"whats latest news"` | `/v1/chat/completions` (`OrchestratorAgent`) | Best match (`coder`, `thinking`, or `fast`) |

Users can also override the target manually with the **Auto / Windows Desktop / Files & Share** selector or toggle **Deep Research**.

### Execution-First Behavior (No Unsolicited How-To Tutorials)
- Both Main Chat ([InputArea.tsx](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/frontend/src/components/Chat/InputArea.tsx)) and managed agents ([agent_manager_routes.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/server/agent_manager_routes.py)) instruct the model to **execute tasks directly with tools** and **never** respond with manual step-by-step `"how you can do this yourself"` instructions unless the user explicitly asks `"how to"`.
- If a task fails or lacks capability, the agent reports only what was attempted and why it failed.

### Non-Blocking Chat Queue ([store.ts](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/frontend/src/lib/store.ts) & [InputArea.tsx](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/frontend/src/components/Chat/InputArea.tsx))
- The chat input stays editable while Igris is working (`disabled={modelLoading}` only).
- Pressing `Enter` or clicking **Send** during an active stream appends a `QueuedChatMessage` to `queuedMessages` and shows a **Queued** banner above the input box with `Edit` and `Remove` buttons (plus `Send` when idle).
- Once the active reply completes normally (`!wasAborted && !hadStreamError`), `shiftQueuedMessage` pops the next queued message for that conversation and dispatches it automatically. Clicking the red **Stop** button halts the active run without auto-firing queued items.

### Multi-Step, Low-Context & Long-Task Execution ([agent_manager_routes.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/server/agent_manager_routes.py))
- **Low-context & follow-up isolation:** `_is_desktop_followup()` keeps up to 18-word follow-ups with anaphora/continuation cues (`limit=6`, preserving up to 300 chars of prior context) while keeping standalone app/URL/file requests isolated from stale browser/YouTube runs.
- **Context budget protection:** Non-desktop agents replay `limit=16` messages with `_replay_history_messages(..., max_tool_result_chars=1200)`, and live tool outputs fed into `messages_for_llm` are capped at `12,000` chars so large directory listings cannot overflow local 4B/8B model contexts.
- **Task-scoped guardrails & YouTube search routing:** `_build_desktop_guardrail()` loads general multi-step desktop, file, and context-gathering rules and appends YouTube-specific rules only when `_mentions_youtube()` matches. `_youtube_search_url()` converts natural YouTube search+play phrasings (e.g. `"open youtube search for <query> then open/play/should play latest video..."`) directly into a Upload-Date-sorted (`sp=CAI=`) search URL.
- **Direct URL short-circuit safety:** `_resolve_direct_open_url()` skips multi-step instructions containing `,`, `;`, `and`, `then`, `after that`, or `> 6` words so complex instructions run inside the full multi-turn loop.
- **Completion reviews & clean reporting:** Desktop runs enforce `max_turns >= 40`, `max_tokens >= 2048`, and up to 5 completion-review checks. `_desktop_reply()` suppresses transient intermediate failures that later recovered (or were superseded by post-error verification + clean summary) while retaining substantive model summaries, and `_persist_final()` records executed `tool_calls` even if a stream stops early.
- **Tool history sanitization:** `_coerce_ollama_tool_args()` and `_normalize_ollama_tool_args()` in [ollama.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/engine/ollama.py) repair malformed/concatenated historical tool-call JSON before sending to Ollama `/api/chat`.

---

## 4. Agents & Tools

### Built-in & Seeded Agents
- **Files & Share Agent** ([laptop_files_agent.toml](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/agents/templates/laptop_files_agent.toml)) — Browses folders across the laptop with `file_explore(depth=1)` (never raw `shell_exec` directory dumps), finds files, searches text, reads text/code/PDFs, saves created files in `~/Documents`, enforces command approvals via `AgentExecutor(confirm_callback=...)` ([executor.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/agents/executor.py)), and emails/sends files or summaries to anyone.
- **Windows Operator** ([windows_operator.toml](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/agents/templates/windows_operator.toml)) — Automates signed-in Windows UI (`windows_desktop`), creates/reads/explores files (`file_write` defaulting to `~/Documents`, `file_read`, `file_explore`), searches the web (`web_search`), and proposes terminal commands (`shell_exec`, gated by user approval).
- **My Assistant** (`personal_deep_research`) — Searches personal synced data (`knowledge_search`, `knowledge_sql`, `scan_chunks`).
- **Browser Operator**, **Inbox Triager**, **Code Reviewer**, **Research Monitor** — Built-in agent templates in [src/openjarvis/agents/templates](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/agents/templates).

### Key Tools (`src/openjarvis/tools/`)
| Tool | ID | Capabilities |
|---|---|---|
| Laptop Explorer | `file_explore` ([file_explore.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/tools/file_explore.py)) | `locations`, `list` (accurate `depth=1..3` without overflow, `[DIR]` first, `folders`/`files` totals, auto-inferred `action`), `find`, `search_content`, `read` (text/PDF), `info`; blocks sensitive files |
| File Read / Write | `file_read`, `file_write` ([file_read.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/tools/file_read.py), [file_write.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/tools/file_write.py)) | Reads/writes text files; managed agents default bare filenames into `~/Documents` |
| Send Message / Email | `send_message` ([send_message_tool.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/tools/send_message_tool.py)) | `status`, `send` via configured Gmail (`gmail_imap.json` / SMTP) or active channels, with file attachments up to 20 MB |
| Windows Desktop UI | `windows_desktop` ([windows_desktop.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/tools/windows_desktop.py)) | `list_windows` (includes `Taskbar`), `inspect` (DPI-aware `(x, y)` center coords, `query` search filter, `Invoke`/`Toggle`/`SelectionItem`/`ExpandCollapse`/`Value`/`Text` patterns, unique-only IDs), `screenshot` (live screen capture + Set-of-Marks boxes + grid sent to local VLM `qwen3.5:4b` to visually identify buttons & coordinates), `open_app` (Windows lookup first, known website fallback after no match, optional `file`), `open_url` (`--new-window` isolation when `OpenJarvis` is in Chrome/Edge), `focus_window`, `invoke`, `click`, `double_click`, `right_click`, `move`, `scroll` (by exact/partial `control_name`, `control_id`, or physical `(x, y)` coords), `set_value`, `send_keys`; blocks self-targeting `OpenJarvis` tabs and tolerates badge prefixes / duplicate window titles |
| Web & Live News Search | `web_search` ([web_search.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/tools/web_search.py)) | Unrestricted real-time web/news lookup: Google News RSS + DuckDuckGo News for live headlines; You.com/Tavily/Serply/Firecrawl/DDGS for web queries |
| Shell Command Exec | `shell_exec` ([shell_exec.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/tools/shell_exec.py)) | Runs shell commands **only after explicit user approval** (`requires_confirmation = True`) |

---

## 5. Security & Command Approval Flow

1. **Always ask before executing commands:** Any tool with `requires_confirmation = True` (including `shell_exec`) triggers `_await_tool_approval()` across both SSE streaming runs and `AgentExecutor` immediate ticks (`approvals.db` uses `busy_timeout=15000`, `WAL` check, and lock-retry handling in [approval_store.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/tools/approval_store.py)).
2. The request writes a `HIGH`-tier `PendingAction` into `~/.openjarvis/approvals.db` and waits for user action.
3. [ApprovalBell.tsx](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/frontend/src/components/ApprovalBell.tsx) polls every **1.5 seconds** while an agent is streaming and auto-opens the approval popover with **Approve** / **Deny** controls.
4. Clicking **Approve** authorizes that single execution; clicking **Deny**, closing the stream, or timing out cancels without running the command.
5. **Sensitive File Protection:** `is_sensitive_file()` blocks `.env`, private keys (`.pem`, `.key`), and credential files from `file_explore`, `file_read`, `file_write`, and `send_message` attachments.

---

## 6. Voice Output (TTS) & UI Highlights

- **Early Voice Start ([tts.ts](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/frontend/src/lib/tts.ts) & [ChatArea.tsx](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/frontend/src/components/Chat/ChatArea.tsx)):**
  - TTS health is checked whenever voice output or autoplay is active. This resolves the backend but does not guarantee that the first synthesis is already warm.
  - `takeSpeechChunk()` uses sentence and clause boundaries, with a short opening phrase around 48 characters. Long complete replies also split before synthesis. Later chunks cap long runs around 120 characters, with an earlier 64-character fallback during streaming. Speech runs at `1.35x`. Text renders as it arrives, independently of audio.
  - Upcoming audio is prefetched during playback and when advancing to a pending chunk. Stop cancels queued audio. Resume restarts the interrupted audio chunk, which may be a phrase within a sentence.
  - When `tts.available === true`, chunks enqueue synchronously without extra async health-probe latency. Pressing `Esc` interrupts voice cleanly.
- **System Panel ([SystemPanel.tsx](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/frontend/src/components/Chat/SystemPanel.tsx)):** Displays Session Uptime, persisted Total Tokens Used, live running agents (click-to-preview), persisted Device metrics (`GPU Temp`, `Power`, `Energy`), and the analog clock across restarts (`telemetry.db` backing `/v1/telemetry/stats`, `/v1/telemetry/energy`, and `/v1/savings` without resetting to 0 on server restart).
- **Saved Memories ([SettingsPage.tsx](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/frontend/src/pages/SettingsPage.tsx)):** Lets you view, edit, and delete stored user facts in `memory_facts.jsonl`.

---

## 7. Running, Restarting & Testing

```powershell
# Start / restart / stop OpenJarvis from repository root:
.\.venv\Scripts\jarvis.exe start
.\.venv\Scripts\jarvis.exe restart
.\.venv\Scripts\jarvis.exe stop

# Run backend unit tests:
.\.venv\Scripts\python.exe -m unittest tests/tools/test_web_search_news.py tests/tools/test_windows_desktop_actions.py tests/tools/test_file_explore_and_send.py tests/server/test_desktop_orchestration.py -v

# Run frontend unit tests & build static bundle (outputs to src/openjarvis/server/static):
Push-Location frontend
npm test
npm run build
Pop-Location

# Sync Automation Workbench feed:
.\.venv\Scripts\python.exe scripts/sync_workbench.py
```

---

## 8. Documentation Maintenance Policy

### Personalization follow-up on December 21, 2026

- The Windows sign-in launcher starts a local speech player after the backend is ready. It speaks recent email, calendar, and active task updates from the existing briefing sources. Sign-in adds voice delivery. The existing 1 PM and 9 PM IST schedules keep their established in-app, toast, voice, and self-email behavior, including approval for sensitive outbound content. Sign-in and scheduled personal speech require local Kokoro.
- Settings → Personalization lets the user choose a voice, briefing tone, first source priority, and quiet hours in IST. Preferences are stored in the local task database and can be reviewed, changed, or cleared. Quiet hours suppress automatic speech. An explicit Play action still works. Other delivery channels and the scheduled times continue as configured.
- The task panel and `task_manage` support one-time reminders and daily reminders at an explicit HH:MM IST. Daily reminders advance to the next occurrence. Done and deleted tasks retain the existing lifecycle and per-task purge approval.
- Sign-in and scheduled speech share an item-level history. Only successfully finished items are marked heard. A playback interruption leaves unfinished items eligible for a later briefing. Changed calendar or task details produce new update keys.
- Validation passed 204 frontend tests, TypeScript, a production build, 10 synthetic backend tests, and PowerShell parsing. The isolated backend run used the fixed IST offset because the sandbox blocked its time-zone data file. The sandbox also blocked the HTTP integration dependency. The local API was offline and Windows Startup registration could not be verified, so live sign-in playback remains untested.

Repository-level `AGENTS.md` requires updates to this guide whenever project behavior changes. Record verification and unresolved limitations, and exclude credentials and private content.

### Updates on December 21, 2026

- **Chat-Independent Tasks & Reminders ([store.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/tasks/store.py), [task_manage.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/tools/task_manage.py)):**
  - Saved in `~/.openjarvis/tasks.db` (`personal_tasks` & `task_notifications`) independently of frontend chat history (`localStorage`).
  - Registered `task_manage` in [tools/\_\_init\_\_.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/tools/__init__.py) and `_DEFAULT_TOOLS` in [serve.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/cli/serve.py), with task/reminder prompts routed directly to Main Chat in [chat-actions.ts](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/frontend/src/lib/chat-actions.ts).
  - Completing or deleting a task marks it deleted (`status = 'deleted'`, `deleted_at` set) with no recovery back to active, leaving only remaining pending tasks in active lists and briefings. Rows are never auto-purged; permanently deleting a record requires its own per-task `TIER_HIGH` approval in `ApprovalStore` / [approval_routes.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/server/approval_routes.py) (`ApprovalBell`).
- **Twice-Daily Briefings (`1:00 PM` & `9:00 PM IST`) & Combined Delivery ([personal_service.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/tasks/personal_service.py), [tasks_routes.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/server/tasks_routes.py), [PersonalNotifications.tsx](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/frontend/src/components/PersonalNotifications.tsx)):**
  - `PersonalService` runs inside `jarvis serve` (20s reminder poll + `13:00` and `21:00` IST briefing slots with `30`-minute catch-up and slot deduplication via `personal_state`).
  - Briefings combine recent email headers (`gmail` REST connector first, `gmail_imap` fallback), upcoming `gcalendar` events, and active tasks from `tasks.db`.
  - Combined delivery spans: (1) in-app SSE (`/v1/tasks/events`) + persistent feed (`/v1/tasks/notifications`), (2) Kokoro TTS (`1.35x`) respecting existing pause/stop/`Esc` behavior, (3) native Windows toast via PowerShell WinRT (`send_windows_toast`), and (4) SMTP email strictly to the user's own address configured in `gmail_imap.json` (never guessed if absent). Outbound emails pass through `assess_outbound_sensitivity()` (`SecretScanner`, `PIIScanner`, and consequential-content patterns) and queue `outbound_email_approval` (`TIER_HIGH`) instead of sending automatically if flagged.
- **Ultra-Short Direct Replies:** Updated `[agent].default_system_prompt` in `~/.openjarvis/config.toml`, [InputArea.tsx](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/frontend/src/components/Chat/InputArea.tsx), [store.ts](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/frontend/src/lib/store.ts) (`ultraShortReplies`), [SettingsPage.tsx](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/frontend/src/pages/SettingsPage.tsx), agent templates, and active `agents.db` rows to reply in one short sentence (`<= 15` words) or up to 3 tiny bullets unless detail is requested.
- **Verification & Remaining Step:** Synthetic backend suite (`tests/tasks/test_personal_tasks_and_briefings.py`, `8/8` tests) passed with mocked toast/email/connectors. Frontend test suite and Vite build ran separately. Live `jarvis serve` requires a restart to load the new `PersonalService` scheduler and `/v1/tasks*` routes; live `1 PM`/`9 PM IST` timer delivery and Windows toast display were not run live so no test messages were sent.
- **Goal-Driven App Discovery & Multi-Step Desktop Plan–Act–Observe–Verify Loop ([windows_desktop.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/tools/windows_desktop.py), [agent_manager_routes.py](file:///c:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/server/agent_manager_routes.py), [chat-actions.ts](file:///c:/Users/yashv/Documents/Repos/OpenJarvis/frontend/src/lib/chat-actions.ts)):**
  - Broadened frontend routing (`WINDOWS_APPS` now includes `ChatGPT` and `Claude` plus generic `open/launch/start <app>` goals) and `_requested_windows_app()` so plain goals like `"open ChatGPT"` or `"open ChatGPT and ..."` resolve through Windows `open_app` first without requiring taskbar hints or trailing `"app"`.
  - Upgraded `WindowsDesktopTool` `open_app` with ranked lookup across running windows, visible Taskbar pins, `Get-StartApps`, and Start Menu/Desktop `.lnk` shortcuts, relaxed title matching (`<App>`, `<App> - ...`), `12s` `WaitForVisibleWindow` timeout, bounded 1-shot `list_windows` verification retry in `_execute_direct_open`, structured `ambiguous_app` / `app_not_found` errors (never claiming unverified success), `_extract_goal_steps()` checklist injection, and `_is_consequential_desktop_action()` confirmation gating via `_await_tool_approval()`.
  - Verified (`32/32` backend tests across desktop tools, orchestration, and personal tasks/briefings; `34` frontend files / `205` tests + Vite build; live `WindowsDesktopTool` `open_app("ChatGPT")` → `verified`, `inspect("ChatGPT")` → `73` controls, `open_app("NonExistentAppZzz")` → `app_not_found`). Remaining limitation: restart `jarvis serve` to serve updated code, and cold-launching ChatGPT from a closed state or driving a full multi-step UI conversation through live `qwen3.5:4b` was verified with scripted stream turns rather than a live multi-turn LLM run.

### OpenUltron comparison on December 20, 2026

- Named app launches check existing Windows app windows, visible Taskbar buttons, and the Start app list. An exact Windows match is opened or reused. A known website is the fallback only when the lookup finds no match. Ambiguous matches, catalog errors, interruptions, and unverified launches do not trigger fallback. Follow-up steps stay in the verified destination.

- Reviewed the OpenUltron source at revision `3fd7ad9bf5674bc1758ddd3f2faf1a9da2704c50`, including its Pilot action loop. Igris adopts the practice of keeping the request and concise tool receipts in context while using the latest screen observation. Its existing local tools and approval flow handle execution. [OpenUltron](https://github.com/codeWithNitish01/OpenUltron/tree/3fd7ad9bf5674bc1758ddd3f2faf1a9da2704c50)
- Long Windows runs compact older context while retaining the original request, the first recorded plan, recent tool receipts, and the latest complete tool exchange. When a model proposes a batch containing a Windows action, the operator executes the first call and asks the model to continue from its result.
- Windows mutations invalidate cached click points. Coordinate clicks require recent UI Automation points or a coordinate pair supplied in the request. Screenshots still help locate controls. If the final desktop change lacks a confirming observation, the reply reports that explicitly.
- Kept the active local default `qwen3.5:4b` after reviewing the prior `9b` reversal. In one simulated workspace task at 8,192 context tokens, Qwen listed two folders, wrote an inventory, and read it back. The run took 58 seconds with the model unloaded between calls. Hermes 3 8B issued no tool calls on the same prompt. Model files and weights were unchanged.
- The long-context regression and seven file-agent tests passed in the bundled Python runtime. Live desktop verification of the new code requires a service restart. This session's Windows process permissions blocked the normal restart, FastAPI test imports, and the native Pillow screenshot test.

### Updates on December 17, 2026

- Local folder inventories group entries under their actual parent with direct counts. Depth 1 lists direct entries. Depths 2 and 3 include subfolders. Bounded pages report the displayed count and next offset. Unreadable directories are reported as partial. Chat uses the actual tool listing for inventory requests.
- Request live Drive inventories with “List files in Google Drive” or “List files in Google Drive/Projects including subfolders”. The connector lists by parent ID, follows page tokens, and rejects ambiguous folders. Document content searches still use the synced index. Trees cover up to three levels and 100 visited folders, with partial coverage reported explicitly.

- Connector routing recognizes “in drive” and read requests that include “open it and tell”. Short follow-ups such as “what's there” retain the immediately preceding connector request. Explicit desktop actions still use the desktop route.
- Research receives the actual connected-source inventory and indexed chunk counts. Broad requests instruct the agent to search sources separately. A live retrieval test returned 4 Gmail, 5 Drive, and 5 Calendar matches.
- Google Drive exports Google Workspace document text. Other formats currently store filename metadata only. PDF/image contents, including scanned cards, are not extracted. Research must identify this limitation and provide the matching file link instead of denying all Drive access or inventing contents.

- Shortened the initial speech synthesis request for both streamed and complete responses. Added a regression check that reassembles all chunks without dropping or repeating text.
- Voice validation passed all 26 TTS tests and TypeScript checking. A local Kokoro health check plus synthesis of “Igris is ready to help.” took approximately 1.5 seconds. This measures API preparation, not audible playback or simultaneous LLM generation. Zero audio delay has not been established.
- Startup script now resolves Node directly and runs the existing Vite frontend without requiring npm. It binds to localhost on port 5173 and uses the API at port 8000. Task registration includes a 20-second sign-in delay.
- Startup installation remains unverified. This agent session could not create the Windows Startup shortcut or access Task Scheduler. The script passed PowerShell parsing, but its launch test was blocked by log-directory permissions.
- The YouTube play-and-like workflow remains unverified end to end. Search parsing and desktop control handling have been updated, but no completed playback-and-like test is recorded.
- **Keep [Jarvis.md](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/Jarvis.md) in sync after every change:** Whenever backend configs, routing rules, tools, agent prompts, approval flows, frontend behavior, or CLI/test workflows are added or updated, update `Jarvis.md` to reflect the exact current behavior.

### Recent Change Log (`2026-12-16` – `2026-12-17`)
- **`2026-12-17` — Visible Pointer, Smooth Human-Interrupt Pause/Resume, Plan-First & Single-Attempt Desktop Operator**:
  - Upgraded `WindowsDesktopTool` ([windows_desktop.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/tools/windows_desktop.py)) with DPI-aware UIA coordinates (`x, y` centers), UWP/browser child-process element resolution (`ApplicationFrameHost`, `explorer`, browsers), `query` stop-word/token/digit-alias (`0`–`9` ↔ `zero`–`nine`) ranked `inspect` with window-chrome deprioritization and non-empty fallback, auto-hidden `Taskbar` cursor wake (`CollectInspectItems`), `open_app` existing-window reuse (`reused: true`) + foreground focusing, `SelectionItem`/`ExpandCollapse` pattern support, case-insensitive partial/digit `control_name` matching, visible smooth non-teleporting mouse actions (`MoveCursorSmooth` over 12 steps for `click`, `double_click`, `right_click`, `move`, `scroll`), human mouse/keyboard interruption detection (`HumanActivityActive` + `WaitForHumanIdle`, aborting mid-glide clicks and waiting up to 22s until idle >= 2.2s before returning `interrupted_by_user` / `paused_for_user`), and cropped-window Set-of-Marks (`som_legend[:45]`) + grid `screenshot` vision identification via `qwen3.5:4b` ([tool_resolver.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/agents/tool_resolver.py)).
  - Updated `_build_desktop_guardrail()`, `_desktop_reply()`, `_stream_managed_agent()` (task discrimination vs simple math/chat, plan-first `think` flow for multi-step desktop tasks, `open_app`/`focus_window` window auto-fill into `inspect`, blocking ungrounded `(x, y)` guesses unless observed via `inspect`/`screenshot` or requested by the user, blocking cyclic/repeat action loops, and resetting repeat/failure state on `interrupted_by_user`/`paused_for_user`), [windows_operator.toml](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/agents/templates/windows_operator.toml), [ollama.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/engine/ollama.py) (`_default_num_ctx()` set to `8192`), [nim.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/engine/nim.py) & [routes.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/server/routes.py) (excluding unconfigured remote NVIDIA NIM catalog entries from `/v1/models`), [CommandPalette.tsx](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/frontend/src/components/CommandPalette.tsx) (showing only genuinely installed local models in the Installed Models tab), [store.ts](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/frontend/src/lib/store.ts) (auto-migrating cached `qwen3.5:4b-q4_K_M` / `qwen3.5:9b` settings to `qwen3.5:4b`), and [chat-actions.ts](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/frontend/src/lib/chat-actions.ts).
  - Updated [api_routes.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/server/api_routes.py) (`/v1/telemetry/stats`, `/v1/telemetry/energy` including latest persisted `gpu_temp_c`), [routes.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/src/openjarvis/server/routes.py) (`/v1/savings`), and [SystemPanel.tsx](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/frontend/src/components/Chat/SystemPanel.tsx) so Total Tokens Used, Power (W), Energy (kJ), and GPU Temp persist from `telemetry.db` across server and UI restarts instead of resetting to 0.
  - Verified on `2026-12-17` on **`qwen3.5:4b`** (`3.2 GB`, `100% GPU`, `8192` ctx, `qwen3.5:9b` removed): `/v1/models` returns only actually installed local models (`['qwen3.5:4b', 'hermes3:8b']`), `/v1/telemetry/stats`, `/v1/telemetry/energy`, and `/v1/savings` return persisted cumulative values across restarts ([test_telemetry_persistence.py](file:///C:/Users/yashv/Documents/Repos/OpenJarvis/tests/server/test_telemetry_persistence.py) + live endpoints), backend `unittest` (`31` tests), `test_task_router.py` (`5/5`), frontend `npm test` (`34` files, `203` tests) + Vite production build, direct math (`84` in `11.30s`), vision screenshot (`Four, #23, (162, 496)` in `5.88s`), and live 8-call `Windows Operator` Calculator run (`open_app` `reused: true` → `inspect` → `Clear` → `Nine` → `Multiply by` → `Seven` → `Equals` → physical `Display is 63` in **`32.84s`**). Earlier verified in the same tool set: `interrupted_by_user` pause guard and `Taskbar` inspection (`33` controls). Remaining scope: multi-step YouTube play/like/fullscreen was not re-run live in this pass.
- **`2026-12-16`**:
  - Fixed `FileExploreTool` `depth=1` listing boundaries, `[DIR]`-first sorting, `folders`/`files` counts, inferred `action`, and `AgentExecutor` `confirm_callback` wiring for Agents-page ticks.
- Fixed Windows Chrome UIA automation in `WindowsDesktopTool`: added `TogglePattern` support for YouTube Like buttons, unique-only `AutomationId` emission in `inspect`, stable DOM ordering (`$p0`–`$p3`), `--new-window` isolation for `OpenJarvis` tabs, self-window targeting block, badge/duplicate-window handling in `FindWindow`, and `web_app`→`open_url` routing.
- Improved orchestration & routing: expanded `_youtube_search_url()`, `_is_desktop_followup()`, `_desktop_reply()` (hiding recovered intermediate errors while retaining summaries and stopped-run `tool_calls`), SQLite lock resilience in `ApprovalStore`, context-cap protections (`max_tool_result_chars=1200` / live `12,000`), and execution-only prompting (no unsolicited `"how to"` tutorials) in `InputArea.tsx`, `chat-actions.ts`, and `agent_manager_routes.py`.
