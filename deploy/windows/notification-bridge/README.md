# Windows Sender-Only Notification Bridge (WhatsApp / Instagram)

Minimal packaged Windows `UserNotificationListener` bridge that forwards only attributable sender header labels for WhatsApp and Instagram notifications to Igris over authenticated loopback HTTP (`127.0.0.1`).

## Privacy Guarantees
- Reads only `AppInfo.AppUserModelId`, `AppInfo.DisplayInfo.DisplayName`, and the **first** toast text element (header/sender). Message body/preview text elements (`1..N`) are never read, logged, transmitted, or stored.
- Rejects ambiguous browser notifications (`Chrome`, `Edge`, `Firefox`, `Brave`) and generic/hidden previews (e.g., `"New message"`, `"2 new messages"`, `"Content hidden"`).
- Never scrapes inboxes/browsers, calls paid APIs, requests passwords, sends replies, or changes Windows privacy settings.

## One-Time User Consent & Setup
Windows `UserNotificationListener` requires **package identity** (sparse MSIX with external location), a **matching embedded Win32 application manifest** in `IgrisNotificationBridge.exe`, and explicit **user consent**:
1. Build the bridge: `.\build-and-register.ps1 -PackMsix` (uses `.NET Framework csc.exe`, `Windows.winmd`, and `makeappx.exe`; no NuGet needed).
   - `csc.exe` embeds `IgrisNotificationBridge.exe.manifest` via `/win32manifest`, linking the executable directly to `<Identity Name="Igris.NotificationBridge" Publisher="CN=IgrisLocalDev" />` and `<Application Id="IgrisNotificationBridge" />` in `AppxManifest.xml`.
   - Placeholder PNG icons are already bundled under `Assets\` (`StoreLogo.png`, `Square44x44Logo.png`, `Square150x150Logo.png`) and copied automatically during `-PackMsix`.
2. Choose one supported Windows registration route (this script never enables Developer Mode, trusts certificates, or changes privacy settings automatically):
   - **Signed package:** Sign `out\IgrisNotificationBridge.msix` with a user-trusted certificate whose subject matches `CN=IgrisLocalDev`, then run `Add-AppxPackage -Path .\out\IgrisNotificationBridge.msix -ExternalLocation .\out`.
   - **Developer Mode (loose manifest):** After enabling Windows Developer Mode manually, run `.\build-and-register.ps1 -RegisterSparse` (calls `Add-AppxPackage -Register AppxManifest.xml -ExternalLocation <OutDir>`).
3. Ensure Igris has generated `%USERPROFILE%\.igris\notification_bridge.json` (created automatically when calling `GET /v1/tasks/notifications/bridge/status`).
4. Run `IgrisNotificationBridge.exe --request-consent` once to trigger Windows' own notification-access consent prompt, or grant permission in **Windows Settings -> Privacy & security -> Notifications**.
5. Ensure WhatsApp Desktop and Instagram (`Facebook.InstagramBeta`) are configured to emit Windows toast notifications with sender headers visible (not hidden previews).

## Checking Status & Exit Codes
- Probe once: `.\out\IgrisNotificationBridge.exe --once`
  - Exit `0`: Package identity and consent are active and a poll completed.
  - Exit `2`: Non-loopback `--endpoint` rejected.
  - Exit `3`: Missing package identity (`package_identity_required`) — sparse MSIX is not registered for this executable/location.
  - Exit `4`: Notification access denied (`permission_denied`).
  - Exit `5`: Notification access unspecified (`permission_unspecified`) — run `--request-consent` once.
- Check API state: `GET http://127.0.0.1:8000/v1/tasks/notifications/bridge/status` (reports `state`, `delivery_supported`, `heartbeat_fresh`, `apps_seen`, and `message_content_stored: false`).

If the package is registered but a direct probe returns exit `3`, run the
probe under the registered app identity from Windows PowerShell in the
signed-in desktop session. Run it from this directory once Igris has created
its bridge configuration. Add `--request-consent` to `-Args` to request
Windows notification access when needed.

```powershell
$package = Get-AppxPackage -Name 'Igris.NotificationBridge'
$bridge = (Resolve-Path -LiteralPath '.\out\IgrisNotificationBridge.exe').Path
Invoke-CommandInDesktopPackage -PackageFamilyName $package.PackageFamilyName `
  -AppId 'IgrisNotificationBridge' -Command $bridge -Args '--once'
```

Verify the result in the Igris status endpoint. A fresh `supported_ready`
heartbeat confirms access. Real sender alerts also require an incoming
notification with a visible sender header.

## Fallback Criteria (Android)
Only if Windows notifications are unavailable (no desktop app / web notifications disabled) or consistently hide sender names behind privacy previews, consider an opt-in local Android `NotificationListenerService` bridge using authenticated local pairing. No scraping or paid APIs are enabled.
