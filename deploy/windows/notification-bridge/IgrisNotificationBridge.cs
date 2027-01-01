// Minimal packaged Windows UserNotificationListener sender-only bridge for Igris.
// Reads ONLY app identity and the first toast header line (sender name).
// Message body/preview text elements are never read, serialized, logged, or sent.

using System;
using System.Collections.Generic;
using System.IO;
using System.Net;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using Windows.ApplicationModel;
using Windows.Foundation;
using Windows.UI.Notifications;
using Windows.UI.Notifications.Management;

internal static class IgrisNotificationBridge
{
    private const string DefaultEndpoint = "http://127.0.0.1:8000/v1/tasks/notifications/bridge";
    private const int PollIntervalMs = 10000;
    private const int DefaultOnceMaxAgeSeconds = 300;

    private static T AwaitOp<T>(IAsyncOperation<T> operation)
    {
        var done = new ManualResetEventSlim(false);
        operation.Completed = delegate { done.Set(); };
        if (operation.Status == AsyncStatus.Started)
        {
            done.Wait();
        }
        return operation.GetResults();
    }

    private static string ResolveConfigPath()
    {
        string overrideHome = Environment.GetEnvironmentVariable("IGRIS_HOME");
        if (!string.IsNullOrWhiteSpace(overrideHome))
        {
            return Path.Combine(overrideHome, "notification_bridge.json");
        }
        string home = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
        return Path.Combine(home, ".igris", "notification_bridge.json");
    }

    private static string ReadBridgeToken()
    {
        string path = ResolveConfigPath();
        if (!File.Exists(path)) return "";
        var ser = new JavaScriptSerializer();
        var data = ser.Deserialize<Dictionary<string, object>>(File.ReadAllText(path, Encoding.UTF8));
        if (data != null && data.ContainsKey("token") && data["token"] != null)
        {
            return data["token"].ToString();
        }
        return "";
    }

    private static void PostJson(string url, string token, Dictionary<string, object> payload)
    {
        if (string.IsNullOrEmpty(token))
            throw new InvalidOperationException("Bridge token is not configured.");
        var ser = new JavaScriptSerializer();
        byte[] body = Encoding.UTF8.GetBytes(ser.Serialize(payload));
        var req = (HttpWebRequest)WebRequest.Create(url);
        req.Method = "POST";
        req.ContentType = "application/json";
        req.Timeout = 5000;
        req.Headers["X-Igris-Bridge-Token"] = token;
        using (var stream = req.GetRequestStream())
        {
            stream.Write(body, 0, body.Length);
        }
        using (req.GetResponse()) { }
    }

    private static void ReportHeartbeat(string endpoint, string token, string state, string detail)
    {
        try
        {
            if (string.IsNullOrEmpty(token)) return;
            PostJson(endpoint + "/heartbeat", token, new Dictionary<string, object>
            {
                { "state", state },
                { "detail", detail }
            });
        }
        catch (Exception) { }
    }

    private static bool IsTargetApp(string appId, string appName)
    {
        string id = (appId ?? "").Trim().ToLowerInvariant();
        string name = (appName ?? "").Trim().ToLowerInvariant();
        if (id.Contains("chrome") || id.Contains("msedge") || id.Contains("firefox") || id.Contains("brave")
            || id.Contains("opera") || id.Contains("vivaldi"))
            return false;
        if (name.Contains("chrome") || name.Contains("edge") || name.Contains("firefox") || name.Contains("brave")
            || name.Contains("opera") || name.Contains("vivaldi"))
            return false;

        // Match anchored official native Store/desktop package identities only.
        if (id == "5319275a.whatsappdesktop"
            || id.StartsWith("5319275a.whatsappdesktop_")
            || id.StartsWith("5319275a.whatsappdesktop!")
            || id.StartsWith("5319275a.51895fa4ea97f_")
            || id == "facebook.instagrambeta"
            || id.StartsWith("facebook.instagrambeta_")
            || id == "facebook.instagram"
            || id.StartsWith("facebook.instagram_"))
        {
            return true;
        }
        if (id.Length == 0 && (name == "whatsapp" || name == "whatsapp beta" || name == "whatsapp desktop"
            || name == "instagram" || name == "instagram direct"))
        {
            return true;
        }
        return false;
    }

    private static bool HasPackageIdentity()
    {
        try
        {
            var pkg = Package.Current;
            return pkg != null && !string.IsNullOrEmpty(pkg.Id.FamilyName);
        }
        catch (Exception)
        {
            return false;
        }
    }

