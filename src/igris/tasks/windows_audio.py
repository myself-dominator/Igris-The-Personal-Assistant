"""Conservative Windows playback check for optional spoken prompts."""

from __future__ import annotations

import base64
import os
import subprocess
import sys
from pathlib import Path

_PROBE = r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
Add-Type -TypeDefinition @'
using System;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Threading;

[ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")]
class DeviceEnumerator {}
[ComImport,
 InterfaceType(ComInterfaceType.InterfaceIsIUnknown),
 Guid("A95664D2-9614-4F35-A746-DE8DB63617E6")]
interface IDeviceEnumerator {
    void EnumAudioEndpoints(int flow, int states, out IDeviceCollection devices);
}
[ComImport,
 InterfaceType(ComInterfaceType.InterfaceIsIUnknown),
 Guid("0BD7A1BE-7A1A-44DB-8397-CC5392387B5E")]
interface IDeviceCollection {
    void GetCount(out uint count);
    void Item(uint index, out IDevice device);
}
[ComImport,
 InterfaceType(ComInterfaceType.InterfaceIsIUnknown),
 Guid("D666063F-1587-4E43-81F1-B948E807363F")]
interface IDevice {
    void Activate(
        ref Guid iid,
        int context,
        IntPtr parameters,
        [MarshalAs(UnmanagedType.IUnknown)] out object value
    );
}
[ComImport,
 InterfaceType(ComInterfaceType.InterfaceIsIUnknown),
 Guid("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F")]
interface ISessionManager {
    void GetAudioSessionControl(
        ref Guid session,
        uint flags,
        [MarshalAs(UnmanagedType.IUnknown)] out object value
    );
    void GetSimpleAudioVolume(
        ref Guid session,
        uint flags,
        [MarshalAs(UnmanagedType.IUnknown)] out object value
    );
    void GetSessionEnumerator(out ISessionEnumerator sessions);
}
[ComImport,
 InterfaceType(ComInterfaceType.InterfaceIsIUnknown),
 Guid("E2F5BB11-0570-40CA-ACDD-3AA01277DEE8")]
interface ISessionEnumerator {
    void GetCount(out int count);
    void GetSession(int index, out ISession session);
}
[ComImport,
 InterfaceType(ComInterfaceType.InterfaceIsIUnknown),
 Guid("F4B1A599-7266-4319-A8CA-E70ACB11E8CD")]
interface ISession {
    void GetState(out int state);
}
[ComImport,
 InterfaceType(ComInterfaceType.InterfaceIsIUnknown),
 Guid("C02216F6-8C67-4B5B-9D00-D008E73E0064")]
interface IAudioMeterInformation {
    void GetPeakValue(out float peak);
}

public static class IgrisWindowsAudio {
    const int ActiveSilenceSamples = 5;
    const int ActiveSampleIntervalMs = 110;
    // WASAPI exposes a 1-LSB float mixer floor (~2^-32 = 2.33e-10) when idle.
    const float SilencePeakEpsilon = 1e-6f;

    [DllImport("kernel32.dll")]
    static extern uint WTSGetActiveConsoleSessionId();

    public static bool PeakIsSilent(float peak) {
        return !float.IsNaN(peak)
            && !float.IsInfinity(peak)
            && peak >= 0.0f
            && peak <= SilencePeakEpsilon;
    }

    public static bool ConfirmSilentWindow(
        int samples,
        int intervalMs,
        Func<bool> sampleOnce,
        Action<int> sleepFn
    ) {
        if (samples <= 0) return false;
        for (int i = 0; i < samples; i++) {
            if (i > 0) sleepFn(intervalMs);
            if (!sampleOnce()) return false;
        }
        return true;
    }

    static bool AnyDeviceActive(IDeviceEnumerator enumerator) {
        IDeviceCollection devices;
        enumerator.EnumAudioEndpoints(0, 1, out devices); // Render, active.
        uint count;
        devices.GetCount(out count);
        if (count == 0) {
            throw new InvalidOperationException("no active render devices");
        }
        var managerId = typeof(ISessionManager).GUID;
        for (uint i = 0; i < count; i++) {
            IDevice device;
            devices.Item(i, out device);
            object manager;
            device.Activate(ref managerId, 23, IntPtr.Zero, out manager);
            ISessionEnumerator sessions;
            ((ISessionManager)manager).GetSessionEnumerator(out sessions);
            int sessionCount;
            sessions.GetCount(out sessionCount);
            if (sessionCount < 0) {
                throw new InvalidOperationException("invalid session count");
            }
            for (int j = 0; j < sessionCount; j++) {
                ISession session;
                sessions.GetSession(j, out session);
                int state;
                session.GetState(out state);
                if (state < 0 || state > 2) {
                    throw new InvalidOperationException("invalid session state");
                }
                if (state == 1) return true; // AudioSessionStateActive.
            }
        }
        return false;
    }

    static bool AllDevicesPeakSilent(IDeviceEnumerator enumerator) {
        IDeviceCollection devices;
        enumerator.EnumAudioEndpoints(0, 1, out devices); // Render, active.
        uint count;
        devices.GetCount(out count);
        if (count == 0) return false;
        var managerId = typeof(ISessionManager).GUID;
        var meterId = typeof(IAudioMeterInformation).GUID;
        for (uint i = 0; i < count; i++) {
            IDevice device;
            devices.Item(i, out device);
            object deviceMeter;
            device.Activate(ref meterId, 23, IntPtr.Zero, out deviceMeter);
            float devicePeak = float.NaN;
            ((IAudioMeterInformation)deviceMeter).GetPeakValue(out devicePeak);
            if (!PeakIsSilent(devicePeak)) return false;
            object manager;
            device.Activate(ref managerId, 23, IntPtr.Zero, out manager);
            ISessionEnumerator sessions;
            ((ISessionManager)manager).GetSessionEnumerator(out sessions);
            int sessionCount;
            sessions.GetCount(out sessionCount);
            if (sessionCount < 0) return false;
            for (int j = 0; j < sessionCount; j++) {
                ISession session;
                sessions.GetSession(j, out session);
                int state;
                session.GetState(out state);
                if (state < 0 || state > 2) return false;
                if (state == 1) {
                    var sessionMeter = session as IAudioMeterInformation;
                    if (sessionMeter == null) return false;
                    float sessionPeak = float.NaN;
                    sessionMeter.GetPeakValue(out sessionPeak);
                    if (!PeakIsSilent(sessionPeak)) return false;
                }
            }
        }
        return true;
    }

    public static bool CanSpeak() {
        var curSession = (uint)Process.GetCurrentProcess().SessionId;
        if (curSession != WTSGetActiveConsoleSessionId()) return false;
        var enumerator = (IDeviceEnumerator)new DeviceEnumerator();
        if (!AnyDeviceActive(enumerator)) return true; // Fast path: no sleep.
        return ConfirmSilentWindow(
            ActiveSilenceSamples,
            ActiveSampleIntervalMs,
            delegate { return AllDevicesPeakSilent(enumerator); },
            delegate(int ms) { Thread.Sleep(ms); }
        );
    }
}
'@
[IgrisWindowsAudio]::CanSpeak()
"""


def windows_playback_is_idle() -> bool:
    """Return false if playback is active or the local audio state is unknown."""
    if sys.platform == "linux":
        from igris.functions.linux_notifications import linux_playback_is_idle

        return linux_playback_is_idle()
    if sys.platform != "win32":
        return False
    try:
        from igris_rust import windows_playback_is_idle as native_probe
    except ImportError:
        pass  # Older native wheels still use the PowerShell probe.
    else:
        return bool(native_probe())
    powershell = Path(os.environ.get("SystemRoot", r"C:\Windows")) / (
        r"System32\WindowsPowerShell\v1.0\powershell.exe"
    )
    encoded = base64.b64encode(_PROBE.encode("utf-16-le")).decode("ascii")
    try:
        result = subprocess.run(
            [
                str(powershell),
                "-NoProfile",
                "-NonInteractive",
                "-EncodedCommand",
                encoded,
            ],
            text=True,
            capture_output=True,
            timeout=8,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return (
        result.returncode == 0
        and not result.stderr.strip()
        and result.stdout.strip() == "True"
    )
