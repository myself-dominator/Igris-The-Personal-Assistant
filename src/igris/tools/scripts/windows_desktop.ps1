
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$request = $reqLine | ConvertFrom-Json
$session = [Diagnostics.Process]::GetCurrentProcess().SessionId
if ($session -eq 0 -or -not @(Get-Process -Name explorer -ErrorAction SilentlyContinue | Where-Object SessionId -eq $session).Count) {
    throw 'Igris must run in the signed-in Windows desktop session.'
}
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes,System.Windows.Forms
$root = [Windows.Automation.AutomationElement]::RootElement
$scope = [Windows.Automation.TreeScope]
$any = [Windows.Automation.Condition]::TrueCondition

function WindowLabel($w) {
    $n = [string]$w.Current.Name
    if (-not $n -and $w.Current.ClassName -eq 'Shell_TrayWnd') { return 'Taskbar' }
    return $n
}

function IsIgrisWindowTitle([string]$title) {
    $clean = ([string]$title -replace '^\(\d+\)\s*', '').Trim()
    return ($clean -ieq 'Igris' -or $clean -ilike 'Igris -*')
}

function AllAppWindows {
    foreach ($window in $root.FindAll($scope::Children, $any)) {
        try {
            $lbl = WindowLabel $window
            if ($lbl -and [int64]$window.Current.NativeWindowHandle -ne 0) { $window }
        } catch [Windows.Automation.ElementNotAvailableException] { continue }
    }
}

function VisibleWindows {
    foreach ($window in $root.FindAll($scope::Children, $any)) {
        try {
            $lbl = WindowLabel $window
            if ($lbl -and -not $window.Current.IsOffscreen) { $window }
        } catch [Windows.Automation.ElementNotAvailableException] { continue }
    }
}

if ($request.action -eq 'list_windows') {
    $titles = @(VisibleWindows | Select-Object -First 30 | ForEach-Object { WindowLabel $_ })
    @{action='list_windows'; status='observed'; windows=$titles} | ConvertTo-Json -Compress
    exit
}

Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class UserActivity {
    [StructLayout(LayoutKind.Sequential)]
    struct LASTINPUTINFO { public uint size; public uint time; }
    [StructLayout(LayoutKind.Sequential)]
    public struct POINT { public int X; public int Y; }
    [DllImport("user32.dll")]
    static extern bool GetLastInputInfo(ref LASTINPUTINFO info);
    [DllImport("user32.dll")]
    public static extern bool GetCursorPos(out POINT lpPoint);
    [DllImport("user32.dll")]
    public static extern bool SetProcessDPIAware();
    [DllImport("user32.dll")]
    public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")]
    public static extern bool SetForegroundWindow(IntPtr hWnd);
    [DllImport("user32.dll")]
    public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
    [DllImport("user32.dll")]
    public static extern int GetSystemMetrics(int nIndex);
    [DllImport("user32.dll")]
    public static extern bool SetCursorPos(int X, int Y);
    [DllImport("user32.dll")]
    public static extern void mouse_event(uint dwFlags, int dx, int dy, uint dwData, UIntPtr dwExtraInfo);
    [DllImport("kernel32.dll")]
    public static extern uint WTSGetActiveConsoleSessionId();
    public static int[] CursorPos() {
        POINT p;
        return GetCursorPos(out p) ? new[] { p.X, p.Y } : new[] { -1, -1 };
    }
    public static uint IdleMilliseconds() {
        var info = new LASTINPUTINFO { size = (uint)Marshal.SizeOf(typeof(LASTINPUTINFO)) };
        if (!GetLastInputInfo(ref info)) throw new InvalidOperationException("Cannot read Windows input state.");
        return unchecked((uint)Environment.TickCount - info.time);
    }
}
'@
[void][UserActivity]::SetProcessDPIAware()

function ControlCenter($el) {
    try {
        $r = $el.Current.BoundingRectangle
        if ($r.IsEmpty -or [double]::IsNaN($r.Width) -or [double]::IsInfinity($r.Width) -or $r.Width -le 0 -or $r.Height -le 0) {
            return $null
        }
        return @{
            x = [int][Math]::Round($r.Left + ($r.Width / 2.0))
            y = [int][Math]::Round($r.Top + ($r.Height / 2.0))
            rect = @([int][Math]::Round($r.Left), [int][Math]::Round($r.Top), [int][Math]::Round($r.Right), [int][Math]::Round($r.Bottom))
        }
    } catch { return $null }
}

function FindWindow {
    if (-not $request.window) {
        $fg = [UserActivity]::GetForegroundWindow()
        if ($fg -ne [IntPtr]::Zero) {
            $fgInt = $fg.ToInt64()
            foreach ($w in VisibleWindows) {
                try {
                    if ([int64]$w.Current.NativeWindowHandle -eq $fgInt) {
                        if (-not (IsIgrisWindowTitle (WindowLabel $w))) { return $w }
                    }
                } catch {}
            }
        }
        $nonSelf = @(VisibleWindows | Where-Object { -not (IsIgrisWindowTitle (WindowLabel $_)) })
        if ($nonSelf.Count -ge 1) { return $nonSelf[0] }
        throw 'No visible target window found. Specify window or open an application first.'
    }
    $windows = @(VisibleWindows | Where-Object { (WindowLabel $_) -ieq $request.window })
    if ($windows.Count -ge 1) { return $windows[0] }
    $minimized = @(AllAppWindows | Where-Object { (WindowLabel $_) -ieq $request.window })
    if ($minimized.Count -ge 1) { return $minimized[0] }
    $cleanReq = ($request.window -replace '^\(\d+\)\s*', '').Trim()
    if ($cleanReq) {
        $windows = @(VisibleWindows | Where-Object { (((WindowLabel $_) -replace '^\(\d+\)\s*', '').Trim()) -ieq $cleanReq })
        if ($windows.Count -ge 1) { return $windows[0] }
    }
    if ($cleanReq -match 'YouTube - (Google Chrome|Microsoft Edge|Mozilla Firefox|Brave)$') {
        $browserSuffix = $Matches[1]
        $ytWindows = @(VisibleWindows | Where-Object { (WindowLabel $_) -match "YouTube - $([regex]::Escape($browserSuffix))$" })
        if ($ytWindows.Count -ge 1) { return $ytWindows[0] }
    }
    if ($cleanReq -match '^(Google Calendar|Google Docs|Google Sheets|Google Drive|Gmail)\s*(?:-\s*.+?\s*)?-\s*(Google Chrome|Microsoft Edge|Mozilla Firefox|Brave)$') {
        $appPrefix = $Matches[1]
        $browserSuffix = $Matches[2]
        $appWindows = @(VisibleWindows | Where-Object {
            $lbl = ((WindowLabel $_) -replace '^\(\d+\)\s*', '').Trim()
            $lbl -match "^$([regex]::Escape($appPrefix))\s+-\s+.*$([regex]::Escape($browserSuffix))$" -and -not (IsIgrisWindowTitle $lbl)
        })
        if ($appWindows.Count -ge 1) { return $appWindows[0] }
    }
    throw 'Use the exact title of one visible window from list_windows.'
}

