# Igris project instructions

## Documentation

Read `Jarvis.md` before making any project changes.

Update `Jarvis.md` in the same task whenever you change code, settings, startup behavior, agents, connectors, or voice behavior. Document what actually changed, what you verified, and any unresolved limitations. Preserve unrelated content. Never include passwords, OAuth secrets, tokens, or private message contents.

Update the [Igris engineering manual](https://app.notion.com/p/4414f73f72fd81c2918bd7aff9e2abb2) whenever a change affects how someone builds, configures, uses, or troubleshoots Igris. Reserve the change log for significant changes. Group related work into one dated entry and record verification and remaining limitations where relevant.

## Voice output

- Render response text as soon as it is available.
- Start speaking from the text already available and prefetch audio for the upcoming text while speech plays.
- Keep text rendering independent of audio generation and playback.
- Preserve interruption, stop, and resume behavior whenever you change the audio pipeline.

## Git workflow

- Commit each completed project update on the local `Test` branch. Create `Test` if it does not exist.
- Include only changes made for the current task.
- Start each commit subject with an action verb and name the feature or behavior that changed. Add a body when the reason or impact needs more context.
- After each commit, run `git push igris Test:Test` to push to `myself-dominator/Igris-as-Jarvis`. Verify that the commit reached the remote `Test` branch.
- If Git rejects the push because the branches diverged, report the divergence and preserve both histories. Never force-push.
