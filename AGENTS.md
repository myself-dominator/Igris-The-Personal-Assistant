# Project documentation

Read `Jarvis.md` before changing this project. Update it in the same task whenever
code, settings, startup behavior, agents, connectors, or voice behavior changes.
Record the actual behavior, relevant verification, and unresolved limitations.
Keep existing documentation accurate and preserve unrelated content.
Never include passwords, OAuth secrets, tokens, or private message contents.

Update the [Igris engineering manual](https://app.notion.com/p/4414f73f72fd81c2918bd7aff9e2abb2)
when a change affects what someone needs to build, configure, use, or troubleshoot
Igris. Reserve its change log for significant changes. Group related work into
one dated entry and include verification and remaining limitations when relevant.

# Voice output

Render response text immediately. Start speech from available text and prefetch
upcoming audio. Keep text rendering independent of speech generation or playback.
Preserve interruption, stop, and resume behavior when changing the audio pipeline.

# Git commits

Commit every completed OpenJarvis update to the local Git branch `Test`.
Create `Test` if it does not exist. Include only changes made for the current task.
Write every commit subject as a short, specific description of the actual change.
Start with an action verb and name the affected feature or behavior. Use a body
when the reason or impact needs more context. Avoid generic subjects such as
`Update files` or `Fix bug`.
After each commit, push `Test` to `myself-dominator/Igris-as-Jarvis` on GitHub
using `git push igris Test:Test` and verify that the commit reached GitHub.
If Git rejects the push because the remote branch has diverged, report the
divergence and preserve both histories. Do not force-push.