function CollectInspectItems($targetWindow) {
    return @(foreach ($element in $targetWindow.FindAll($scope::Descendants, $any)) {
        try {
            $info = $element.Current
            if ($info.IsOffscreen -or -not $info.IsEnabled -or -not ($info.Name -or $info.AutomationId)) { continue }
            $patterns = @($element.GetSupportedPatterns() | ForEach-Object { $_.ProgrammaticName })
            $isTextEditor = ($info.ControlType -in [Windows.Automation.ControlType]::Edit,[Windows.Automation.ControlType]::Document) -and ($patterns -contains 'TextPatternIdentifiers.Pattern')
            $hasInteractive = (
                ($patterns -contains 'InvokePatternIdentifiers.Pattern') -or
                ($patterns -contains 'TogglePatternIdentifiers.Pattern') -or
                ($patterns -contains 'SelectionItemPatternIdentifiers.Pattern') -or
                ($patterns -contains 'ExpandCollapsePatternIdentifiers.Pattern') -or
                ($patterns -contains 'ValuePatternIdentifiers.Pattern') -or
                $isTextEditor
            )
            if (-not $hasInteractive) { continue }
            $toggle = $null
            $state = $null
            if ($element.TryGetCurrentPattern([Windows.Automation.TogglePattern]::Pattern, [ref]$toggle)) { $state = $toggle.Current.ToggleState.ToString() }
            $center = ControlCenter $element
            $entry = @{name=$info.Name; id=$info.AutomationId; type=$info.ControlType.ProgrammaticName; patterns=$patterns; toggle_state=$state}
            if ($center -ne $null) {
                $entry['x'] = $center['x']
                $entry['y'] = $center['y']
                if ($request.include_rects) { $entry['rect'] = $center['rect'] }
            }
            $entry
        } catch [Windows.Automation.ElementNotAvailableException] { continue }
    })
}

if ($request.action -eq 'inspect') {
    $window = FindWindow
    $winTitle = WindowLabel $window
    $winCenter = ControlCenter $window
    $allItems = CollectInspectItems $window
    if ($winTitle -eq 'Taskbar' -and $allItems.Count -eq 0) {
        try {
            $sw = [UserActivity]::GetSystemMetrics(0)
            $sh = [UserActivity]::GetSystemMetrics(1)
            [void][UserActivity]::SetCursorPos([int]($sw / 2), [int]($sh - 1))
            Start-Sleep -Milliseconds 400
            $window = FindWindow
            $winCenter = ControlCenter $window
            $allItems = CollectInspectItems $window
        } catch {}
    }
    $items = $allItems
    $queryNote = $null
    if ($request.query) {
        $digitMap = @{'0'='zero';'1'='one';'2'='two';'3'='three';'4'='four';'5'='five';'6'='six';'7'='seven';'8'='eight';'9'='nine'}
        $stopWords = @('button','btn','icon','link','tab','field','box','input','the','a','an','for','on','in','screen','area','panel','bar','menu','item','control','option','element','window','text','label','result')
        $rawTokens = @(([string]$request.query).Trim() -split '\s+' | Where-Object { $_ })
        $tokens = @($rawTokens | Where-Object { $stopWords -notcontains $_.ToLowerInvariant() })
        if ($tokens.Count -eq 0) { $tokens = $rawTokens }
        $scored = @(foreach ($cand in $allItems) {
            $hay = "$($cand.name) $($cand.id) $($cand.type)"
            $hits = 0
            foreach ($tok in $tokens) {
                $escTok = [regex]::Escape($tok)
                $wordAlt = $digitMap[$tok]
                if (($hay -imatch $escTok) -or ($wordAlt -and ($hay -imatch "\b$wordAlt\b"))) { $hits++ }
            }
            if ($hits -gt 0) { [PSCustomObject]@{ item = $cand; hits = $hits } }
        })
        $exactMatches = @($scored | Where-Object { $_.hits -ge $tokens.Count } | ForEach-Object { $_.item })
        if ($exactMatches.Count -gt 0) {
            $items = $exactMatches
        } elseif ($scored.Count -gt 0) {
            $items = @($scored | Sort-Object -Property hits -Descending | ForEach-Object { $_.item })
        } else {
            $queryNote = 'query_no_exact_match_showing_all'
        }
    }
    if (-not $request.query -or $queryNote -or $request.query -notmatch 'minimize|maximize|restore|close|title') {
        $contentItems = [System.Collections.Generic.List[object]]::new()
        $chromeItems = [System.Collections.Generic.List[object]]::new()
        foreach ($it in $items) {
            if ($it.name -in 'Minimize','Maximize','Restore','Close','System' -or $it.id -eq 'TitleBar') {
                $chromeItems.Add($it)
            } else {
                $contentItems.Add($it)
            }
        }
        $items = @($contentItems) + @($chromeItems)
    }
    if ($winTitle -match 'YouTube' -and -not $request.query) {
        $seenControls = @{}
        $p0 = [System.Collections.Generic.List[object]]::new()
        $p1 = [System.Collections.Generic.List[object]]::new()
        $p2 = [System.Collections.Generic.List[object]]::new()
        $p3 = [System.Collections.Generic.List[object]]::new()
        foreach ($item in $items) {
            $dedupeKey = "$($item.type)|$($item.id)|$($item.name)"
            if ($seenControls.ContainsKey($dedupeKey)) { continue }
            $seenControls[$dedupeKey] = $true
            if ($item.name -match '^(?:i\s+)?(?:like|unlike|pause|play|mute|unmute)(\b|,)' -or $item.name -match '^(?:like|unlike)\s+this\s+video\b' -or $item.name -match 'full\s*screen' -or $item.id -in 'video-title','video-title-link','search_query') {
                $p0.Add($item)
            } elseif ($item.name -match 'views.*(?:ago|Streamed|Premiered)|(?:ago|Streamed|Premiered).*views') {
                $p1.Add($item)
            } elseif ($item.type -eq 'ControlType.Hyperlink') {
                $p2.Add($item)
            } else {
                $p3.Add($item)
            }
        }
        $items = @($p0) + @($p1) + @($p2) + @($p3)
    }
    $idCounts = @{}
    foreach ($it in $items) {
        if ($it['id']) {
            if (-not $idCounts.ContainsKey($it['id'])) { $idCounts[$it['id']] = 0 }
            $idCounts[$it['id']] = $idCounts[$it['id']] + 1
        }
    }
    foreach ($it in $items) {
        if ($it['id'] -and $idCounts[$it['id']] -gt 1) {
            $it['id'] = ''
        }
    }
    $out = @{action='inspect'; status='observed'; window=$winTitle; controls=@($items | Select-Object -First 75)}
    if ($winCenter -ne $null) { $out['window_rect'] = $winCenter['rect'] }
    if ($queryNote) { $out['note'] = $queryNote }
    $out | ConvertTo-Json -Depth 4 -Compress
    exit
}

