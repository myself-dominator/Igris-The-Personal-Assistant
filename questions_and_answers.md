# Igris questions and answers

Project history through **30 December 2026 (IST)**. This file records why we built each part of Igris, what went wrong, the steps we took, and what the results proved. It uses the available project notes, Git history, and test and cutover reports. A **synthetic test** uses sample data or substitutes for a real service. A **live check** uses an actual process, device, or authorized account. A successful check covers the specific behavior it exercised.

## Maintenance rule

Update `questions_and_answers.md` in the same task whenever you encounter an Igris issue, failed attempt, fix, setup change, performance improvement, or useful test result. In simple English, record what happened, the known cause, the steps tried, what worked, how it was verified, and what remains open. Extend an existing question when its status changes. Keep earlier findings and omit credentials and private content. In chats and project documents, use the exact Git commit title first. Add the short hash or commit link only when it helps identify the revision.

## Contents

- [Building the local assistant](#building-the-local-assistant)
- [Making voice usable](#making-voice-usable)
- [Getting Windows and browser actions to work](#getting-windows-and-browser-actions-to-work)
- [Connecting data and delivering reminders](#connecting-data-and-delivering-reminders)
- [Making startup and recovery reliable](#making-startup-and-recovery-reliable)
- [Publishing and renaming Igris](#publishing-and-renaming-igris)
- [Remaining checks](#remaining-checks)
- [Source records](#source-records)

## Building the local assistant

### Q01. What did we start with and what did we build?

We started from the upstream OpenJarvis source. It already had a Python API, a web interface, model adapters, and a way to register tools.

1. We kept the FastAPI backend and React frontend and added the Igris behavior in the fork.
2. We ran local models through Ollama at `127.0.0.1:11434`, the API at `127.0.0.1:8000`, and the browser interface at `127.0.0.1:5173`. These addresses belong to the same computer.
3. We added Windows startup, desktop controls, local voice, personal connectors, reminders, and briefings. We used a separate desktop agent for Windows actions so regular chat could stay simple.
4. We added the Automation Workbench feed so the Workbench could show live backend state. The app's System Panel reads persisted token and device metrics so its totals can survive a service restart.

**Evidence.** The first Igris project commit is **Add Jarvis (Igris) Windows assistant** (`1bb3e435`). The later Windows cutover exercised the live API and web services. The Workbench and System Panel behavior is recorded in the repository guide.

### Q02. Why did we choose Qwen3.5 4B?

Hermes was initially configured as the default. We wanted a local model that was light enough for the laptop and could also choose tools when needed.

1. In the early comparison, Qwen3.5 4B passed a chat prompt, a calculator tool call, and an image test. The reported graphics-memory use was about 3.4 GB.
2. The previous Qwen-VL models were removed, reclaiming about 3.35 GB of disk space. Windows blocked one attempt to edit the active configuration and restart Python, so the working test model and the still-running server temporarily differed.
3. After revisiting a 9B choice, we kept `qwen3.5:4b` as the recorded default. In one simulated file task at 8,192 context tokens, Qwen listed two folders, wrote an inventory, and read it back in 58 seconds with the model unloaded between calls. Hermes 3 8B issued zero tool calls on that prompt.
4. We checked the model reported by `/v1/info` after starting the renamed backend.

**Evidence.** The cutover smoke test reported `qwen3.5:4b`. The 58-second run was one comparison under those conditions. The records do not establish that a separately requested quantization tag was the live model or that Hermes was later uninstalled.

### Q03. Why did Ollama return HTTP 400 with “Value looks like object, missing }”?

Old chat history could contain a malformed tool argument or two JSON fragments joined together. The next request carried that history back to Ollama, which rejected it.

1. We traced the error to the old tool-call field in requests to `/api/chat`.
2. We added a normalizer in the Ollama adapter to convert recoverable historical arguments into a valid object before sending the next request.
3. We capped the size of tool results added to the model's context so a very large directory listing would be less likely to overwhelm a small model.

**Evidence.** The adapter contains the repair and documents the HTTP 400 symptom. A repeat of the original live incident is absent from the available reports.

### Q04. Why did a new topic sometimes get the previous topic's answer?

When a chat moved from Dune to Doomsday, the old subject could remain in the model's working context.

1. We made a clear new named subject start a new working context while keeping the earlier conversation visible.
2. We carried forward useful intent, such as asking for a release date, when the new message changed only the subject.
3. We kept pronoun-based follow-ups, such as “What about its cast?”, on their current subject. A new named subject also stops unrelated connector queries from carrying over.

**Evidence.** The behavior is documented in the chat and routing code. A new live test of the original exchange is pending.

### Q05. How did the app stay responsive while Igris was working?

1. We kept the chat box editable during an active response. New messages wait in a per-chat queue that the user can edit or remove.
2. When a reply finishes normally, the next message in that chat starts automatically. Clicking **Stop** or encountering a stream error leaves queued messages waiting.
3. The app routes connector status, local files, desktop actions, personal research, and regular chat to the relevant code. The user can also pick the target explicitly.
4. We set a short reply style and put the result first. The normal chat can add a brief, context-specific closing and light humor where appropriate. Exact-output requests and approval prompts keep their required wording.

**Evidence.** The guide identifies the queue, routing, reply preference, and closing logic. The frontend tests discussed below cover the builds that contain these changes.

## Making voice usable

### Q06. Why did the voice begin late and feel out of sync?

Waiting for a whole answer to finish before making speech left the user reading ahead of the voice.

1. We streamed text to the screen as soon as it arrived.
2. We split speech at sentence or clause boundaries and made the first spoken piece short, around 48 characters where a suitable split exists.
3. We sent the first ready piece to Kokoro and prepared the next piece while audio was already playing. Chunk limits also keep long replies moving.
4. We removed a repeated health-probe wait when the speech backend was already ready and used `1.35×` playback in the recorded setup. A health check alone still leaves the first synthesis potentially cold.

**Evidence.** An early speech change passed 164 frontend tests. A later short Kokoro test measured about 1.5 seconds to prepare audio. That measurement covers synthesis of one test phrase. End-to-end time from live model text to audible playback remains unmeasured in the cutover report.

### Q07. How did Stop, Esc, and Resume work?

1. **Stop** or **Esc** interrupts playback and cancels queued audio for that speech run.
2. We kept the interrupted position so **Resume** could restart the current speech chunk. A chunk usually ends at a sentence or clause boundary, so resume can begin at a phrase within a sentence.
3. The transcript stays on screen during all of this. Notification playback uses completion tracking so unfinished items can remain eligible later.

**Evidence.** An early interruption and resume pass reported 167 frontend tests passing. Audible interruption and resume with the current Windows browser and audio device still need a live check.

### Q08. Why did transcription get stuck or drop quiet speech?

Several failures looked similar in the chat box. A quiet recording could miss the browser's voice threshold, the upload format could be wrong, or the native speech worker could stall.

1. We added a **Start voice command** button alongside normal dictation. Quiet audio can be transcribed into a draft for the user to review before it runs.
2. We sent the recording using the browser recorder's actual container extension. Voice activity detection still filters silence.
3. We set a 25-second server deadline and a 30-second client deadline. **Cancel transcription** or **Esc** returns the interface to idle and ignores a late reply.
4. A worker that is still finishing gets a busy response for new requests. Speech health checks run separately so the waiting worker does not tie up the API.

**Evidence.** Automated tests covered silence handling and cancellation-related behavior. One managed test session could not load the PyAV DLL, so that session could not validate live recognition or cancellation.

### Q09. How did we make local speech recognition faster and recover from CUDA errors?

1. In **Use Igris branding and speed up voice transcription** (`3b7127f9`), we used one decoding candidate and at most one alternate temperature for web voice commands. Batch and CLI transcription kept their own defaults.
2. PyAV reads an in-memory audio stream, removing the temporary recording write and delete. A retry gets a fresh stream.
3. The voice-command timer changed from 1.5 seconds to 1 second of silence after speech. The quiet-draft wait changed from 8 seconds to 6 seconds.
4. When Faster-Whisper cannot load or use CUDA libraries, it retries on the CPU. This handles failures such as a missing `cublas64_12.dll`.

**Evidence.** The missing CUDA DLL was reproduced with sample audio. Tests exercised the CPU retry and included 15 focused Faster-Whisper tests with native inference mocked at the speed-change stage. The timer changes save half a second on the normal silence wait and two seconds on the quiet-draft wait. Total speed and word accuracy on the user's microphone remain unmeasured.

### Q10. How can Igris listen when its browser tab is in the background?

1. We added a configurable shortcut in **Settings → Speech → Voice command shortcut**. The documented default is `Ctrl+Alt+I` after voice input is enabled.
2. The desktop app uses a native global shortcut. The source-based Windows setup starts `igris-voice-hotkey.ps1`, which sends the shortcut event through the local API to an eligible browser tab.
3. The browser tab needs to stay open and have microphone permission. Press again to submit early or press **Esc** to cancel. A voice-command reply can speak with text-to-speech enabled even when ordinary autoplay is off.

**Evidence.** Earlier tests covered temporary shortcut registration, local event delivery to one browser, and duplicate protection. The cutover checked hotkey registration and speech endpoints. A genuine background recording and audible reply still need a test. Windows and browsers can suspend background tabs.

### Q11. Why does the voice animation change colour?

1. We set the star and halo to a cool colour when idle, orange while generating, transcribing, or preparing speech, and red while a tool or agent runs.
2. We kept sound level tied to animation size. The colour now tells the user what the assistant is doing.
3. The listening and speaking labels continue to indicate the current voice state.

**Evidence.** The mapping is documented in the frontend guide. A visual spot check through every state on the live installation is pending.

## Getting Windows and browser actions to work

### Q12. Why did “open ChatGPT” sometimes open a website or claim success too early?

The operator needed to distinguish an installed app, a browser tab carrying the same title, and a Windows app lookup that failed.

1. We made it check existing app windows, visible taskbar targets, the Windows app catalog, and Start Menu or Desktop shortcuts.
2. The launcher waits up to 12 seconds for a matching installed-app window. A plain browser tab title or a launch request on its own gives insufficient evidence.
3. Website fallback requires a usable lookup that confirms the app is missing, plus a request that permits a website. An empty or unavailable catalog is reported separately from a confirmed miss.
4. Later clicks must use the verified window. A later observation in some other window cannot confirm an earlier uncertain action.

**Evidence.** One test reused an existing ChatGPT window. A live Calculator action showed 63 and exercised the human-input pause guard. A later ChatGPT regression run stopped in the idle guard, and a restricted Windows session returned an empty catalog. Visible ChatGPT cold launch and an end-to-end multi-step run remain pending.

### Q13. How did we stop long desktop tasks from losing their place?

1. We used a plan, action, observation, and verification loop. When an action changed the Windows interface, the next step had to use a fresh view.
2. We kept the original request, the first recorded plan, concise recent tool results, and the latest full action in the model context. We shortened older results.
3. We ran one Windows action at a time from a proposed batch. Stale coordinates lose their validity after a UI change. Named controls take priority, with fresh coordinates used when needed.
4. We preserved action results, kept completion reviews bounded, and reported uncertainty when a final result was not observed. The automation pauses for human input and uses the existing approval queue for actions that require confirmation.

**Evidence.** Scripted runs covered long-context behavior and seven file-agent tests passed in a bundled Python runtime. They exercised the design without proving that every live website or app workflow can finish.

### Q14. What happened to the YouTube story-time run?

The user asked Igris to find the latest story-time video, open it, and like it. The earlier run reached a Chrome search window and then hit a Windows action or window-inspection failure.

1. We separated YouTube-specific instructions from general desktop instructions.
2. We added a direct search path sorted by upload date for requests that ask for the latest video.
3. We improved window matching and action verification so opening a results page could be distinguished from opening the video and completing any account action.

**Evidence.** The search and control changes exist in source. The available reports contain no completed live play-and-like run.

### Q15. What caused Playwright's “Cannot switch to a different thread” error?

The error reported a mismatch between the thread that owned the synchronous browser session and the thread trying to use it.

1. The first recovery was to restart the backend and get a fresh browser session.
2. The December 16 report then recorded a public-site smoke test. Browser Operator opened the Playwright site, clicked **Docs**, verified the **Introduction | Playwright** title, and returned preview frames.
3. The current `BrowserRun` code owns a fresh browser session and sends the run's operations to one dedicated worker thread.
4. The new checkout initially had only the desktop and voice extras. During the follow-up, the `browser` extra and Playwright Chromium were installed. The report recorded a read-only browser-session check against the local Igris web app.

**Evidence.** A follow-up directory check found Playwright 1.65.1 and Chromium 1254. The read-only local browser check covers opening Igris. A fresh end-to-end Browser Operator run with multiple actions remains open.

### Q16. How did Calendar website actions become more reliable?

1. We learned to recognize the final Calendar window and account-path redirects after opening a page.
2. Explicitly dated requests can open the calendar's day view directly. Named buttons and inputs take priority over screen coordinates.
3. The agent tracks whether **Save** was actually invoked and checks the result before claiming the event was created.

**Evidence.** Synthetic tests covered routing and save detection. No live calendar event creation was used to verify this after the cutover.

### Q17. How did we avoid inaccurate folder listings and unexpected actions?

1. The file agent groups entries under their real parent and counts each folder's direct children. It supports a bounded depth and paginates long results.
2. Partial reads say what could be listed. A blocked folder does not make the visible counts look complete.
3. The chat uses the file tool's actual output for an inventory. The file agent can read or create regular files and can prepare an attachment.
4. Sensitive paths are excluded from file tools and attachments. Shell commands and certain consequential desktop actions go through the approval queue. A denial, timeout, or cancelled stream ends the waiting request.

**Evidence.** The guide and file-agent tests record the tool behavior. The later broad test run still had Windows-specific failures, as recorded in Q37.

## Connecting data and delivering reminders

### Q18. Why did Igris say it could not access Drive when Drive was connected?

A request could route to the wrong agent, or the agent could see a file name while lacking indexed text for that file.

1. We taught routing to recognize requests such as “in Drive”, “open it and tell me”, and short follow-ups that refer to a recent connector request.
2. We gave the research agent the actual list of connected sources and their indexed-item counts. Broad questions search each relevant source separately.
3. We added a live inventory path that lists Drive files by parent ID, follows pagination, and asks for a clearer path if two folders match. Directory-tree requests are bounded to three levels and 100 visited folders, with partial coverage shown explicitly.
4. We used the synced search index for document content. Google Workspace documents can be exported as text. Other formats in the documented setup supplied filename metadata only, so the app can provide a matching link while explaining why it cannot read a scanned image or find text inside it.

**Evidence.** One live retrieval test returned 4 Gmail, 5 Drive, and 5 Calendar matches for its queries. This proves specific retrieval paths worked in that test. It does not imply that every file format was indexed.

### Q19. What did we verify for Gmail, Calendar, and Drive after moving to Igris?

1. We kept the Google connectors in the local state migration. Email can be read from the Gmail REST connector, with Gmail IMAP as a separately configured fallback.
2. We checked the live source inventory in the migrated app. The cutover report recorded 8 Gmail emails, 268 Calendar events, 40 Drive files, and 10 Hacker News items. Gmail IMAP was shown separately as disconnected.
3. An empty results list and an unavailable source have different meanings. Briefings distinguish an empty inbox or calendar period from a connector that could not be reached.

**Evidence.** The counts are from the cutover report. They are observed source status at that point in time, not an account-wide count, new OAuth sign-in test, or validation of outgoing mail.

### Q20. Why should reminders survive deleting the chat that created them?

1. We stored tasks and notifications in `tasks.db`. Browser chat history lives separately in the browser's storage.
2. The scheduler polls about every 20 seconds. It tracks one-time reminders and daily reminders at an explicit IST time. If the reminder request omits a time, Igris asks for it. A daily reminder advances to its next occurrence.
3. Completing or deleting a task removes it from active lists and briefings. Permanent purging of the stored record requires its own approval.

**Evidence.** Code and synthetic tests cover independent storage and the task lifecycle. The complete live test of creating a timed reminder, deleting only its originating chat, restarting Igris, and seeing it fire still needs to be run.

### Q21. How did we set up 1 PM and 9 PM IST briefings plus sign-in speech?

1. We added a scheduler inside the API with slots at `13:00` and `21:00` IST. It keeps a record of each slot to avoid sending the same briefing twice and allows a 30-minute catch-up window.
2. Briefings collect recent email, upcoming Calendar events, and active tasks. The app feed, Windows toast, local speech, and configured self-email are separate delivery paths.
3. The Windows launcher starts a sign-in speech player after the API and web app are ready, with a 30-second wait for the desktop. Sign-in speech uses the same sources and voice preferences.
4. The personal settings store controls for voice, tone, source priority, quiet hours, and muted automatic-update topics. Explicit reminders still run for a muted topic. Preferences can be reviewed, changed, or cleared.

**Evidence.** The renamed API started with the scheduler active and reported both IST slots. The report did not observe a real sign-in trigger or both scheduled slots delivering on the updated setup.

### Q22. What happens when I ignore a reminder or Igris has already read an update?

1. An unseen reminder or briefing becomes eligible for one follow-up after 15 minutes. The app feed keeps a marker that survives reconnecting, and the service can request a Windows toast and an audible nudge.
2. Acknowledging the notification, completing the task, or deleting it stops pending repeats. The follow-up does not send another email.
3. Both sign-in and scheduled speech use the same item-level history. They mark a spoken item heard only after it finishes. Changed calendar or task details get a new item key. Interrupted items remain eligible.
4. The Windows fallback checks recent unread items for up to 10 minutes, giving the browser at least 20 seconds to claim playback. A shared claim stops both players speaking the same item. The Windows player waits for idle audio and respects quiet hours and mute filters.

**Evidence.** Tests reopened a sample task database and checked the one-time follow-up, acknowledgment, completion, and deduplication. At the missed-briefing release, eight focused backend tests passed with audio mocked. A database marker alone records a claim or follow-up and cannot confirm the toast was shown or the voice was heard.

### Q23. Why did briefing emails include read messages or old Igris emails?

1. We filtered Gmail to unread Inbox mail. The IMAP fallback uses a read-only `UNSEEN` search so checking a message keeps its unread flag.
2. We excluded both old and current Igris reminder and briefing subjects from the inbox section.
3. We generated a short HTML email and a plain-text version with the date, IST slot, and separate sections for unread mail, upcoming events, and tasks.
4. We kept the existing self-recipient and sensitive-content approval rules. A missing self-address blocks the send.

**Evidence.** Eleven focused tests passed using sample mail and verified both email versions, inbox filtering, and read-only IMAP criteria. A synthetic self-email was prepared for review only. Real email delivery and rendering remain pending. [Format Igris briefing emails and exclude read inbox mail](https://github.com/myself-dominator/Igris-as-Jarvis/commit/8806456d)

### Q24. How did we add idle check-ins without talking over other audio?

1. We made idle offers optional. They require voice output, about 15 minutes since the last interaction, inactive chat and microphone, and a two-hour cooldown.
2. Quiet hours apply. A normal spoken notification can interrupt an idle prompt.
3. Windows checks whether a playback session is active on any active output device. This probe reads playback state. A missing or failed probe suppresses the offer.
4. An unfocused open tab can qualify, subject to the browser's background limits.

**Evidence.** The local probe ran and withheld speech in the observed session. End-to-end audible idle prompts still need a live check.

### Q25. What did earlier live voice and toast checks actually prove?

1. One request returned a valid WAV for sample text. Windows SoundPlayer reported completion. The test did not establish that the user heard sound.
2. An earlier running API showed health and speech routes but lacked the task and preference routes present in the newer worktree. That service needed to be updated before the new behavior could be exercised there.
3. A live toast probe returned app-disabled and access-denied results in the managed Windows test session.
4. The later cutover checked the live app, voice endpoints, and hotkey registration. These checks show that components responded or registered.

**Evidence.** Real microphone capture, an audible voice response, a visible toast, and observed delivery at both scheduled times remain in the acceptance list.

## Making startup and recovery reliable

### Q26. Why did Igris fail to start when Windows signed in?

The user reported high CPU usage at sign-in and Igris failing to open. Earlier setup also hit an inaccessible Node executable.

1. We changed the launcher to skip inaccessible Node candidates and removed failed retries in that earlier launch path.
2. We built the frontend bundle in advance and used it at startup. This lets the normal path serve a ready build. Vite development mode is reserved for a missing bundle.
3. We registered the startup task with a 45-second sign-in delay. This gives the Windows desktop time to start.
4. A one-shot run started the web app and passed HTTP health checks. Task registration had previously returned `0x80070003`, and the managed session could not save a fallback Startup shortcut. A later Windows audit found the legacy task registered, and the cutover report verified the new task by explicitly starting it.

**Evidence.** Manual launch of the new registered task worked. CPU use during a genuine sign-in still has no before-and-after measurement. The reported 100% spike has no confirmed root cause in the available records.

### Q27. What happens if Ollama, the API, or the web app disappears?

One earlier inspection showed the API still listening while the expected Ollama and frontend ports had no listener.

1. We added a recovery monitor to the full-stack launcher.
2. It checks the three services about every 30 seconds and tries recovery after two failed checks.
3. Each service has a two-minute recovery cooldown. If a port is already in use, the launcher records the situation and leaves the owning process alone.
4. Startup and recovery events go to `%LOCALAPPDATA%\Igris\logs\startup.log`. The one-shot `run -Once` mode exits without ongoing monitoring.

**Evidence.** PowerShell parsing and five synthetic recovery checks passed. The manual cutover demonstrated startup and healthy listeners. A deliberately induced real service failure and automatic recovery remains unverified. [Recover Igris services when they stop on Windows](https://github.com/myself-dominator/Igris-as-Jarvis/commit/eecdb75e)

### Q28. Why did the giveaway or analytics invitation appear at startup?

The frontend automatically showed the inherited invitation.

1. We removed the automatic startup pop-up.
2. We left sharing controls in **Settings → Privacy → Manage sharing** and preserved saved preferences.
3. We rebuilt the Windows web bundle so the change could reach the stock Windows launch path.

**Evidence.** Type checking, 211 frontend tests, and the bundle build passed. The specific launch with a fresh browser profile was listed for separate verification. [Stop showing the giveaway dialog at startup](https://github.com/myself-dominator/Igris-as-Jarvis/commit/10171e90)

## Publishing and renaming Igris

### Q29. Why did Git publishing need a separate recovery path?

The original working folder had many staged and unstaged edits, and it had earlier been detached at **Require pushing OpenJarvis updates to GitHub Test** (`3ba57137`). The managed session could read the original Git metadata but could not write to it. The shell also had periods when it could not reach GitHub.

1. We compared local history with the fork's `Test` branch. The commit **Publish current OpenJarvis snapshot** (`134f9c3a`) was recorded as having the same tracked source tree as the detached recovery revision.
2. Some targeted changes reached `Test` separately, including **photo deleted from readme** (`a495c713`) and **Stop showing the giveaway dialog at startup** (`10171e90`).
3. We prepared the rename in an isolated checkout based on the published tip and kept the original staged and unstaged edits in place. The verified `Igris-Test-Rename.bundle` provided a portable copy of the rename commits.
4. Antigravity hit Git's “dubious ownership” check in the isolated checkout. It used a checkout-specific trust setting for that command or process, then verified the clean tree and commit.
5. The project rules record the current workflow. Commit only the task's changes on local `Test`, use a descriptive action-led message, push `git push igris Test:Test`, and verify the remote ref. If the branches diverge, preserve both histories and report it.

**Evidence.** The historical documentation and Git log record the sequence. The old checkout's own branch tip and tracking refs describe that checkout, and a remote tip requires separate verification.

During the contributor-file cleanup on 28 December 2026, Git could not write FETCH_HEAD in the managed Windows checkout. GitHub Test was one commit ahead. The cleanup was prepared against that newer GitHub revision to preserve its SDK and credit changes. The GitHub integration published the cleanup on Test, which was verified at 023e6e49. The working checkout still has read-only Git metadata. Automatic approval kept this guide local because it contains detailed operational history and the GitHub repository is public.

### Q30. Why was changing the UI name only the first step?

The early UI label said Igris while the app package, state paths, and Windows startup could still use earlier names.

1. First we updated the README, docs landing page, web title, installed web app label, about page, and promotional media. The repository kept the Apache 2.0 license and upstream attribution.
2. We made `igris` available as a CLI command. The old virtual environment still had `jarvis.exe` until a dependency sync installed the new entry point.
3. We changed the desktop product and tray name, API title, task defaults, and paths for fresh installations. Then we renamed the Python import and distribution to `igris` and the native extension to `igris_rust`.
4. We updated build, configuration, release, and deployment references and rebuilt separate web outputs. The full-stack Windows task uses `Igris`. The optional backend-only task is `Igris API` and uses the same default API port.
5. We kept compatibility readers where needed. Examples include the old timezone header, browser storage keys, and old deep-link forms. Desktop saved cloud keys are copied into the Igris-labelled credential store when first accessed. Existing state stays reachable while it is deliberately migrated.

**Evidence.** The relevant commits are **Brand the Igris fork and remove upstream demo media** (`f92d11df`), **Use Igris branding and speed up voice transcription** (`3b7127f9`), **Prepare the Igris desktop and startup rename** (`d824dc86`), and **Rename Igris packages and Windows deployment paths** (`44654f11`). The license and copyright stay alongside the Igris branding. The signed installer and live credential-copy checks remain separate.

### Q31. Why did the native build fail, and what finally fixed it?

The first native build lacked Microsoft's C/C++ linker and the Windows SDK. Rust was installed by the time of the Windows audit. The `link.exe` found in Git's Unix tools was a different program, and the original Python environment could not import its old native extension.

1. We checked Visual Studio installation with `vswhere` and checked for `link.exe`, `cl.exe`, and `rc.exe`. The first audit found no usable Microsoft tools.
2. The first WinGet install of Visual Studio 2022 Build Tools exited with code `1602`. The report associated it with a cancelled or dismissed installer/UAC step. After the user was ready, the install succeeded with the C++ workload and recommended SDK components.
3. We opened the x64 developer environment with `vcvars64.bat` and verified Microsoft's `link.exe` and `cl.exe` and the SDK's `rc.exe`.
4. We ran the locked dependency setup from the isolated checkout.

~~~powershell
uv sync --locked --extra desktop --extra voice --group desktop-native
~~~

5. We imported `igris_rust` and confirmed `RUST_AVAILABLE: True`, then tested the CLI, API, and web app using sample data and alternative ports.

**Evidence.** The native build succeeded both in the isolated checkout and again in the new live checkout. Older notes that say the linker is missing describe work before the successful installation.

### Q32. Why did the CLI name and version look different between builds?

1. We changed the Click version output to identify the command as `igris` in **Use Igris in CLI version output** (`ec85b885`).
2. The isolated environment still printed a version ending in `+g44654f11`, from **Rename Igris packages and Windows deployment paths**, after advancing to **Use Igris in CLI version output** (`ec85b885`). Its editable wheel retained previously built version metadata because `uv sync` did not reinstall that package.
3. A fresh live checkout printed `igris, version 0.0.1.dev1475+unknown.gec85b8858`. The report found that the fork did not include the upstream `v*` tags that the version tool used for release numbering.

**Evidence.** Both commands ran successfully and displayed the Igris name. The fresh version included the expected source hash. A formal version/tag scheme for published Igris releases was not verified.

### Q33. Why did the frontend build hit `EBADENGINE`?

The installed global npm was `10.9.9`. The project's frontend required npm `>=11.19.0 <13`.

1. We ran the project-compatible npm version through `npx` and installed the lockfile's packages.
2. From `frontend` we built the backend's static web app and the separate Windows startup bundle.

~~~powershell
npx --yes npm@11.19.0 ci
npx --yes npm@11.19.0 run build
node node_modules/vite/bin/vite.js build --outDir .igris-web
~~~

3. We checked each bundle's expected output. The backend serves its static bundle from `src/igris/server/static`. The Windows launcher serves `frontend/.igris-web` on port 5173 and proxies API calls.
4. The build changed tracked `frontend/tsconfig.tsbuildinfo` in the live checkout. This is generated TypeScript build information. It was left uncommitted during the cutover.

**Evidence.** Both builds passed. The synthetic app returned HTTP 200 for the title page, `/health`, and `/v1/info` through both the API and web proxy. Temporary test ports `18000` and `15173` were freed afterward.

### Q34. How did we move the Windows installation and its data safely?

1. We cloned the published `Test` build into `%USERPROFILE%\Documents\Repos\Igris` at **Use Igris in CLI version output** (`ec85b885`) and created a new `.venv` there. This makes installed scripts and package metadata point to the new checkout.
2. We built both web bundles and ran the sample-data smoke tests before stopping the live Igris processes.
3. We exported the old scheduled task to `%LOCALAPPDATA%\Igris\rollback\Igris-OpenJarvis-task.xml`. We stopped the old launcher, API, web app, and hotkey relay. Ports 8000 and 5173 were free. Ollama was intentionally left running.
4. In the new checkout, we ran the verified copy procedure.

~~~powershell
.\.venv\Scripts\python.exe .\deploy\windows\migrate-igris-state.py --apply
~~~

5. The script copied `%USERPROFILE%\.openjarvis` into `%USERPROFILE%\.igris`, checked SQLite databases and copied files, and reported **38 migrated files verified**. It refuses to overwrite an existing destination. The live app later created extra database and runtime files in the new directory.
6. We protected the original checkout, its working changes, the previous state folder, and the task export for rollback. A before-cutover test deliberately supplied a corrupt sample database. The script stopped, cleaned up its temporary copy, and preserved the source.
7. The web URL stayed `http://127.0.0.1:5173/` because browser storage is tied to the scheme, hostname, and port. Using the regular browser profile at that same address lets the app recover the previous browser-side settings and history. Server-side state uses the new data folder.

**Evidence.** The live cutover report confirmed the new checkout, the new state path, and the verified copy. The engineering manual records that the migrated app and connector status were checked. A complete review of saved chats and preferences in the user's regular browser profile remains pending.

### Q35. Which Windows task starts Igris now, and why did the browser stay closed?

1. The cutover registered the full-stack task by running `.\deploy\windows\igris-startup.ps1 install -RegisterOnly` from the new checkout.
2. Task `Igris` became enabled and pointed at the new launcher. The old `Igris-OpenJarvis` task was disabled. Starting `Igris` manually produced the new API, the prebuilt web frontend, and the local hotkey process.
3. The old task used `-OpenBrowser` and the new task registration left out that switch. Starting the stack in the background explains why the browser did not open.
4. The follow-up report recorded re-registering the new checkout with `.\deploy\windows\igris-startup.ps1 install -RegisterOnly -OpenBrowser`. It confirmed that the `Igris` task action includes `-OpenBrowser` and that the legacy task remains disabled.

**Evidence.** The initial cutover verified manual startup. The follow-up verified the changed task action without signing out or restarting. Browser opening at an actual Windows sign-in and CPU use at that moment still need observation.

### Q36. Why did we keep rollback files after the rename?

Keeping the original checkout and state makes it possible to restore a known working setup while live acceptance checks continue.

1. We kept the old source tree, the old data directory, the exported scheduled task, and the rename bundle.
2. The rollback plan is to stop the new stack and avoid running both launchers on the same ports. Protect data created after migration before restoring the previous startup task and state.
3. Then verify the old frontend, API, and data path. Both copies can contain personal data and belong in their local protected locations.
4. The cleanup decision follows verification of the regular browser profile, background voice, toast, real sign-in, and both scheduled briefings.

**Evidence.** The cutover report records that the rollback items were retained. The corrupt sample-database test covered an early migration failure. A full live rollback drill was not part of the cutover.

### Q37. What did the test results cover, and what went wrong in the large backend run?

1. Early changes were checked with focused tests and builds. The first rename stages recorded 211 frontend tests, and the full rename recorded 212 frontend tests and 67 focused Python tests. PowerShell parsed, both web bundles built, and sample-data migration was tested.
2. Windows returned access denied when a previous managed session tried to start the project virtual environment. That session used an isolated Python 3.12 runtime, the locked test dependencies, and a Rust extension built from copied source.
3. The broad run reported **10,032 passed, 96 failed, 159 skipped, and one collection error**. Windows-versus-POSIX assumptions, tool registry changes, and Ollama context expectations were among the failures. Live or credential-dependent cases were outside the run.
4. A targeted rerun after restoring test fixtures and making the Rust extension reachable by subprocesses reported **123 passed and one failed**. The remaining managed ChatGPT test reached the Windows idle guard and returned `paused_for_user`. The fixture's reload could also replace the patched tool class.

**Evidence.** These are different runs with different scope. The complete backend suite did not pass. The later native build and synthetic HTTP checks verified the renamed install path and selected workflows.

### Q38. Was the packaged Windows desktop installer built and tested?

1. We configured Tauri to use the Igris product name and `com.igris.desktop`. It uses Igris release settings and accepts compatibility paths for upgrades.
2. The Tauri frontend built. The installer build got as far as Cargo, which could not download a Tauri dependency from `index.crates.io` in the restricted shell. No Windows installer was produced in that attempt.
3. The working live installation runs from source through the Windows scheduled task. It includes the built `igris_rust` extension, whose build succeeded independently of Tauri packaging.
4. Release configuration points to the fork's update feed and matching signing settings. A packaged install, tray action, `igris://` registration, key migration, and a signed upgrade require a release build and a real installer test.

**Evidence.** The native Python extension and source-based live install worked. The remaining checks concern the separately packaged desktop product.

### Q39. Which rename commits reached GitHub?

1. The isolated branch reached **Rename Igris packages and Windows deployment paths** (`44654f11`), followed by **Use Igris in CLI version output** (`ec85b885`).
2. After the native tests passed, Antigravity pushed **Use Igris in CLI version output** (`ec85b885`) to `Test` and checked the remote branch. The live checkout was built from that revision.
3. The later documentation-only update, **Document the Igris Windows cutover** (`cf2c58f7`), reached GitHub `Test`. The local live checkout still showed **Use Igris in CLI version output** (`ec85b885`) during the follow-up read.

**Evidence.** The GitHub `Test` branch returned **Document the Igris Windows cutover** (`cf2c58f7`) as its tip during the follow-up check. [GitHub Test](https://github.com/myself-dominator/Igris-as-Jarvis/tree/Test)

### Q40. How did Test reach Master without moving feature work to Master?

Master had one unique commit that disabled the scheduled clone-tracking job. GitHub reported that Test and Master could be merged without conflicts. The Bash installer job initially failed because its fixture created a fake jarvis executable while the installer was calling igris. **Fix the Igris CLI name in Bash installer tests** (b54e9ec6) corrected the fixture on Test. Bash, three Linux jobs, and Intel macOS passed before the merge. One macOS job was still queued.

GitHub confirmed **Merge Test into Master** (16ef247a), and the Master-only workflow edit survived. New feature commits continue on Test. The Windows connection briefly dropped before Antigravity and live feature tests could start.
### Q41. How do file edits and background activity watches work?

The Files & Share and Windows agents can now use the existing unified-diff tool for targeted changes. Chat routes named text-file edits to the file agent. The managed route uses the file allowlist and asks the model to read the file before applying a patch and read it again afterward.

Igris saves YouTube upload, Telegram channel, and personal Telegram sender watches in its task database. A separate background worker polls the selected sources while the service is running. The database rejects activity older than the saved watch and keeps stable notification IDs so repeated polling or a restart does not repeat an alert. A matched Telegram private message produces a sender-only notification without copying message content or sending email. Antigravity implemented the personal account adapter and local sign-in. Codex integrated polling, notifications, routing, and tests.

The first backend test attempt hit protected dependencies in the existing Windows virtual environment. A separate verification environment allowed the synthetic tests to run. All 213 frontend tests and 137 focused Python tests passed. The production frontend build and type check passed. Thirty-six symlink-specific cases were skipped because the Windows session could not create symlinks. The running model selected the correct watch action for synthetic YouTube and personal Telegram prompts. The YouTube endpoint returned a valid empty Atom feed for the sampled channels, so a real upload alert was not observed. Real Telegram delivery still requires the local account sign-in and an opted-in sender or channel. The managed session could not restart the live backend because an existing Torch dependency is unreadable here. **Enable targeted file edits and activity alerts** (554d4262) was verified on Test. Master remains at **Merge Test into Master** (16ef247a). The refreshed production bundle was served by the live web endpoint. The Windows toast helper reported one synthetic alert dispatched. No real chat, reminder, or Telegram account was changed in verification. The Notion update was blocked by automatic review because this task authorized the local Q&A and did not explicitly approve that external update.
### Q42. Why did Telegram sign-in report that a target could not be resolved?

The error appeared after the phone-number prompt, before Telegram sent a code. Igris had no saved Telegram session. The API restart was healthy and the activity-watch table existed in the running installation's tasks database.

The login and polling paths shared a client configured with zero request retries. A simulated Telegram data-center redirect showed that login needs another request after the switch. The CLI also treated provider value errors during login as missing watch targets, which hid the stage that failed. Login now has bounded retries, keeps the returned code challenge, validates the international number format, and shows a login-specific error. The watch poller retains its existing retry behavior.

Verification passed 47 focused Python tests with 69 passing subtests. An offline test using the installed Telethon library confirmed that it followed a simulated redirect and returned the code challenge. The user confirmed that the updated CLI authorized their Telegram session. The local status check reported a ready session, the API returned HTTP 200, and no Telegram watch was saved yet. The running API advertises the watch actions. **Repair Telegram login after data center redirects** (a6d3893b) was verified on Test. Automatic review blocked including the operational guide in that public update, so the guide and this Q&A were updated locally. Live alert verification still needs a channel or sender selected by the user.

### Q43. Did the first live Telegram channel watches work?

Igris saved the three channels requested in chat to the live task database. Its background poller checked all three using the authorized personal Telegram account, and all three checks succeeded. Watches start with activity posted after creation. No new post alert was recorded during the initial checks.

### Q44. Why did Telegram alerts and announcements arrive late?

Telegram and YouTube used the same polling loop. Slow feed requests could delay Telegram checks. Automatic speech also had a 20-second grace period and woke on another timer. Telegram now has its own 15-second polling target, with account backoff kept in place. The service wakes the speech worker as soon as a new eligible alert is stored. Optional email runs after desktop and inbox delivery. Busy audio and quiet hours still control whether speech can play. Source polling, the desktop notification service, and speech generation each still contribute to live timing.

The synthetic checks delivered a Telegram alert while a YouTube request was blocked and woke speech before optional email finished. All 82 focused Python tests and 80 subtests passed. Live delivery time still needs a measurement on the running desktop.

A separate run over 20 sample alerts reached the mocked playback call in a median of 16 ms. This measures Igris dispatch and excludes network polling and audio generation. The reloaded Windows service answered its health, watch, and notifications endpoints. Real sender delivery and native click-through still require a live test.

### Q45. Can Igris remove the Apache 2.0 license and the OpenJarvis line?

The public project can credit Yashvant as the sole Igris maintainer. The legal notice can identify the upstream project with a short heading and its copyright. A distribution that still uses source under Apache 2.0 must meet its redistribution terms, including keeping the applicable license and attribution. A separate grant from the necessary rights holders, or an independently written replacement for all inherited copyrighted material, could change the requirements for future versions.

### Q46. How will testing and publishing work with Master and Test?

Develop and commit on Test. Keep the Q&A file up to date with each change. Review and verify the Test changes before merging to Master. Ordinary Dependabot version PRs are disabled in the configuration. GitHub handles security update PRs separately. The desktop PR workflow builds a Linux Debian package and inspects its metadata, executable, and legal notices. A passing build covers packaging. Desktop runtime behavior needs its own test on Linux.

PR #16 passed the Ubuntu 22.04 Debian package check and the Windows ARM64 installer build. The wider CI run caught a stale Bash installer stub that created a binary named `jarvis` even though the installer expects `igris`. The original tested fixture changes were restored from history. The new revision still needs the hosted Bash check. Dependency audits and additional CI failures are tracked in issue #17.

The eight old dependency PRs were reviewed and closed. Their bundles either mixed unverified upgrades or failed to address the current audit results. GitHub lists only `Master` and `Test`. Targeted dependency updates went through Test. The Bash workflow now runs for both branches. Separate fixes kept the existing access requirements for Igris tools and corrected installer tests to use the Test release branch and current tool names. A Windows test also reproduced and verified the fix for a shallow local repository with spaces in its `file:` URL. The focused verification passed 239 tests and skipped 15 platform-specific cases. PR #16 remains the record for the full CI checks.

The Python 3.11 CI runner could not import the background file routes because a job title used a backslash inside an f-string expression. The routes now find the filename first. Python 3.11 parsed all 720 source modules, and 20 file job, task, and briefing tests passed.

Dependabot PRs `#2`–`#9` were closed without merge and their remote branches were deleted so only `Master` and `Test` remain. Safe lockfile-only updates cleared all frontend audit findings (`es-toolkit` `1.54.0`, `hast-util-from-html` `2.1.0`, `parse5` `8.1.1`, `entities` `9.0.0`, `semver` `6.3.2`) and `ujson` (`6.1.0` in `uv.lock`) while keeping all audit gates intact. Clean disposable `npm@11.19.0 ci`, `check-audit.mjs` (0 vulnerabilities, 5/5 policy tests), 218 frontend tests, `tsc --noEmit`, `vite build`, and `uv lock --check` passed. `Frontend CI` and `Bash tests` passed on GitHub after the follow-up commits.

Defensive Semgrep fixes (no suppressions) replaced `xml.etree.ElementTree` in `activity_watches.py` with `defusedxml.ElementTree` (`defusedxml==0.7.1`), replaced `ElementTree` serialization in `windows_toast.py` with explicit XML escaping, and hardened `dry_run.py` to resolve System32 via `GetSystemDirectoryW` with a minimal allowlisted environment and explicit `subprocess.run(..., shell=False)`. Compatible desktop Rust lockfile updates moved `zbus` `5.16.0` → `5.19.1`, `zbus` `6.3.0` → `6.9.0`, and `field-offset` `0.3.6` → `0.3.8`. Verification passed 46/46 focused Python tests, explicit toast XML and XXE blocking checks, `uv lock --check`, and 51/51 desktop `cargo test --locked` checks. Blocking advisories without a compatible patched release remain enforced: `pillow==13.0.0` (`GHSA-rr9w-vmjp-9cg9`, no patch), `transformers==5.17.0` (`GHSA-p9cj-vqc4-6qf6` patched in `5.25.0`, blocked by `datasets==5.0.1`, pinned `litellm==1.109.1`, and `tokenizers==0.23.2` capping `huggingface-hub<2.0`), and `eventsource-stream==0.2.3` (`RUSTSEC-2026-0733`, latest on crates.io under `rig-core 0.31.0`, no patched release).

An independent run exercised the XML and dry-run changes against the existing activity and background-task fixtures. It passed 55 tests and 11 subtests. The changed modules also passed the Python 3.11 syntax check.

The desktop lockfile upgrade made three old Cargo audit exceptions stale. Removing the entries allowed the CI configuration generator to run against both Rust lockfiles. The updated dependencies remain subject to the audit.

### Q47. Can I import YouTube subscriptions directly and see Igris activity on my phone?

Activity Tracking now has a file chooser next to the paste box. After selecting `subscriptions.csv`, confirm the preview and press **Import**. The dark interface adjusts to narrow portrait and landscape screens.

The PC can issue a five-minute, one-use code at `/companion`. A phone uses the code over private HTTPS to read task titles, job status and notification titles from the same backend. The PC can revoke paired devices. Chat history remains in each browser profile. Desktop automation permissions stay on the PC. Tests checked pairing, reuse rejection, revocation, and shared data. A real phone still needs a private HTTPS connection to the PC.

Antigravity confirmed that the dark layout and CSV picker were live on both local web entry points. It also removed unused Hermes 8B from Ollama after checking the saved agents and active model. Qwen remains the local default.

### Q48. Why did Windows still reject the sender bridge after Developer Mode was enabled?

The interactive Windows account reached AppX registration, but the deployment service reported a missing extension DLL. Unrelated packages produced the same AppX error. Igris itself successfully dispatched a silent synthetic Windows toast. Real incoming WhatsApp and Instagram alerts still need the bridge package registration, Windows consent, and an incoming message test.

In the follow-up live verification on `Test` (`369893f8`), `/health`, `/companion`, and the CSV chooser passed on loopback (`127.0.0.1:8000` and `127.0.0.1:5173`), but launching the built `igris-desktop.exe` exited immediately on a `tauri_plugin_updater` configuration panic because `frontend/src-tauri/tauri.conf.json` no longer defines `plugins.updater` while `frontend/src-tauri/src/lib.rs` still registers the plugin unconditionally. Fixing that plugin setup and rebuilding the executable will unblock the native click-through test. The approved `DISM /CheckHealth`, `DISM /ScanHealth`, and `sfc /verifyonly` checks still need an elevated Administrator prompt (the agent session was non-elevated; read-only WER logs separately noted `WindowsWcpOtherFailure3` / `c0070306` in `delta_library.cpp`).

### Q49. Why did Frontend CI run 52679186528 fail after pushing `Test`?

`npm audit` flagged transitive dev dependency `minimatch` `11.0.10` under `glob@14.0.7` for `GHSA-p9q2-3w37-w9wr` (moderate CPU DoS, patched in `11.0.25`, tracked in issue `#17`). Running `npm@11.19.0 update minimatch` updated only `minimatch` to `11.0.31` and its two required dependencies (`@isaacs/nonrecursive-glob-match` `1.1.14`, `brace-expansion` `5.1.6`) without changing unrelated packages or weakening `check-audit.mjs`. Verification passed with 0 audit vulnerabilities, 5/5 audit policy tests, 219/219 Vitest tests, `tsc --noEmit`, and a clean disposable Vite production build. `Master` remains gated on the unpatched Pillow, Transformers, and `eventsource-stream` advisories.

## Remaining checks

| Check | Evidence so far | What would close it |
| --- | --- | --- |
| Windows sign-in and the earlier CPU spike | New task started manually and the follow-up verified its `-OpenBrowser` action | At the next normal sign-in, observe the task, browser launch, service health, and CPU use |
| Browser profile and restored data | Live state path and sample of migrated connector status checked | At the existing URL and in the regular browser profile, review expected saved chats, settings, and preferences |
| Microphone, background shortcut, speech, and idle prompt | Endpoints, shortcut registration, test WAV and audio probe checked separately | Test a quiet utterance, an unfocused shortcut, audible speech, Stop/Resume, and an eligible idle prompt |
| Toast and actual timed reminders | Persistence, repeat rules, and schedule configuration checked in code or with sample data | Use one synthetic reminder to verify delivery after deleting its origin chat and restarting. Observe the toast and the one-time repeat |
| 1 PM and 9 PM IST delivery, sign-in speech, and real email rendering | Both configured slots observed. Earlier email tests used sample data | Observe the two scheduled windows and the next normal sign-in. Check delivery channels actually enabled for the account |
| Browser Operator after cutover | Playwright and Chromium were installed. The follow-up reported a read-only local-app browser check | Run an end-to-end Browser Operator check with harmless navigation and an observed click |
| Native Windows app and multi-step automation | Existing ChatGPT window, Calculator, and scripted cases exercised | Verify a cold installed-app launch and a benign multi-step run through the live service. Any account action requires separate authorization and verification |
| Google Drive content limitations | Source inventory and sample retrieval worked | A format-specific check distinguishes exported text from filename-only entries. Live listings already handle paging and partial coverage |
| Recovery after real failure | Five synthetic recovery checks passed | In a maintenance window, stop an owned Igris service, then verify its recovery and the logs |
| Packaged Windows release and signed updates | Tauri frontend and native extension built. Cargo download blocked the installer | Build and install the package, exercise tray and deep links, verify saved-key migration with a test credential, and test a signed update |
| Final retirement of legacy items | Old task disabled and rollback files retained | Review the remaining live checks and the rollback copy before deciding whether to remove it |

## Source records

- Repository guide and the Windows deployment instructions. Earlier entries describe what was known at that time. The cutover report supersedes the older missing-toolchain and old-path status. [Igris.md](https://github.com/myself-dominator/Igris-as-Jarvis/blob/Test/Igris.md) · [Windows deployment](https://github.com/myself-dominator/Igris-as-Jarvis/blob/Test/deploy/windows/README.md)
- Igris engineering manual, including build steps, change log, and the recorded results of the Windows switch. [Igris engineering manual](https://app.notion.com/p/4414f73f72fd81c2918bd7aff9e2abb2)
- Project history on GitHub `Test` and the source commits for the published rename. [GitHub Test](https://github.com/myself-dominator/Igris-as-Jarvis/tree/Test) · [Rename Igris packages and Windows deployment paths](https://github.com/myself-dominator/Igris-as-Jarvis/commit/44654f11) · [Use Igris in CLI version output](https://github.com/myself-dominator/Igris-as-Jarvis/commit/ec85b885865604b6da89b6c8043186d057a693c9)
- Igris project conversations and test reports, including the December 16 model and browser checks, December 20 tool-use comparison, December 25–27 fixes, and the December 28 IST live cutover report.

## What changed in build 1.27.33.1?

Public README and installer commands use `Master`, and the README maps each part of the source tree. Settings and the CLI share a four-part build number. The right panel no longer displays GPU temperature. The native app starts without an updater configuration, while signed release configurations can enable it. The companion route bypasses the main web app’s service worker navigation fallback.

YouTube upload alerts now identify the publisher. If the channel feed responds with HTTP 503 and omits a retry interval, Igris tries the corresponding public uploads playlist. If YouTube remains unavailable or sends a retry interval, that watch backs off. Automated fixtures cover fallback and the named alert. Live feeds can still fail upstream.

Use “run WinGet updates” for the direct Windows workflow and “dry run Linux package updates” for a package preview. Actual Linux upgrades require opt-in and existing package-management privileges. The Approve button queues an update once. Tests use synthetic package runners, so installed applications and native Linux desktop behavior need separate live verification. GitHub built a Debian desktop package and passed source installer checks on Ubuntu 22.04, Ubuntu 24.04 and Fedora 40 for the preceding Test snapshot.

## What changed in build 1.27.33.2?

Public `igris self-update` now defaults to `https://github.com/myself-dominator/Igris-The-Personal-Assistant.git@Master`, matching the public installers. Existing editable checkouts on `Master` or `Test` update along their own branch (`git pull --ff-only`), while detached HEAD or unknown branches stop safely without fetching, pulling, or reinstalling. The five Linux CI fixture failures on `df96efbd` were also fixed (`Master` fixture branch in `test_version_history.py`, mocked WinGet lookup on Linux in `test_cross_platform_app_updates.py`, and pre-populating registries before patching `windows_desktop` in `test_desktop_orchestration.py`). PR `#16` remains open while upstream dependency advisories remain unpatched.

## What changed in the 1.27.33.3 candidate?

The local Igris profile has a one-line rename command and shared chat history. Existing transcripts import from each browser profile/origin when that client reaches the updated backend. Browser-only audio URLs are omitted from shared history, and old clients cannot resurrect deleted conversations. The native shell can attach to an existing local server before it looks for source, a Python environment or a running inference engine.

The installer `.exe` supplies the desktop UI. A compatible backend and inference engine still have to exist somewhere. The repo is used for source-based backend installation, building, development, and repair. A future signed backend bundle could remove the routine clone for desktop users.

TypeScript, 224 frontend tests and the production build passed. The Windows Rust desktop suite passed 51 tests. Antigravity's focused Python suite passed 132 tests and 55 subtests. Antigravity verified shared history and rename between independent browser sessions and confirmed an old import cannot restore deleted chats. The native MSI unpacked and its desktop executable launched with the existing server. The signed release and switch to the desktop app as the default remain pending. A Windows source build can be packaged with `npm run tauri -- build` from `frontend` once Tauri's prerequisites are installed. It can connect to the existing Igris backend. See [desktop build instructions](README.md#desktop-build).

Asking “what’s the update about Igris?” returns the running build without a model or operating-system upgrade. The two red stars are shared across the desktop and browser icons. Unheard notifications remain eligible while audio is busy and retry every five seconds. Nine focused notification tests passed with mock playback. The frontend entry asset is about 31% smaller in the production build.

Antigravity verified Windows AppX bridge registration after installing the signed Microsoft App Runtime. The WinGet preview passed. A synthetic alert reached Windows Notification Center and the desktop protocol opened its exact notification. The busy-audio test deferred speech and scheduled a retry. Antigravity verified audible playback in an isolated Windows session. A Notification Center click opened and acknowledged the matching item. A separate silent native banner appeared at the upper-right on this PC with Do Not Disturb off. Igris acknowledged the exact banner notification, and both synthetic rows were removed after testing. Incoming WhatsApp and Instagram messages remain unverified. The live Igris-approved WinGet job completed with exit 0 in 123 seconds. 7-Zip and Teams reached the advertised versions. Adobe Express Photos changed from `6.11.0.0` to `6.11.11.0` after a successful installer run. WinGet still offers the Adobe catalog entry `2026.1202.658.0`. PowerToys was already current when the job started. Antigravity verified a real Igris-approved APT upgrade in a disposable Debian 13 WSL2 guest. All 58 available upgrades installed and a reused approval was rejected. [Linux service deployment](docs/deployment/systemd.md)

The candidate uses Igris's existing inference engines for native agent completions. In a disposable environment, both Rust advisory and source checks passed with cargo-deny 0.21.0, as did all seven Linux desktop D-Bus tests. The Python lockfile audit covered 323 packages with zero unaccepted findings. Eight screenshot tests passed, and Antigravity verified mss and scrot capture on a virtual Linux display. macOS capture was tested with fixtures. Antigravity verified the Windows x64 NSIS Start Menu shortcut and native launch, and extracted an x64 MSI to inspect its files and shortcut table. The Debian 13 guest passed 52 desktop Rust tests and built an unsigned amd64 `.deb`. Its executable, launcher, legal files, and dependencies passed inspection. The signed release still needs its own checks. The integrated candidate passes repository-wide Ruff lint and formatting checks. Strict Semgrep CI gives each rule up to 60 seconds. The final Master-baseline scan passed with zero new findings and zero errors. Seventy-six focused Python tests and 20 subtests passed. The final isolated Linux runs on Python 3.11 and 3.12 each passed 10,435 tests and 143 subtests, with 90 skips. A separate run exposed a race on the SQLite approval connection. The fix serializes connection access, keeps claim readback in the same transaction, and has focused concurrency regressions. The Rust backend passed strict Clippy and 442 workspace tests. Final GitHub `Test` checks remain open. [Approval race](https://github.com/myself-dominator/Igris-The-Personal-Assistant/issues/28) A mocked outbound email approval proved the fix records the completed state after a successful send. The existing Windows desktop PowerShell program now ships as an editable package resource. Its packaged bytes matched the previous inline version, and the Windows desktop action tests passed. [Tracking issue](https://github.com/myself-dominator/Igris-The-Personal-Assistant/issues/27)

### Why did Igris defer speech when speakers were silent ([issue #12](https://github.com/myself-dominator/Igris-The-Personal-Assistant/issues/12))?

Lively Wallpaper kept an audio session open while its output was silent. Both the Rust probe and its PowerShell fallback now sample endpoint and session levels for 440 ms when an audio session is active. They allow an announcement after sustained silence and defer when playback is detected or the readings are unavailable. The idle fast path has no added delay. Antigravity verified one audible announcement, and all 16 probes during real playback correctly reported busy.

## What changed in build 1.27.33.4?

After pushing `70e2d6f0` to `Test`, every backend, Rust, security (Bandit, Semgrep with `--timeout 60`, Python and Rust advisories), Linux `.deb` validation, Bash, installer matrix, and Windows Python `3.12`/`3.13` check passed, while both `Frontend CI` runs (`52953312026`, `52953316973`) failed on four newly published `glob <15.0.14` advisories (`GHSA-c2rc-mfgr-7g6v`, `GHSA-hp5p-9wvv-f553`, `GHSA-ph72-6qx5-m2gq`, `GHSA-w4g8-mp59-hhc3`) under `vite-plugin-pwa@2.0.0` → `workbox-build@7.4.1` ([issue #17](https://github.com/myself-dominator/Igris-The-Personal-Assistant/issues/17)). Because both upstream packages are already at their latest release and `workbox-build` calls only `globSync`, the existing scoped override in `frontend/package.json` moved from `"^14.0.4"` to `"^15.0.14"` (requiring Node `20 || >=22`, matching our `>=22.22` engine floor), resolving `glob@15.0.20`, `minimatch@11.0.31`, and `path-scurry@4.1.8` in `frontend/package-lock.json`. Clean isolated checks on Node `22.24.0` / npm `11.19.0` passed `npm ci` (`564` packages), live `npm audit --audit-level=low` (`0` vulnerabilities), `npx tsc --noEmit`, `224/224` frontend tests, and the production build (`sw.js` precached all `33` entries including `index.html`, `igris-mark.svg`, JS assets, and the web manifest). `src/igris/VERSION` moved to `1.27.33.4`; issue `#17` and PR `#16` remain open pending remote checks on the new `Test` head.

## When can Igris notify me about Claude, Antigravity, and Codex quota resets?

Build 1.27.33.3 has no quota-reset connector. This is planned after the verified Master merge. The proposed sources are the Claude Code status line, Antigravity's documented usage command, and the Codex App Server's rate-limit data. An enabled provider would use its reported reset time and add one Igris notification per tracked quota window.

## Is there a free option to run Igris around the clock?

Oracle Cloud's Always Free Ampere A1 is a possible Linux host when it is available in your home region. Oracle can reclaim idle instances. Check Linux ARM64 package compatibility and keep backups before relying on it. A server can run scheduled work while the Windows PC is off. Windows tools and local speaker playback need the Windows session. See [the Linux deployment guide](docs/deployment/systemd.md).
## How does Igris 1.27.33.5 handle a notification backlog?

When the speaker becomes available, Igris combines three or more ordinary
unheard alerts into one short announcement. Each alert stays in the bell.
Important alerts and reminders can still speak individually. Turn on the
media-pause option in Personal Preferences to let important announcements
briefly pause a supported player. Chat and alerts share one playback lease
across the browser and native app when they use the same backend.

## How do the app, browser, and phone share a profile?

As of 1.27.33.6, chat opens in Igris Desktop. It loads history from its
backend. Existing browser profiles stay on disk and do not need to be
imported. The paired phone companion currently shows activity. Native
Android history and separate-user sync follow the
[device sync roadmap](docs/deployment/device-sync.md).

## What is the igris-qa-apt-20261230 Linux environment?

It is a disposable Debian 13 WSL2 guest created for release testing. Igris
installed 58 real APT upgrades there without changing the host's packages, and
the guest is still used for Linux verification. It is separate from the Igris
desktop app and is unnecessary for day-to-day use.

## What was verified and what stays open for Igris 1.27.33.5?

Local verification passed locked Ruff `0.17.5` (`10/10` Python files),
`72` focused Python `3.12` tests (`4` skipped, `7` subtests passed, covering
native PipeWire/PulseAudio, chat history, backlog digest, audio lease, media
controls, and voice routes), TypeScript, all `228` Vitest tests (`40/40`
files), and the production Vite build (`precache 33 entries`). Static Windows
WinRT enumeration passed read-only with SHA-256 session fingerprinting and
environment-passed base64 IDs (zero PowerShell source interpolation), and an
isolated WSL2 disposable D-Bus fake MPRIS player passed a `Pause`/`Play`
round-trip via `busctl`. `desktop.yml` YAML parsed cleanly, local NSIS `7z`
inspection confirmed `igris-desktop.exe`, `legal/LICENSE`, and `legal/NOTICE`,
and the local Linux `.deb` confirmed `Exec=igris-desktop %U` with zero missing
`ldd` libraries. Real WhatsApp/Instagram user-message delivery (pending
selected senders and actual messages), live Windows player pause/resume, and
signed installers remain unverified. All six GitHub workflows passed for
Test commit `83c6b1273afcdf672c06d2f05b0a1abe5a0f1279`.

## How do I open Igris 1.27.33.6 and review its activity?

Open **Igris** from Start on Windows or the application menu on Linux.
`igris gui` launches the installed app. After first-time model setup, the
desktop shell can start its local managed backend or use the one that is
already running. Use the bell for notifications, approvals, scheduled tasks,
and background jobs. Start with the native app installer and a compatible
backend. A repository checkout is useful for building or editing Igris.

In **Logs**, choose **7D** or **30D** for desktop activity. In **Data Sources
→ Memory**, choose **Add memory** to save a preference or note. The small
memory count refers to indexed entries, which may be chunks of a larger
document. Telegram's **Messaging Channels** card checks the server-side bot
connection after you complete the [private chat setup](docs/user-guide/channels.md#telegram-private-chat).

The development checks cover the TypeScript build, frontend tests, native
entry logic, and Windows startup script syntax. Pre-push verification for
`1.27.33.6` passed locked Ruff `0.17.5` (`15/15` Python files), `180`
focused Debian Python `3.12` tests (`4` skipped, including desktop entry,
routes, channels, packaging, GUI CLI, notification center, briefings, voice,
approvals, chat history, and Linux audio), clean `npm@11.19.0 ci` (`0` audit
vulnerabilities), `41/41` Vitest files (`232/232` tests),
`npm run build:tauri` (`89` files), and existing `.deb` launcher/`ldd`
checks. Source links now reject custom ports, credentials, redirect/auth
paths, and non-YouTube/Telegram hosts; the bell footer shows `Igris Desktop`
with the Desktop alerts toggle; and tone samples can play opt-in through
leased TTS. The approved Windows Notification Bridge (`PID 17592`) was
restored with a fresh `+10.09s` metadata-only heartbeat (`supported_ready`,
`0` watched senders). Portrait/landscape live browser click smoke (no cached
Chromium in WSL2), the live sender tracker (pending selected senders and
actual messages), Android pairing, signed installers, and real audio
interruption/recovery remain separate checks.

## Do I need to download Igris again when it updates?

The unsigned Windows and Linux Test previews use a manual desktop upgrade.
Download a new installer when you want to update that desktop build. A
backend-only update can keep the installed desktop app if the backend remains
compatible. The displayed four-part Igris build number is separate from the
desktop installer's release version.

A signed stable build with its updater configured checks on launch and every
30 minutes. When a newer stable desktop release is available, the app offers
to download and install it. Restart the app after installation when prompted.
An unsigned preview requires a one-time manual upgrade to move onto that signed
channel. See the [desktop updater guide](docs/desktop-auto-update.md).

## Why did Windows say Igris could not start with a blank exit code?

The launcher can finish before the detached backend is ready. On the
reported run, the server registered after the warning and later answered
its health checks with HTTP 200. Igris 1.27.33.8 waits for the API for up to
120 seconds and reports a clear timeout. The new behavior was checked with
simulated delayed readiness and a timeout.

## How do I read, summarize, or trash mail in Igris?

Connect a mailbox in **Data Sources**, then sync it. Use **Gmail (second
account)** with an app password from that Gmail account to add a separate
inbox. Ask **“Summarize my recent emails from my second Gmail account”**
after sync. Igris uses the indexed message text.

To trash one message, connect Gmail through OAuth and grant Gmail
modification access. Ask **“Delete email from:sender@example.com
subject:receipt”** and review the match in the notification bell. Igris
requires one matching message and one approval, and verifies the account
before moving the message to Trash. This action is available for the Gmail
OAuth mailbox. The second IMAP account supports reading and summaries.

The Gmail Trash test now exercises the full approval flow with a synthetic
mailbox and index. It checks that an approval cannot be replayed and that
the indexed copy is removed after a successful move to Trash. Live Gmail
authorization and Trash still require verification.

## How do I refresh Igris or use its voice shortcut?

Press `Ctrl+Alt+I` to open voice input. Enable **Speech-to-Text** in
**Settings → Speech** before speaking. If another app owns the shortcut,
change it under **Voice command shortcut**. Select **Refresh view** in the
header, or press `F5` or `Ctrl+R`, to refresh the current desktop page
while Igris and its backend remain running.

## How do I start the Windows backend only when I open Igris?

From the Igris checkout, run `.\deploy\windows\igris-startup.ps1 desktop`.
It disables prior Igris sign-in tasks and saves Startup shortcuts under
`%LOCALAPPDATA%\Igris\startup-backup`. After the next sign-in, open **Igris**
from Start and finish setup if prompted. The backend runs without a
console window. Igris and its managed backend stay available in the tray
until you choose **Quit Igris**.

The PowerShell migration was tested against simulated tasks and a Startup
shortcut, including a second run. This session could not access the live
Task Scheduler, so the change still needs to be applied on the PC.
