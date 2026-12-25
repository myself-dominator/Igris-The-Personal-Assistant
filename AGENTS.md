# Project documentation

Read `Jarvis.md` before changing this project. Update it in the same task whenever
code, settings, startup behavior, agents, connectors, or voice behavior changes.
Record the actual behavior, relevant verification, and unresolved limitations.
Keep existing documentation accurate and preserve unrelated content.
Never include passwords, OAuth secrets, tokens, or private message contents.

For every completed Igris update, update the affected sections and add a dated
change-log entry in the [Igris engineering manual](https://app.notion.com/p/4414f73f72fd81c2918bd7aff9e2abb2).
Record affected files, verification, remaining limitations, and the GitHub
Test commit link or publication blocker. Reuse the same Notion page.

# Voice output

Render response text immediately. Start speech from available text and prefetch
upcoming audio. Keep text rendering independent of speech generation or playback.
Preserve interruption, stop, and resume behavior when changing the audio pipeline.

# Git commits

Commit every completed OpenJarvis update to the local Git branch `Test`.
Create `Test` if it does not exist. Include only changes made for the current task.
After each commit, push `Test` to `myself-dominator/Igris-as-Jarvis` on GitHub
using `git push igris Test:Test` and verify that the commit reached GitHub.
If Git rejects the push because the remote branch has diverged, report the
divergence and preserve both histories. Do not force-push.