$script:cursorStatePath = Join-Path ([IO.Path]::GetTempPath()) 'igris_desktop_cursor.json'
function SaveAgentCursor([int]$x = -1, [int]$y = -1) {
    try {
        if ($x -lt 0 -or $y -lt 0) {
            $pos = [UserActivity]::CursorPos()
            $x = [int]$pos[0]; $y = [int]$pos[1]
        }
        $ts = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
        @{x=$x; y=$y; ts=$ts} | ConvertTo-Json -Compress | Set-Content -Path $script:cursorStatePath -Encoding UTF8 -Force
    } catch {}
}
function ReadAgentCursor {
    try {
        if (-not (Test-Path $script:cursorStatePath)) { return $null }
        $saved = Get-Content -Path $script:cursorStatePath -Raw | ConvertFrom-Json
        $nowMs = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
        if (($nowMs - [int64]$saved.ts) -gt 120000) { return $null }
        return $saved
    } catch { return $null }
}
function HumanActivityActive([int]$initialIdleMs = 1500) {
    $idle = [int64][UserActivity]::IdleMilliseconds()
    $cur = [UserActivity]::CursorPos()
    $saved = ReadAgentCursor
    if ($saved -ne $null) {
        $elapsed = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() - [int64]$saved.ts
        if ($cur[0] -ge 0 -and ([Math]::Abs($cur[0] - [int]$saved.x) -gt 22 -or [Math]::Abs($cur[1] - [int]$saved.y) -gt 22)) {
            return $true
        }
        if ($elapsed -ge 250 -and $idle -lt ($elapsed - 180) -and $idle -lt 2200) {
            return $true
        }
        return $false
    }
    return ($idle -lt $initialIdleMs)
}
function FocusTargetWindow($window) {
    $hwnd = [IntPtr]::new([int64]$window.Current.NativeWindowHandle)
    if ($hwnd -eq [IntPtr]::Zero) { throw 'Target window has no native handle.' }
    [void][UserActivity]::ShowWindow($hwnd, 9)
    [void][UserActivity]::SetForegroundWindow($hwnd)
    Start-Sleep -Milliseconds 120
}
function WaitForHumanIdle([int]$settleMs = 2200, [int]$maxWaitMs = 22000) {
    if ([UserActivity]::WTSGetActiveConsoleSessionId() -ne $session) {
        throw 'The Windows session running Igris is not the active local desktop.'
    }
    if (-not (HumanActivityActive 1200)) {
        return 'clear'
    }
    $waited = 0
    while ([UserActivity]::IdleMilliseconds() -lt $settleMs -and $waited -lt $maxWaitMs) {
        Start-Sleep -Milliseconds 200
        $waited += 200
        if ([UserActivity]::WTSGetActiveConsoleSessionId() -ne $session) {
            throw 'The active Windows desktop changed while waiting for you to finish.'
        }
    }
    if ([UserActivity]::IdleMilliseconds() -lt $settleMs) {
        return 'still_active'
    }
    SaveAgentCursor -1 -1
    return 'resumed'
}
function WaitForIdle {
    $state = WaitForHumanIdle 2200 22000
    if ($state -eq 'still_active') {
        throw 'Paused because you are actively using the mouse or keyboard.'
    }
}
function MoveCursorSmooth([int]$cx, [int]$cy) {
    $cur = [UserActivity]::CursorPos()
    $sx = if ($cur[0] -ge 0) { [int]$cur[0] } else { $cx }
    $sy = if ($cur[1] -ge 0) { [int]$cur[1] } else { $cy }
    $steps = 12
    for ($i = 1; $i -le $steps; $i++) {
        $ex = [int][Math]::Round($sx + (($cx - $sx) * ($i / [double]$steps)))
        $ey = [int][Math]::Round($sy + (($cy - $sy) * ($i / [double]$steps)))
        [void][UserActivity]::SetCursorPos($ex, $ey)
        Start-Sleep -Milliseconds 12
        $nowPos = [UserActivity]::CursorPos()
        if ($nowPos[0] -ge 0 -and ([Math]::Abs($nowPos[0] - $ex) -gt 28 -or [Math]::Abs($nowPos[1] - $ey) -gt 28)) {
            $waited = 0
            while ([UserActivity]::IdleMilliseconds() -lt 2200 -and $waited -lt 22000) {
                Start-Sleep -Milliseconds 200
                $waited += 200
            }
            SaveAgentCursor -1 -1
            return $false
        }
    }
    SaveAgentCursor $cx $cy
    return $true
}
function SendMouseClick([int]$cx, [int]$cy, [string]$kind) {
    $sw = [UserActivity]::GetSystemMetrics(0)
    $sh = [UserActivity]::GetSystemMetrics(1)
    if ($cx -lt 0 -or $cx -ge $sw -or $cy -lt 0 -or $cy -ge $sh) {
        throw "Coordinates ($cx, $cy) are outside screen bounds (${sw}x${sh})."
    }
    if (-not (MoveCursorSmooth $cx $cy)) {
        return 'interrupted_by_user'
    }
    Start-Sleep -Milliseconds 40
    if ($kind -eq 'move') { SaveAgentCursor $cx $cy; return 'invoked' }
    if ($kind -eq 'right_click') {
        [UserActivity]::mouse_event(0x0008, 0, 0, 0, [UIntPtr]::Zero)
        Start-Sleep -Milliseconds 35
        [UserActivity]::mouse_event(0x0010, 0, 0, 0, [UIntPtr]::Zero)
        SaveAgentCursor $cx $cy
        return 'invoked'
    }
    [UserActivity]::mouse_event(0x0002, 0, 0, 0, [UIntPtr]::Zero)
    Start-Sleep -Milliseconds 35
    [UserActivity]::mouse_event(0x0004, 0, 0, 0, [UIntPtr]::Zero)
    if ($kind -eq 'double_click') {
        Start-Sleep -Milliseconds 70
        [UserActivity]::mouse_event(0x0002, 0, 0, 0, [UIntPtr]::Zero)
        Start-Sleep -Milliseconds 35
        [UserActivity]::mouse_event(0x0004, 0, 0, 0, [UIntPtr]::Zero)
    }
    SaveAgentCursor $cx $cy
    return 'invoked'
}

