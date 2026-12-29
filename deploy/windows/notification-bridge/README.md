# Windows Sender-Only Notification Bridge (WhatsApp / Instagram)

Minimal packaged Windows `UserNotificationListener` bridge that forwards only attributable sender header labels for WhatsApp and Instagram notifications to Igris over authenticated loopback HTTP (`127.0.0.1`).

## Privacy Guarantees
- Reads only `AppInfo.AppUserModelId`, `AppInfo.DisplayInfo.DisplayName`, and the **first** toast text element (header/sender). Message body/preview text elements (`1..N`) are never read, logged, transmitted, or stored.
- Rejects ambiguous browser notifications (`Chrome`, `Edge`, `Firefox`, `Brave`) and generic/hidden previews (e.g., `"New message"`, `"2 new messages"`, `"Content hidden"`).
- Never scrapes inboxes/browsers, calls paid APIs, requests passwords, sends replies, or changes Windows privacy settings.

## One-Time User Consent & Setup
Windows `UserNotificationListener` requires **package identity** (sparse MSIX with external location) and explicit **user consent**:
1. Build the bridge: `.\build-and-register.ps1` (uses `.NET Framework csc.exe` and `Windows.winmd`; no NuGet needed).
2. Add the three placeholder PNG icons (`StoreLogo.png`, `Square44x44Logo.png`, `Square150x150Logo.png`) under `out\pkg\Assets`, pack with `-PackMsix`, sign with your trusted local certificate (or enable Developer Mode manually if registering loose manifest with `-RegisterSparse`).
3. Ensure Igris has generated `%USERPROFILE%\.igris\notification_bridge.json` (created automatically when calling the bridge token setup / status endpoint).
4. Run `IgrisNotificationBridge.exe --request-consent` once to trigger Windows' own notification-access consent prompt, or grant permission in **Windows Settings -> Privacy & security -> Notifications**.

## Fallback Criteria (Android)
Only if Windows notifications are unavailable (no desktop app / web notifications disabled) or consistently hide sender names behind privacy previews, consider an opt-in local Android `NotificationListenerService` bridge using authenticated local pairing. No scraping or paid APIs are enabled.
