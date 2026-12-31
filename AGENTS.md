# Igris project instructions

## Documentation

Read `Igris.md` before making any project changes.

Update `Igris.md` in the same task whenever you change code, settings, startup behavior, agents, connectors, or voice behavior. Document what actually changed, what you verified, and any unresolved limitations. Preserve unrelated content. Never include passwords, OAuth secrets, tokens, or private message contents.

Update `questions_and_answers.md` alongside every Igris change. Explain what happened, what changed, how it was verified, and what remains open. Extend an existing answer when applicable.

Update the [Igris engineering manual](https://app.notion.com/p/4414f73f72fd81c2918bd7aff9e2abb2) whenever a change affects how someone builds, configures, uses, or troubleshoots Igris. Reserve the change log for significant changes. Group related work into one dated entry and record verification and remaining limitations where relevant.

## Voice output

- Render response text as soon as it is available.
- Start speaking from the text already available and prefetch audio for the upcoming text while speech plays.
- Keep text rendering independent of audio generation and playback.
- Preserve interruption, stop, and resume behavior whenever you change the audio pipeline.

## Git workflow

- Use Antigravity for Igris work whenever it is available. Give it a bounded task, coordinate edits, and independently verify the result.
- Before losing session capacity, give available Antigravity a concrete handoff covering unfinished work, verification steps and shared-file boundaries. Keep its running work active and check its results when you resume.
- Keep GitHub branches limited to `Master` and `Test`. Get Yashvant's explicit permission before creating any additional GitHub branch.
- Open or reuse a GitHub issue for each fix. Close it after verifying the fix on the intended remote branch. Keep it open when verification or publication is blocked.
- Commit each completed project update on the local `Test` branch. Create `Test` if it does not exist.
- Include only changes made for the current task.
- Increment the four-part build number in `src/igris/VERSION` for each user-facing update before committing. Both the CLI and Settings read this number. Follow the separate SemVer release workflow when packaging installers.
- State the running or proposed Igris build number in every project update and final report.
- Start each commit subject with an action verb and name the feature or behavior that changed. Add a body when the reason or impact needs more context.
- After each commit, run `git push igris Test:Test` to push to `myself-dominator/Igris-The-Personal-Assistant`. Verify that the commit reached the remote `Test` branch.
- If Git rejects the push because the branches diverged, report the divergence and preserve both histories. Never force-push.