function WaitForVisibleWindow([scriptblock]$matchesWindow, [int]$timeoutSeconds = 12) {
    $deadline = [DateTime]::UtcNow.AddSeconds($timeoutSeconds)
    do {
        foreach ($window in VisibleWindows) {
            try {
                $process = Get-Process -Id $window.Current.ProcessId -ErrorAction SilentlyContinue
                if ($process -and (& $matchesWindow $window $process.ProcessName)) { return $window.Current.Name }
            } catch [Windows.Automation.ElementNotAvailableException] { continue }
        }
        Start-Sleep -Milliseconds 250
    } while ([DateTime]::UtcNow -lt $deadline)
}

if ($request.action -eq 'open_app') {
    $apps = @{
        notepad=(Join-Path ([Environment]::SystemDirectory) 'notepad.exe');
        calculator=(Join-Path ([Environment]::SystemDirectory) 'calc.exe');
        calc=(Join-Path ([Environment]::SystemDirectory) 'calc.exe');
        explorer=(Join-Path $env:SystemRoot 'explorer.exe');
        'file explorer'=(Join-Path $env:SystemRoot 'explorer.exe');
        paint=(Join-Path ([Environment]::SystemDirectory) 'mspaint.exe');
        snippingtool=(Join-Path ([Environment]::SystemDirectory) 'SnippingTool.exe');
        taskmgr=(Join-Path ([Environment]::SystemDirectory) 'Taskmgr.exe');
        'task manager'=(Join-Path ([Environment]::SystemDirectory) 'Taskmgr.exe');
        cmd=(Join-Path ([Environment]::SystemDirectory) 'cmd.exe');
        powershell=(Join-Path ([Environment]::SystemDirectory) 'WindowsPowerShell\v1.0\powershell.exe');
        terminal='wt.exe';
        vscode='code';
        code='code';
        chrome='chrome.exe';
        edge='msedge.exe';
        msedge='msedge.exe';
        firefox='firefox.exe';
        spotify='spotify:';
        discord='discord:';
        settings='ms-settings:';
        'windows settings'='ms-settings:';
        msstore='ms-windows-store:';
        'microsoft store'='ms-windows-store:'
    }
    $appKey = ([string]$request.application).ToLowerInvariant().Trim()
    $exe = $apps[$appKey]
    $useCatalog = -not $exe -or $request.check_installed
    $appAliases = switch ($appKey) {
        { $_ -in 'vscode','vs code' } { @('visual studio code', 'vscode', 'vs code') }
        'chatgpt' { @('chatgpt', 'chat gpt') }
        'calc' { @('calculator', 'calc') }
        'msstore' { @('microsoft store', 'msstore') }
        'terminal' { @('windows terminal', 'terminal') }
        default { @($appKey) }
    }
    $aliasPatterns = @($appAliases | ForEach-Object { '^(?:\(\d+\)\s*)?' + [regex]::Escape($_) + '(?:$|[\s,\x2d\u2013\u2014:].*)' })
    $appNamePattern = ($aliasPatterns -join '|')
    $normKey = ($appKey -replace '[^a-z0-9]', '')
    $processNames = switch ($appKey) {
        { $_ -in 'calc','calculator' } { 'CalculatorApp'; 'Calculator' }
        'terminal' { 'WindowsTerminal' }
        'cmd' { 'cmd'; 'WindowsTerminal'; 'conhost' }
        'powershell' { 'powershell'; 'WindowsTerminal'; 'conhost' }
        'paint' { 'mspaint'; 'PaintApp' }
        'spotify' { 'Spotify' }
        'discord' { 'Discord' }
        { $_ -in 'settings','windows settings' } { 'SystemSettings' }
        { $_ -in 'msstore','microsoft store' } { 'WinStore.App' }
        default { [IO.Path]::GetFileNameWithoutExtension($exe) }
    }
    $matchesAppWindow = {
        param($window, $name)
        $label = (WindowLabel $window)
        if ($useCatalog) {
            if ($label -notmatch $appNamePattern -or (IsIgrisWindowTitle $label)) { return $false }
            # A normal browser tab title can begin with an installed app's name.
            # Keep standalone site apps eligible when their window has no browser suffix.
            if ($name -in 'chrome','msedge','firefox','brave','opera' -and
                $label -match '\s[-\u2013\u2014]\s(?:Google Chrome|Microsoft Edge|Mozilla Firefox|Brave|Opera)\s*$') {
                return $false
            }
            return $true
        }
        if ($appKey -in 'explorer','file explorer') { return $window.Current.ClassName -eq 'CabinetWClass' }
        if ($name -in $processNames) {
            if ($appKey -in 'cmd','powershell') { return $window.Current.Name -match '\b(?:cmd|command prompt|powershell)\b' }
            return $true
        }
        return $name -eq 'ApplicationFrameHost' -and $appKey -in 'calc','calculator','msstore','microsoft store' -and ($appAliases -contains $window.Current.Name.ToLowerInvariant())
    }
    $idleState = WaitForHumanIdle 2200 22000
    if ($idleState -eq 'still_active') {
        @{action='open_app'; status='paused_for_user'; application=$appKey; message='Paused while you are actively using the mouse or keyboard.'} | ConvertTo-Json -Compress
        exit
    }
    if (-not $request.file) {
        foreach ($existing in AllAppWindows) {
            try {
                $existingProc = Get-Process -Id $existing.Current.ProcessId -ErrorAction SilentlyContinue
                if ($existingProc -and (& $matchesAppWindow $existing $existingProc.ProcessName)) {
                    $existingTitle = WindowLabel $existing
                    FocusTargetWindow $existing
                    @{action='open_app'; status='verified'; application=$appKey; window=$existingTitle; reused=$true} | ConvertTo-Json -Compress
                    exit
                }
            } catch [Windows.Automation.ElementNotAvailableException] { continue }
        }
    }
    if ($useCatalog) {
        if ($request.file) { throw 'Opening a file in this app requires a supported Windows launcher.' }
        $pinned = @(foreach ($bar in AllAppWindows) {
            if ($bar.Current.ClassName -ne 'Shell_TrayWnd') { continue }
            foreach ($item in $bar.FindAll($scope::Descendants, $any)) {
                try {
                    if (-not $item.Current.IsOffscreen -and $item.Current.IsEnabled -and $item.Current.Name -match $appNamePattern) {
                        $invoker = $null
                        if ($item.TryGetCurrentPattern([Windows.Automation.InvokePattern]::Pattern, [ref]$invoker)) { $invoker }
                    }
                } catch [Windows.Automation.ElementNotAvailableException] { continue }
            }
        })
        if ($pinned.Count -eq 1) {
            $pinned[0].Invoke()
        } else {
            $candidates = @()
            $startCatalogAvailable = $false
            try {
                foreach ($entry in @(Get-StartApps -ErrorAction Stop)) {
                    if ($entry.Name -and $entry.AppID) {
                        $startCatalogAvailable = $true
                        $candidates += [PSCustomObject]@{ Name = [string]$entry.Name; Kind = 'appsfolder'; Target = [string]$entry.AppID }
                    }
                }
            } catch {}
            if (-not $startCatalogAvailable) {
                try {
                    $shellApp = New-Object -ComObject Shell.Application
                    $appsNs = $shellApp.NameSpace('shell:AppsFolder')
                    if ($appsNs) {
                        foreach ($item in @($appsNs.Items())) {
                            if ($item.Name -and $item.Path) {
                                $startCatalogAvailable = $true
                                $candidates += [PSCustomObject]@{ Name = [string]$item.Name; Kind = 'appsfolder'; Target = [string]$item.Path }
                            }
                        }
                    }
                } catch {}
            }
            $scoreCatalog = {
                param($items)
                $localScored = @()
                $localSeen = New-Object 'System.Collections.Generic.HashSet[string]'
                foreach ($cand in $items) {
                    $cname = ([string]$cand.Name).Trim()
                    if (-not $cname) { continue }
                    $clow = $cname.ToLowerInvariant()
                    $cnorm = ($clow -replace '[^a-z0-9]', '')
                    $rank = 0
                    if ($appAliases -contains $clow) { $rank = 1 }
                    elseif ($normKey -and $cnorm -eq $normKey) { $rank = 2 }
                    elseif ($clow -match ('^' + [regex]::Escape($appKey) + '(?:[\s\x2d:]|$)')) { $rank = 3 }
                    if ($rank -gt 0 -and $localSeen.Add("$rank`:$cnorm")) {
                        $localScored += [PSCustomObject]@{ Rank = $rank; Name = $cname; Kind = $cand.Kind; Target = $cand.Target }
                    }
                }
                return $localScored
            }
            $scored = @(& $scoreCatalog $candidates)
            $hasStrongMatch = @($scored | Where-Object { $_.Rank -le 2 }).Count -gt 0
            if (-not $hasStrongMatch) {
                $shortcutDirs = @(
                    (Join-Path $env:ProgramData 'Microsoft\Windows\Start Menu\Programs'),
                    (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs'),
                    ([Environment]::GetFolderPath('Desktop'))
                ) | Where-Object { $_ -and (Test-Path $_) }
                foreach ($sdir in $shortcutDirs) {
                    foreach ($lnk in @(Get-ChildItem -Path $sdir -Filter '*.lnk' -Recurse -ErrorAction SilentlyContinue)) {
                        $candidates += [PSCustomObject]@{ Name = [IO.Path]::GetFileNameWithoutExtension($lnk.Name); Kind = 'lnk'; Target = $lnk.FullName }
                    }
                }
                $scored = @(& $scoreCatalog $candidates)
            }
            if (-not $scored.Count) {
                if (-not $startCatalogAvailable) {
                    @{action='open_app'; status='app_catalog_unavailable'; application=$appKey; message="Windows did not expose its installed app list in this session. I could not verify whether '$appKey' is installed."} | ConvertTo-Json -Compress
                    exit
                }
                @{action='open_app'; status='app_not_found'; application=$appKey; message="No matching installed app '$appKey' in the Windows Start app list, shortcuts, or visible Taskbar."} | ConvertTo-Json -Compress
                exit
            }
            $bestRank = ($scored | Measure-Object -Property Rank -Minimum).Minimum
            $winners = @($scored | Where-Object { $_.Rank -eq $bestRank })
            if ($winners.Count -gt 1) {
                $candNames = @($winners | Select-Object -First 5 | ForEach-Object { $_.Name })
                @{action='open_app'; status='ambiguous_app'; application=$appKey; candidates=$candNames; message=("Multiple Windows apps match '$appKey': " + ($candNames -join ', ') + '. Ask which one to open.')} | ConvertTo-Json -Compress
                exit
            }
            $winner = $winners[0]
            if ($winner.Kind -eq 'appsfolder') {
                Start-Process (Join-Path $env:SystemRoot 'explorer.exe') -ArgumentList ('"shell:AppsFolder\' + $winner.Target + '"')
            } else {
                Start-Process $winner.Target
            }
        }
    } elseif ($request.file) {
        $fileArg = [string]$request.file
        if ($fileArg -match '\s' -and -not ($fileArg.StartsWith('"') -and $fileArg.EndsWith('"'))) {
            $fileArg = '"' + $fileArg.Replace('"', '""') + '"'
        }
        Start-Process $exe -ArgumentList $fileArg
    } else {
        Start-Process $exe
    }
    $title = WaitForVisibleWindow $matchesAppWindow
    if ($title) {
        try {
            $opened = @(VisibleWindows | Where-Object { (WindowLabel $_) -ieq $title })
            if ($opened.Count -ge 1) { FocusTargetWindow $opened[0] }
        } catch {}
    }
    $status = if ($title) { 'verified' } else { 'requested' }
    @{action='open_app'; status=$status; application=$appKey; window=$title} | ConvertTo-Json -Compress
    exit
}
if ($request.action -eq 'open_url') {
    $target = [Uri]$request.url
    $addressType = [Windows.Automation.PropertyCondition]::new(
        [Windows.Automation.AutomationElement]::ControlTypeProperty, [Windows.Automation.ControlType]::Edit
    )
    WaitForIdle
    $launchedNewWindow = $false
    try {
        $igrisInChrome = @(VisibleWindows | Where-Object { $_.Current.Name -match '^Igris - (Google Chrome|Microsoft Edge)$' })
        if ($igrisInChrome.Count -ge 1) {
            if ($igrisInChrome[0].Current.Name -match 'Microsoft Edge$') {
                Start-Process 'msedge.exe' -ArgumentList @('--new-window', [string]$request.url)
                $launchedNewWindow = $true
            } else {
                Start-Process 'chrome.exe' -ArgumentList @('--new-window', [string]$request.url)
                $launchedNewWindow = $true
            }
        }
    } catch {}
    if (-not $launchedNewWindow) {
        Start-Process ([string]$request.url)
    }
    $title = WaitForVisibleWindow {
        param($window, $name)
        if ($name -notin 'chrome','msedge','firefox','brave','vivaldi','opera','chromium') { return $false }
        foreach ($edit in $window.FindAll($scope::Descendants, $addressType)) {
            if ($edit.Current.IsOffscreen -or ($edit.Current.AutomationId -notin 'addressEditBox','urlbar-input' -and $edit.Current.Name -notin 'Address and search bar','Search or enter address')) { continue }
            $address = $null
            if ($edit.TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern, [ref]$address)) {
                $value = $address.Current.Value
                if (!$value) { continue }
                if ($value -notmatch '^https?://') { $value = "$($target.Scheme)://$value" }
                $seen = $null
                if ([Uri]::TryCreate($value, [UriKind]::Absolute, [ref]$seen)) {
                    if ($seen.AbsoluteUri -ceq $target.AbsoluteUri) { return $true }
                    if ($target.Host -eq 'www.youtube.com' -and $seen.Host -eq 'youtube.com' -and $seen.Scheme -eq $target.Scheme -and $seen.PathAndQuery -ceq $target.PathAndQuery) { return $true }
                    if ($target.Host -eq 'calendar.google.com' -and $seen.Host -eq 'calendar.google.com' -and $seen.Scheme -eq $target.Scheme) {
                        $seenCalPath = ($seen.AbsolutePath -replace '^/calendar/u/\d+/', '/calendar/')
                        if ($target.AbsolutePath -eq '/' -and $seenCalPath -match '^/calendar/') { return $true }
                        if ($seenCalPath -ceq $target.AbsolutePath) { return $true }
                    }
                }
            }
        }
        return $false
    }
    $status = if ($title) { 'verified' } else { 'requested' }
    $out = @{action='open_url'; status=$status; url=$request.url}
    if ($title) { $out['window'] = $title }
    $out | ConvertTo-Json -Compress
    exit
}

if ($request.action -in 'click','double_click','right_click','move' -and -not $request.control_name -and -not $request.control_id -and $null -ne $request.x -and $null -ne $request.y) {
    $winTitle = $null
    $idleState = WaitForHumanIdle 2200 22000
    if ($idleState -eq 'still_active') {
        @{action=$request.action; status='paused_for_user'; message='Paused because you are actively using the mouse or keyboard.'} | ConvertTo-Json -Compress
        exit
    }
    if ($idleState -eq 'resumed') {
        @{action=$request.action; status='interrupted_by_user'; message='Paused until you finished using the mouse/keyboard; re-inspecting before continuing.'} | ConvertTo-Json -Compress
        exit
    }
    if ($request.window) {
        $window = FindWindow
        $winTitle = WindowLabel $window
        FocusTargetWindow $window
    }
    $cx = [int]$request.x
    $cy = [int]$request.y
    $clickOutcome = SendMouseClick $cx $cy ([string]$request.action)
    if ($clickOutcome -eq 'interrupted_by_user') {
        $out = @{action=$request.action; status='interrupted_by_user'; x=$cx; y=$cy; message='Stopped mouse movement when you moved the mouse and waited until you finished.'}
        if ($winTitle) { $out['window'] = $winTitle }
        $out | ConvertTo-Json -Compress
        exit
    }
    $hitName = ''
    try {
        $ptEl = [Windows.Automation.AutomationElement]::FromPoint([System.Windows.Point]::new($cx, $cy))
        if ($ptEl) { $hitName = [string]$ptEl.Current.Name }
    } catch {}
    $out = @{action=$request.action; status='invoked'; x=$cx; y=$cy}
    if ($winTitle) { $out['window'] = $winTitle }
    if ($hitName) { $out['control'] = $hitName }
    $out | ConvertTo-Json -Compress
    exit
}
if ($request.action -eq 'scroll') {
    $cx = $null
    $cy = $null
    $winTitle = $null
    $idleState = WaitForHumanIdle 2200 22000
    if ($idleState -eq 'still_active') {
        @{action='scroll'; status='paused_for_user'; message='Paused because you are actively using the mouse or keyboard.'} | ConvertTo-Json -Compress
        exit
    }
    if ($null -ne $request.x -and $null -ne $request.y) {
        $cx = [int]$request.x
        $cy = [int]$request.y
    }
    if ($request.window -or $cx -eq $null) {
        $window = FindWindow
        $winTitle = WindowLabel $window
        FocusTargetWindow $window
        if ($cx -eq $null) {
            $wc = ControlCenter $window
            if ($wc -ne $null) { $cx = $wc['x']; $cy = $wc['y'] }
        }
    }
    if ($cx -ne $null -and $cy -ne $null) {
        if (-not (MoveCursorSmooth $cx $cy)) {
            @{action='scroll'; status='interrupted_by_user'; x=$cx; y=$cy; message='Stopped scrolling when you moved the mouse and waited until you finished.'} | ConvertTo-Json -Compress
            exit
        }
        Start-Sleep -Milliseconds 40
    }
    $steps = if ($request.amount) { [int]$request.amount } else { 5 }
    $dir = if ($request.direction -ieq 'up') { 1 } else { -1 }
    $delta = $dir * 120 * $steps
    [UserActivity]::mouse_event(0x0800, 0, 0, [uint32]([int64]$delta -band 0xFFFFFFFFL), [UIntPtr]::Zero)
    SaveAgentCursor -1 -1
    $out = @{action='scroll'; status='invoked'; direction=($(if ($dir -gt 0) {'up'} else {'down'})); amount=$steps}
    if ($winTitle) { $out['window'] = $winTitle }
    if ($cx -ne $null) { $out['x'] = $cx; $out['y'] = $cy }
    $out | ConvertTo-Json -Compress
    exit
}

$window = FindWindow
$winTitle = WindowLabel $window
if ($request.action -eq 'focus_window') {
    WaitForIdle
    FocusTargetWindow $window
    @{action='focus_window'; status='verified'; window=$winTitle} | ConvertTo-Json -Compress
    exit
}
if ($request.action -eq 'send_keys') {
    $idleState = WaitForHumanIdle 2200 22000
    if ($idleState -eq 'still_active') {
        @{action='send_keys'; status='paused_for_user'; window=$winTitle; message='Paused while you are actively typing or using the mouse.'} | ConvertTo-Json -Compress
        exit
    }
    FocusTargetWindow $window
    [System.Windows.Forms.SendKeys]::SendWait([string]$request.keys)
    SaveAgentCursor -1 -1
    @{action='send_keys'; status='invoked'; window=$winTitle; keys=$request.raw_keys} | ConvertTo-Json -Compress
    exit
}
$processId = $window.Current.ProcessId
$hostProc = Get-Process -Id $processId -ErrorAction SilentlyContinue
$hostProcName = if ($hostProc) { [string]$hostProc.ProcessName } else { '' }
$property = if ($request.control_id) { [Windows.Automation.AutomationElement]::AutomationIdProperty } else { [Windows.Automation.AutomationElement]::NameProperty }
$key = if ($request.control_id) { [string]$request.control_id } else { [string]$request.control_name }
$condition = [Windows.Automation.PropertyCondition]::new($property, $key)
$filterCandidate = {
    param($el)
    if (-not $el.Current.IsEnabled -or $el.Current.IsOffscreen) { return $false }
    if ($el.Current.ProcessId -eq $processId) { return $true }
    if ($hostProcName -in 'ApplicationFrameHost','explorer','chrome','msedge','firefox','brave') { return $true }
    return $false
}
$matches = @($window.FindAll($scope::Descendants, $condition) | Where-Object { & $filterCandidate $_ })
if ($matches.Count -eq 0 -and $request.control_name -and -not $request.control_id) {
    $digitWords = @{'0'='Zero';'1'='One';'2'='Two';'3'='Three';'4'='Four';'5'='Five';'6'='Six';'7'='Seven';'8'='Eight';'9'='Nine';'+'='Plus';'-'='Minus';'*'='Multiply by';'/'='Divide by';'='='Equals'}
    $cleanKey = ($key -replace '\s+(?:button|btn|icon|link|tab)$', '').Trim()
    if (-not $cleanKey) { $cleanKey = $key }
    $syn = $digitWords[$cleanKey]
    if ($syn) {
        $matches = @($window.FindAll($scope::Descendants, $any) | Where-Object {
            try { ([string]$_.Current.Name) -ieq $syn -and (& $filterCandidate $_) } catch { $false }
        })
    }
    if ($matches.Count -eq 0) {
        $escKey = [regex]::Escape($cleanKey)
        $matches = @($window.FindAll($scope::Descendants, $any) | Where-Object {
            try {
                (([string]$_.Current.Name) -imatch $escKey -or ([string]$_.Current.AutomationId) -imatch $escKey) -and (& $filterCandidate $_)
            } catch [Windows.Automation.ElementNotAvailableException] { $false }
        })
    }
}
if ($request.action -in 'invoke','click','double_click','right_click') {
    $invokable = @($matches | Where-Object {
        $p = $null
        $_.TryGetCurrentPattern([Windows.Automation.InvokePattern]::Pattern, [ref]$p) -or
        $_.TryGetCurrentPattern([Windows.Automation.TogglePattern]::Pattern, [ref]$p) -or
        $_.TryGetCurrentPattern([Windows.Automation.SelectionItemPattern]::Pattern, [ref]$p) -or
        $_.TryGetCurrentPattern([Windows.Automation.ExpandCollapsePattern]::Pattern, [ref]$p)
    })
    if ($invokable.Count -ge 1) { $matches = $invokable }
}
if ($matches.Count -gt 1 -and $request.control_name -and -not $request.control_id) {
    $uniqueNames = @($matches | ForEach-Object { ([string]$_.Current.Name).Trim() } | Where-Object { $_ } | Select-Object -Unique)
    if ($uniqueNames.Count -eq 1) {
        $preferred = @($matches | Where-Object { $_.Current.ControlType -in [Windows.Automation.ControlType]::Hyperlink,[Windows.Automation.ControlType]::Button,[Windows.Automation.ControlType]::TabItem,[Windows.Automation.ControlType]::MenuItem })
        $matches = if ($preferred.Count -ge 1) { @($preferred[0]) } else { @($matches[0]) }
    }
}
if ($matches.Count -gt 1 -and $null -ne $request.x -and $null -ne $request.y) {
    $tx = [int]$request.x
    $ty = [int]$request.y
    $near = @($matches | Where-Object {
        $cc = ControlCenter $_
        $cc -ne $null -and [Math]::Abs($cc['x'] - $tx) -le 28 -and [Math]::Abs($cc['y'] - $ty) -le 28
    })
    if ($near.Count -eq 1) { $matches = $near }
}
if ($matches.Count -gt 1) {
    $sampleNames = @($matches | Select-Object -First 5 | ForEach-Object {
        $nm = ([string]$_.Current.Name).Trim()
        $cc = ControlCenter $_
        if ($cc -ne $null) { "'$nm' (x=$($cc['x']),y=$($cc['y']))" } else { "'$nm'" }
    })
    if ($sampleNames.Count -ge 1) {
        $joined = $sampleNames -join ', '
        throw "Multiple controls matched '$key'. Pick an exact control_name or click coordinates from inspect: $joined."
    }
}
if ($matches.Count -ne 1) { throw "Control '$key' not found in '$winTitle'. Run inspect(window='$winTitle') or screenshot() to find visible controls and (x, y) coordinates." }
$control = $matches[0]
$matchedName = ([string]$control.Current.Name).Trim()
$controlLabel = if ($matchedName) { $matchedName } else { $key }
$pattern = $null
$toggleState = $null
$clickedAt = $null
if ($request.action -in 'click','double_click','right_click','move') {
    $idleState = WaitForHumanIdle 2200 22000
    if ($idleState -eq 'still_active') {
        @{action=$request.action; status='paused_for_user'; window=$winTitle; control=$controlLabel; message='Paused while you are actively using the mouse or keyboard.'} | ConvertTo-Json -Compress
        exit
    }
    $center = ControlCenter $control
    if ($center -eq $null) { throw "Control '$controlLabel' has no visible screen rectangle to click." }
    FocusTargetWindow $window
    $clickOutcome = SendMouseClick $center['x'] $center['y'] ([string]$request.action)
    if ($clickOutcome -eq 'interrupted_by_user') {
        @{action=$request.action; status='interrupted_by_user'; window=$winTitle; control=$controlLabel; x=$center['x']; y=$center['y']; message='Stopped mouse click when you moved the mouse and waited until you finished.'} | ConvertTo-Json -Compress
        exit
    }
    $clickedAt = $center
    $status = 'invoked'
} elseif ($request.action -eq 'invoke') {
    if ($control.TryGetCurrentPattern([Windows.Automation.InvokePattern]::Pattern, [ref]$pattern)) {
        WaitForIdle
        $pattern.Invoke()
        if ($control.Current.ControlType -eq [Windows.Automation.ControlType]::Hyperlink) {
            Start-Sleep -Milliseconds 1500
        }
        $status = 'invoked'
    } elseif ($control.TryGetCurrentPattern([Windows.Automation.TogglePattern]::Pattern, [ref]$pattern)) {
        WaitForIdle
        $pattern.Toggle()
        Start-Sleep -Milliseconds 180
        $freshToggle = $null
        if ($control.TryGetCurrentPattern([Windows.Automation.TogglePattern]::Pattern, [ref]$freshToggle)) {
            $toggleState = $freshToggle.Current.ToggleState.ToString()
        } else {
            $toggleState = $pattern.Current.ToggleState.ToString()
        }
        $status = 'invoked'
    } elseif ($control.TryGetCurrentPattern([Windows.Automation.SelectionItemPattern]::Pattern, [ref]$pattern)) {
        WaitForIdle
        $pattern.Select()
        $status = 'invoked'
    } elseif ($control.TryGetCurrentPattern([Windows.Automation.ExpandCollapsePattern]::Pattern, [ref]$pattern)) {
        WaitForIdle
        if ($pattern.Current.ExpandCollapseState -eq [Windows.Automation.ExpandCollapseState]::Expanded) {
            $pattern.Collapse()
        } else {
            $pattern.Expand()
        }
        $status = 'invoked'
    } else {
        $idleState = WaitForHumanIdle 2200 22000
        if ($idleState -eq 'still_active') {
            @{action='invoke'; status='paused_for_user'; window=$winTitle; control=$controlLabel; message='Paused while you are actively using the mouse or keyboard.'} | ConvertTo-Json -Compress
            exit
        }
        $center = ControlCenter $control
        if ($center -eq $null) { throw 'This control does not support background invocation and has no clickable coordinates.' }
        FocusTargetWindow $window
        $clickOutcome = SendMouseClick $center['x'] $center['y'] 'click'
        if ($clickOutcome -eq 'interrupted_by_user') {
            @{action='invoke'; status='interrupted_by_user'; window=$winTitle; control=$controlLabel; x=$center['x']; y=$center['y']; message='Stopped mouse click when you moved the mouse and waited until you finished.'} | ConvertTo-Json -Compress
            exit
        }
        $clickedAt = $center
        $status = 'invoked'
    }
} else {
    if ($control.Current.IsPassword) { throw 'Password controls are not supported.' }
    if ($control.TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern, [ref]$pattern) -and -not $pattern.Current.IsReadOnly) {
        WaitForIdle
        $pattern.SetValue([string]$request.value)
        $status = if ($pattern.Current.Value -ceq [string]$request.value) { 'verified' } else { 'requested' }
    } else {
        $center = ControlCenter $control
        if ($center -eq $null) { throw 'This control does not expose a writable value.' }
        $idleState = WaitForHumanIdle 2200 22000
        if ($idleState -eq 'still_active') {
            @{action='set_value'; status='paused_for_user'; window=$winTitle; control=$controlLabel; message='Paused while you are actively using the mouse or keyboard.'} | ConvertTo-Json -Compress
            exit
        }
        $center = ControlCenter $control
        FocusTargetWindow $window
        $clickOutcome = SendMouseClick $center['x'] $center['y'] 'click'
        if ($clickOutcome -eq 'interrupted_by_user') {
            @{action='set_value'; status='interrupted_by_user'; window=$winTitle; control=$controlLabel; message='Stopped mouse click when you moved the mouse and waited until you finished.'} | ConvertTo-Json -Compress
            exit
        }
        Start-Sleep -Milliseconds 60
        [System.Windows.Forms.SendKeys]::SendWait('^a')
        Start-Sleep -Milliseconds 40
        [System.Windows.Forms.SendKeys]::SendWait([string]$request.escaped_value)
        SaveAgentCursor -1 -1
        $status = 'requested'
    }
}
$resp = @{action=$request.action; status=$status; window=$winTitle; control=$controlLabel}
if ($toggleState -ne $null) { $resp['toggle_state'] = $toggleState }
if ($clickedAt -ne $null) { $resp['x'] = $clickedAt['x']; $resp['y'] = $clickedAt['y'] }
$resp | ConvertTo-Json -Compress
