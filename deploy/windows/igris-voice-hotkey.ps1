$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$uri = 'http://127.0.0.1:8000/v1/tasks/voice/shortcut/native'
$headers = @{ 'X-Igris-Hotkey' = 'windows' }
if ($env:OPENJARVIS_API_KEY) { $headers.Authorization = "Bearer $env:OPENJARVIS_API_KEY" }

$mutex = [Threading.Mutex]::new($false, 'Local\IgrisVoiceHotkey')
$owned = $false
$registered = $null
try {
    try { $owned = $mutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $owned = $true }
    if (-not $owned) { return }
    Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;

public static class IgrisVoiceHotkey {
    private const int Id = 1;
    private const uint HotkeyMessage = 0x0312;
    [StructLayout(LayoutKind.Sequential)]
    private struct Message {
        public IntPtr Window;
        public uint Kind;
        public UIntPtr WParam;
        public IntPtr LParam;
        public uint Time;
        public int X, Y;
        public uint Private;
    }
    [DllImport("user32.dll", SetLastError=true)]
    private static extern bool RegisterHotKey(IntPtr window, int id, uint mods, uint key);
    [DllImport("user32.dll")]
    private static extern bool UnregisterHotKey(IntPtr window, int id);
    [DllImport("user32.dll")]
    private static extern bool PeekMessage(out Message msg, IntPtr window, uint min, uint max, uint remove);

    public static bool Register(uint mods, uint key) { return RegisterHotKey(IntPtr.Zero, Id, mods | 0x4000, key); }
    public static void Unregister() { UnregisterHotKey(IntPtr.Zero, Id); }
    public static bool Pressed() {
        Message message;
        return PeekMessage(out message, IntPtr.Zero, HotkeyMessage, HotkeyMessage, 1);
    }
}
'@
    $flags = @{ Ctrl = 2; Alt = 1; Shift = 4; Super = 8 }
    $lastFailed = $null
    $nextPoll = [DateTime]::MinValue
    while ($true) {
        if ([DateTime]::UtcNow -ge $nextPoll) {
            $nextPoll = [DateTime]::UtcNow.AddSeconds(2)
            $desired = $null
            try { $desired = (Invoke-RestMethod $uri -Headers $headers -TimeoutSec 2).shortcut } catch {}
            if ($desired -ne $registered) {
                if ($registered) { [IgrisVoiceHotkey]::Unregister(); $registered = $null }
                if ($desired -match '^(?:(?:Ctrl|Alt|Shift|Super)\+){1,4}(?:[A-Z0-9]|F(?:[1-9]|1[0-2]))$') {
                    $parts = $desired.Split('+')
                    $mods = 0
                    foreach ($modifier in $parts[0..($parts.Count - 2)]) { $mods = $mods -bor $flags[$modifier] }
                    $key = $parts[-1]
                    $virtualKey = if ($key.Length -eq 1) { [int][char]$key } else { 0x6F + [int]$key.Substring(1) }
                    if ([IgrisVoiceHotkey]::Register($mods, $virtualKey)) {
                        $registered = $desired
                        $lastFailed = $null
                        Write-Host "Registered $registered for the Igris web app."
                    } elseif ($lastFailed -ne $desired) {
                        $lastFailed = $desired
                        Write-Warning "Windows could not register $desired. If another app uses it, choose a different shortcut."
                    }
                }
            }
        }
        if ($registered -and [IgrisVoiceHotkey]::Pressed()) {
            try { Invoke-RestMethod "$uri`?shortcut=$([Uri]::EscapeDataString($registered))" -Method Post -Headers $headers -TimeoutSec 2 | Out-Null } catch {}
        }
        Start-Sleep -Milliseconds 100
    }
} finally {
    if ($registered) { [IgrisVoiceHotkey]::Unregister() }
    if ($owned) { $mutex.ReleaseMutex() }
    $mutex.Dispose()
}
