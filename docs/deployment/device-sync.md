# Device sync roadmap

Windows and Linux can use the same Igris interface from the native desktop app
and a local browser. Point both at the same local backend. Each window sends
completed chat turns to that backend and refreshes when history changes. Open
an older browser profile once to import its history. The paired mobile web
companion currently shows activity. Chat transcripts and desktop controls
remain local.

## Android client

Reuse the responsive React interface in a Tauri Android application. Pair a
phone with the existing backend over HTTPS on a private network. The phone
runs the client while the PC or Linux server runs models, connectors, and
scheduled jobs. That keeps the Android install small and lets the desktop and
phone use one history.

Ship paired read-only history and offline viewing first. Add offline writes
after revocation, deletion, and profile isolation pass with the installed
Android client.

1. Give each user a separate Igris service and data directory for the first
   deployment. Each service owns its database, model settings, approvals, and
   connector credentials. Desktop switching and mobile pairing must identify
   the intended service before any import or write.
2. Extend the existing single-use, time-limited companion pairing. Show a QR
   code and a manual code on the trusted desktop. Issue a separate revocable
   credential for each device. Keep it in Android Keystore-backed storage and
   limit its permissions to that user's chat history and selected activity.
   Use a separate TLS entry point for mobile sync, with an allowlist of its
   routes. The desktop backend stays on loopback. Test that a paired phone
   cannot access script execution, filesystem tools, or approvals.
3. Scope each cursor to its service and profile. Start with revision-based
   deltas for completed turns, deletions, and the assistant name. Reconnect
   from the last saved revision after an outage and use stable message IDs to
   merge retries. Commit the applied changes and cursor together so restarting
   after a crash never restores a deleted chat. Scope the user from the
   verified credential. Keep local caches separate for each paired profile,
   including when one phone switches between accounts. Give offline cached
   data an expiry because revocation cannot reach a disconnected phone.
4. Verify on a Windows laptop, a packaged Linux app, and a physical Android
   device. Test browser-to-desktop and phone-to-desktop changes, offline
   edits, deletion, expired or revoked pairing, and attempts to access a
   second profile. For writes, retry the same operation ID after a lost
   response and verify it applies exactly once. Publish an Android installer
   only after those checks pass.

The [Tauri mobile development guide](https://v2.tauri.app/develop/#developing-your-mobile-application)
describes the Android toolchain. The
[Linux service guide](systemd.md) covers the host that stays online. Track
implementation in [issue #31](https://github.com/myself-dominator/Igris-The-Personal-Assistant/issues/31).