    private static int Main(string[] args)
    {
        bool requestConsent = false;
        bool once = false;
        int maxAgeSeconds = DefaultOnceMaxAgeSeconds;
        string endpoint = DefaultEndpoint;
        for (int i = 0; i < args.Length; i++)
        {
            if (args[i] == "--request-consent") requestConsent = true;
            else if (args[i] == "--once") once = true;
            else if (args[i] == "--max-age-seconds" && i + 1 < args.Length)
            {
                int parsedAge;
                if (int.TryParse(args[++i], out parsedAge) && parsedAge > 0 && parsedAge <= 86400)
                    maxAgeSeconds = parsedAge;
            }
            else if (args[i] == "--endpoint" && i + 1 < args.Length) endpoint = args[++i].TrimEnd('/');
        }

        // Enforce loopback-only target.
        Uri parsed;
        if (!Uri.TryCreate(endpoint, UriKind.Absolute, out parsed) || !parsed.IsLoopback)
        {
            Console.Error.WriteLine("Bridge endpoint must be loopback (127.0.0.1 or ::1).");
            return 2;
        }

        string token = ReadBridgeToken();
        if (!HasPackageIdentity())
        {
            ReportHeartbeat(endpoint, token, "package_identity_required", "Register the sparse MSIX package first.");
            Console.Error.WriteLine("Package identity is required for Windows UserNotificationListener.");
            return 3;
        }

        var listener = UserNotificationListener.Current;
        var access = listener.GetAccessStatus();
        if (access == UserNotificationListenerAccessStatus.Unspecified && requestConsent)
        {
            access = AwaitOp(listener.RequestAccessAsync());
        }

        if (access == UserNotificationListenerAccessStatus.Denied)
        {
            ReportHeartbeat(endpoint, token, "permission_denied", "Windows notification access was denied by user settings.");
            return 4;
        }
        if (access != UserNotificationListenerAccessStatus.Allowed)
        {
            ReportHeartbeat(endpoint, token, "permission_unspecified", "Run with --request-consent once to grant access.");
            return 5;
        }

        // Only forward fresh notifications (avoid re-alerting stale Action Center items).
        var freshnessFloor = once
            ? DateTimeOffset.UtcNow.AddSeconds(-maxAgeSeconds)
            : DateTimeOffset.UtcNow.AddSeconds(-5);
        var seen = new HashSet<string>();

        while (true)
        {
            token = ReadBridgeToken();
            // Refresh consent status on every poll in case the user revoked access in Settings.
            access = listener.GetAccessStatus();
            if (access == UserNotificationListenerAccessStatus.Denied)
            {
                ReportHeartbeat(endpoint, token, "permission_denied", "Windows notification access was revoked.");
                if (once) return 4;
                Thread.Sleep(PollIntervalMs);
                continue;
            }
            if (access != UserNotificationListenerAccessStatus.Allowed)
            {
                ReportHeartbeat(endpoint, token, "permission_unspecified", "Windows notification access is not granted.");
                if (once) return 5;
                Thread.Sleep(PollIntervalMs);
                continue;
            }

            try
            {
                var items = AwaitOp(listener.GetNotificationsAsync(NotificationKinds.Toast));
                ReportHeartbeat(endpoint, token, "supported_ready", "Listening for fresh attributable WhatsApp/Instagram sender headers.");
                foreach (var item in items)
                {
                    if (item == null || item.AppInfo == null || item.Notification == null) continue;
                    if (item.CreationTime < freshnessFloor) continue;

                    string appId = item.AppInfo.AppUserModelId ?? "";
                    string appName = item.AppInfo.DisplayInfo != null ? (item.AppInfo.DisplayInfo.DisplayName ?? "") : "";
                    if (!IsTargetApp(appId, appName)) continue;

                    string eventId = item.Id.ToString() + ":" + item.CreationTime.ToUnixTimeSeconds().ToString();
                    if (seen.Contains(eventId)) continue;

                    var binding = item.Notification.Visual != null
                        ? item.Notification.Visual.GetBinding(KnownNotificationBindings.ToastGeneric)
                        : null;
                    string headerTitle = "";
                    if (binding != null)
                    {
                        var textElements = binding.GetTextElements();
                        // Read ONLY index 0 (sender/header). Never read body/preview elements (1..N).
                        if (textElements != null && textElements.Count > 0 && textElements[0] != null)
                        {
                            headerTitle = textElements[0].Text ?? "";
                        }
                    }

                    // Only mark seen AFTER ingest succeeds so transient errors retry next poll.
                    try
                    {
                        PostJson(endpoint + "/ingest", token, new Dictionary<string, object>
                        {
                            { "app_id", appId },
                            { "app_name", appName },
                            { "title", headerTitle },
                            { "event_id", eventId },
                            { "timestamp", item.CreationTime.UtcDateTime.ToString("o") }
                        });
                        seen.Add(eventId);
                    }
                    catch (Exception)
                    {
                        // Leave out of `seen` to retry on the next poll cycle.
                    }
                }
            }
            catch (Exception)
            {
                ReportHeartbeat(endpoint, token, "no_attributable_notifications", "Notification listener poll failed.");
            }

            if (once) return 0;
            Thread.Sleep(PollIntervalMs);
        }
    }
}
