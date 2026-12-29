<#
.SYNOPSIS
Start the local Igris stack automatically at Windows sign-in.

.EXAMPLE
.\deploy\windows\igris-startup.ps1 install

.EXAMPLE
.\deploy\windows\igris-startup.ps1 status
#>

[CmdletBinding()]
param(
    [Parameter(Position = 0)]
    [ValidateSet('install', 'run', 'status', 'uninstall', 'login-briefing')]
    [string] $Command = 'status',
    [switch] $OpenBrowser,
    [switch] $Once,
    [switch] $RegisterOnly
)

$ErrorActionPreference = 'Stop'
$taskName = 'Igris'
$legacyTaskName = 'Igris-OpenJarvis'
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$igris = Join-Path $projectRoot '.venv\Scripts\igris.exe'
$ollamaUrl = 'http://127.0.0.1:11434'
$apiUrl = 'http://127.0.0.1:8000'
$webUrl = 'http://127.0.0.1:5173'
$logDirectory = Join-Path $env:LOCALAPPDATA 'Igris\logs'
$headers = @{}
if ($env:IGRIS_API_KEY) { $headers.Authorization = "Bearer $env:IGRIS_API_KEY" }

function Test-Service([string] $Service) {
    try {
        switch ($Service) {
            'Ollama' {
                $result = Invoke-RestMethod "$ollamaUrl/api/version" -TimeoutSec 3
                return [bool]$result.version
            }
            'Igris API' {
                $health = Invoke-RestMethod "$apiUrl/health" -TimeoutSec 3
                return $health.status -eq 'ok'
            }
            'Web app' {
                $page = Invoke-WebRequest $webUrl -UseBasicParsing -TimeoutSec 3
                return $page.Content -match '<title>\s*(Igris|OpenJarvis)\s*</title>'
            }
        }
    } catch { return $false }
    return $false
}

function Wait-Service([string] $Service, [System.Diagnostics.Process] $Process, [int] $Seconds = 90) {
    $deadline = [DateTime]::UtcNow.AddSeconds($Seconds)
    do {
        if (Test-Service $Service) { return }
        if ($Process -and $Process.HasExited) {
            throw "$Service exited with code $($Process.ExitCode). See $logDirectory and the Igris server log."
        }
        Start-Sleep -Seconds 2
    } while ([DateTime]::UtcNow -lt $deadline)
    throw "$Service did not become ready. See $logDirectory and the Igris server log."
}

function Start-HiddenProcess([string] $Executable, [string[]] $Arguments, [string] $LogName, [string] $WorkingDirectory = $projectRoot) {
    $launch = @{
        FilePath = $Executable
        ArgumentList = $Arguments
        WorkingDirectory = $WorkingDirectory
        WindowStyle = 'Hidden'
        PassThru = $true
    }
    try {
        New-Item -ItemType Directory -Path $logDirectory -Force | Out-Null
        return Start-Process @launch `
            -RedirectStandardOutput (Join-Path $logDirectory "$LogName.out.log") `
            -RedirectStandardError (Join-Path $logDirectory "$LogName.err.log")
    } catch [System.UnauthorizedAccessException] {
        $script:logDirectory = Join-Path ([IO.Path]::GetTempPath()) 'Igris-startup-logs'
        New-Item -ItemType Directory -Path $script:logDirectory -Force | Out-Null
        Write-Warning "Using $script:logDirectory for startup logs."
    }
    Start-Process @launch `
        -RedirectStandardOutput (Join-Path $logDirectory "$LogName.out.log") `
        -RedirectStandardError (Join-Path $logDirectory "$LogName.err.log")
}

function Get-IgrisNode {
    # fnm's shell hook is absent in a scheduled task. Use its stable alias.
    $fnm = Join-Path $env:APPDATA 'fnm\aliases\default'
    $systemNode = Join-Path $env:ProgramFiles 'nodejs'
    $bundledNode = Join-Path $env:USERPROFILE '.cache\codex-runtimes\codex-primary-runtime\dependencies\node\bin'
    $candidates = @($fnm, $systemNode, $bundledNode) | ForEach-Object { Join-Path $_ 'node.exe' }
    $nodeCommand = Get-Command node.exe -ErrorAction SilentlyContinue
    if ($nodeCommand) { $candidates += $nodeCommand.Source }
    foreach ($candidate in ($candidates | Select-Object -Unique)) {
        if (-not (Test-Path -LiteralPath $candidate -PathType Leaf)) { continue }
        try {
            $version = & $candidate --version 2>$null
            if ($LASTEXITCODE -eq 0 -and $version -match '^v\d+\.\d+\.\d+') { return $candidate }
        } catch { continue }
    }
    throw 'No runnable Node.js executable was found. Check the fnm default or the Node.js installation.'
}

function Connect-TaskScheduler {
    $scheduler = New-Object -ComObject 'Schedule.Service'
    $scheduler.Connect()
    return $scheduler
}

function Get-StartupTask($Folder, [string] $Name = $taskName) {
    try { return $Folder.GetTask($Name) }
    catch {
        # Task Scheduler returns HRESULT_FROM_WIN32(ERROR_FILE_NOT_FOUND).
        if ($_.Exception.GetBaseException().HResult -ne -2147024894) { throw }
        return $null
    }
}

function Get-StartupShortcutPath([switch] $Legacy) {
    $startupDirectory = [Environment]::GetFolderPath([Environment+SpecialFolder]::Startup)
    if ($startupDirectory) {
        $filename = if ($Legacy) { 'Igris-OpenJarvis.lnk' } else { 'Igris.lnk' }
        return (Join-Path $startupDirectory $filename)
    }
    return $null
}

function Play-IgrisSignInBriefing {
    $playback = $null
    try {
        $ready = $false
        for ($attempt = 0; $attempt -lt 6; $attempt++) {
            try {
                $prefs = Invoke-RestMethod "$apiUrl/v1/tasks/preferences" -Headers $headers -TimeoutSec 5
                $ready = $null -ne $prefs -and $prefs -isnot [string]
            } catch {}
            if ($ready) { break }
            Start-Sleep -Seconds 3
        }
        if (-not $ready) {
            Write-Warning 'The running Igris API does not have the personal update routes ready.'
            return
        }
        $playback = (Invoke-RestMethod "$apiUrl/v1/tasks/voice/login" -Method Post -Headers $headers -TimeoutSec 75).playback
        if (-not $playback) { return }
        foreach ($item in $playback.items) {
            $body = @{ text = $item.text; speed = 1.35; personal = $true }
            if ($playback.voice_id) { $body.voice_id = $playback.voice_id }
            $response = Invoke-WebRequest "$apiUrl/v1/speech/synthesize" -UseBasicParsing -Method Post `
                -Headers $headers -ContentType 'application/json; charset=utf-8' `
                -Body ($body | ConvertTo-Json -Compress) -TimeoutSec 60
            $audioStream = $response.RawContentStream
            $audioStream.Position = 0
            $player = [System.Media.SoundPlayer]::new($audioStream)
            try { $player.PlaySync() }
            finally {
                $player.Dispose()
                $audioStream.Dispose()
            }
            Invoke-RestMethod "$apiUrl/v1/tasks/voice/progress" -Method Post -Headers $headers `
                -ContentType 'application/json' -Body (@{token=$playback.token; key=$item.key} | ConvertTo-Json -Compress) | Out-Null
        }
    } catch {
        Write-Warning 'Igris could not finish playing the sign-in briefing.'
    } finally {
        if ($playback) {
            try {
                Invoke-RestMethod "$apiUrl/v1/tasks/voice/progress" -Method Post -Headers $headers `
                    -ContentType 'application/json' -Body (@{token=$playback.token} | ConvertTo-Json -Compress) | Out-Null
            } catch {}
        }
    }
}

function Start-IgrisService([string] $Service) {
    switch ($Service) {
        'Ollama' {
            $ollama = Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe'
            if (-not (Test-Path -LiteralPath $ollama)) {
                $commandInfo = Get-Command ollama.exe -ErrorAction SilentlyContinue
                if (-not $commandInfo) { throw 'Ollama is not installed.' }
                $ollama = $commandInfo.Source
            }
            $process = Start-HiddenProcess $ollama @('serve') 'ollama'
            Wait-Service 'Ollama' $process
        }

        'Igris API' {
            $process = Start-HiddenProcess $igris @('start', '--host', '127.0.0.1', '--port', '8000', '--engine', 'ollama', '--agent', 'orchestrator') 'backend-launch'
            $process.WaitForExit(30000) | Out-Null
            if ($process.HasExited -and $process.ExitCode -ne 0) {
                $recovered = $false
                for ($w = 0; $w -lt 10; $w++) {
                    if (Test-Service 'Igris API') { $recovered = $true; break }
                    Start-Sleep -Seconds 2
                }
                if (-not $recovered) {
                    throw "Igris could not start (exit $($process.ExitCode)). See $logDirectory\backend-launch.err.log."
                }
            }
            Wait-Service 'Igris API' $null
        }

        'Web app' {
            $node = Get-IgrisNode
            if (-not (Test-Path -LiteralPath (Join-Path $projectRoot 'frontend\node_modules\vite\bin\vite.js'))) {
                throw 'Install the frontend dependencies once before registering startup.'
            }
            $env:VITE_API_URL = ''
            $env:IGRIS_VITE_PROXY_TARGET = $apiUrl
            $viteArgs = @('node_modules/vite/bin/vite.js')
            if (Test-Path -LiteralPath (Join-Path $projectRoot 'frontend\.igris-web\index.html')) {
                $viteArgs += @('preview', '--outDir', '.igris-web')
            }
            $viteArgs += @('--host', '127.0.0.1', '--port', '5173', '--strictPort')
            $process = Start-HiddenProcess $node $viteArgs 'frontend' (Join-Path $projectRoot 'frontend')
            Wait-Service 'Web app' $process
        }
    }
}

function Test-IgrisPortInUse([int] $Port) {
    $listeners = & netstat.exe -ano -p TCP
    if ($LASTEXITCODE -ne 0) { throw 'Could not check whether the service port is in use.' }
    return [bool]($listeners -match "^\s*TCP\s+\S+:${Port}\s+\S+\s+LISTENING\s+\d+\s*$")
}

function Write-IgrisRecoveryLog([string] $Message) {
    Write-Host $Message
    try {
        New-Item -ItemType Directory -Path $logDirectory -Force | Out-Null
        Add-Content -LiteralPath (Join-Path $logDirectory 'startup.log') -Value "$(Get-Date -Format s) $Message"
    } catch { Write-Warning 'Could not write the Igris recovery log.' }
}

function Repair-IgrisServices([System.Collections.IDictionary] $Services) {
    foreach ($serviceName in $Services.Keys) {
        $serviceState = $Services[$serviceName]
        if (Test-Service $serviceName) {
            $serviceState.Misses = 0
            $serviceState.RetryAfter = [DateTime]::MinValue
            continue
        }
        $serviceState.Misses++
        if ($serviceState.Misses -lt 2 -or [DateTime]::UtcNow -lt $serviceState.RetryAfter) { continue }
        try {
            if (Test-IgrisPortInUse $serviceState.Port) {
                Write-IgrisRecoveryLog "$serviceName is unhealthy but port $($serviceState.Port) is occupied. Waiting for it to become available."
                continue
            }
            if (Test-Service $serviceName) { continue }
            Write-IgrisRecoveryLog "Recovering $serviceName."
            Start-IgrisService $serviceName
            Write-IgrisRecoveryLog "$serviceName is ready again."
            $serviceState.Misses = 0
        } catch {
            Write-IgrisRecoveryLog "$serviceName recovery failed: $($_.Exception.Message)"
        } finally {
            $serviceState.RetryAfter = [DateTime]::UtcNow.AddMinutes(2)
        }
    }
}

function Start-Igris {
    $mutex = [System.Threading.Mutex]::new($false, 'Local\IgrisOpenJarvisStartup')
    $locked = $false
    try {
        try { $locked = $mutex.WaitOne(0) } catch [System.Threading.AbandonedMutexException] { $locked = $true }
        if (-not $locked) { return }

        $services = [ordered]@{
            'Ollama' = @{ Port = 11434; Misses = 1; RetryAfter = [DateTime]::MinValue }
            'Igris API' = @{ Port = 8000; Misses = 1; RetryAfter = [DateTime]::MinValue }
            'Web app' = @{ Port = 5173; Misses = 1; RetryAfter = [DateTime]::MinValue }
        }
        if ($Once) {
            foreach ($serviceName in $services.Keys) {
                if (-not (Test-Service $serviceName)) { Start-IgrisService $serviceName }
            }
        } else {
            Repair-IgrisServices $services
        }

        try {
            $powershell = Join-Path ([Environment]::SystemDirectory) 'WindowsPowerShell\v1.0\powershell.exe'
            $voiceHotkey = Join-Path $PSScriptRoot 'igris-voice-hotkey.ps1'
            Start-HiddenProcess $powershell @('-NoProfile', '-NonInteractive', '-File', ('"' + $voiceHotkey + '"')) 'voice-hotkey' | Out-Null
        } catch {
            Write-Warning 'Igris could not start the Windows voice shortcut helper.'
        }

        if ($OpenBrowser) { Start-Process $webUrl }
        if (Test-Service 'Web app') { Write-Host "Igris is ready at $webUrl" }
        if (-not $Once) {
            try {
                $powershell = Join-Path ([Environment]::SystemDirectory) 'WindowsPowerShell\v1.0\powershell.exe'
                Start-HiddenProcess $powershell @(
                    '-NoProfile', '-NonInteractive', '-File', ('"' + $PSCommandPath + '"'), 'login-briefing'
                ) 'login-briefing' | Out-Null
            } catch {
                Write-Warning 'Igris could not start the sign-in briefing player.'
            }
            Write-Host 'Igris is monitoring its local services. Press Ctrl+C to stop monitoring in this window.'
            while ($true) {
                Start-Sleep -Seconds 30
                Repair-IgrisServices $services
            }
        }
    } finally {
        if ($locked) { $mutex.ReleaseMutex() }
        $mutex.Dispose()
    }
}

switch ($Command) {
    'login-briefing' {
        Start-Sleep -Seconds 30
        if (Test-Service 'Web app') { Play-IgrisSignInBriefing }
    }
    'install' {
        if (-not (Test-Path -LiteralPath $igris)) { throw "Igris is not installed in $projectRoot\.venv." }
        $user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
        $powershell = Join-Path ([Environment]::SystemDirectory) 'WindowsPowerShell\v1.0\powershell.exe'
        $arguments = "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy RemoteSigned -File `"$PSCommandPath`" run"
        if ($OpenBrowser) { $arguments += ' -OpenBrowser' }
        $existingTask = $null
        $legacyTask = $null
        $task = $null
        try {
            $scheduler = Connect-TaskScheduler
            $definition = $scheduler.NewTask(0)
            $definition.RegistrationInfo.Description = 'Start the local Igris stack after sign-in'
            $definition.Principal.UserId = $user
            $definition.Principal.LogonType = 3  # Interactive token
            $definition.Principal.RunLevel = 0  # Limited
            $trigger = $definition.Triggers.Create(9)  # Logon
            $trigger.UserId = $user
            $trigger.Delay = 'PT45S'
            $action = $definition.Actions.Create(0)  # Executable
            $action.Path = $powershell
            $action.Arguments = $arguments
            $action.WorkingDirectory = $projectRoot
            $settings = $definition.Settings
            $settings.DisallowStartIfOnBatteries = $false
            $settings.StopIfGoingOnBatteries = $false
            $settings.StartWhenAvailable = $true
            $settings.MultipleInstances = 2  # Ignore a duplicate start
            $settings.ExecutionTimeLimit = 'PT0S'
            $folder = $scheduler.GetFolder('\')
            $existingTask = Get-StartupTask $folder
            $legacyTask = Get-StartupTask $folder $legacyTaskName
            $task = $folder.RegisterTaskDefinition($taskName, $definition, 6, $user, $null, 3, $null)
            if ($legacyTask) {
                try {
                    $legacyTask.Enabled = $false
                } catch {
                    $task.Enabled = $false
                    throw 'Could not disable the previous startup task. Disabled the new task to prevent duplicate startup.'
                }
            }
        } catch {
            $taskError = $_.Exception.GetBaseException().Message
            if ($existingTask -or $legacyTask -or $task) { throw "Could not update the Igris startup task: $taskError" }
            $shortcutPath = Get-StartupShortcutPath
            if (-not $shortcutPath) { throw "Task Scheduler: $taskError. The Windows Startup folder is unavailable." }
            try {
                $shell = New-Object -ComObject 'WScript.Shell'
                New-Item -ItemType Directory -Path (Split-Path -Parent $shortcutPath) -Force | Out-Null
                $shortcut = $shell.CreateShortcut($shortcutPath)
                $shortcut.TargetPath = $powershell
                $shortcut.Arguments = $arguments
                $shortcut.WorkingDirectory = $projectRoot
                $shortcut.WindowStyle = 7
                $shortcut.Save()
                $legacyShortcut = Get-StartupShortcutPath -Legacy
                if ($legacyShortcut -and (Test-Path -LiteralPath $legacyShortcut)) {
                    try { Remove-Item -LiteralPath $legacyShortcut -ErrorAction Stop }
                    catch {
                        Remove-Item -LiteralPath $shortcutPath -ErrorAction SilentlyContinue
                        throw
                    }
                }
            } catch {
                throw "Task Scheduler: $taskError. Startup shortcut: $($_.Exception.GetBaseException().Message)"
            }
            Write-Host 'Installed the Igris Startup shortcut. Igris starts automatically at sign-in.'
            if (-not $RegisterOnly) {
                Start-Process -FilePath $powershell -ArgumentList $arguments -WorkingDirectory $projectRoot -WindowStyle Hidden
            }
            return
        }
        foreach ($shortcutPath in @((Get-StartupShortcutPath), (Get-StartupShortcutPath -Legacy))) {
            if ($shortcutPath -and (Test-Path -LiteralPath $shortcutPath)) {
                Remove-Item -LiteralPath $shortcutPath
            }
        }
        Write-Host "Registered $taskName. Igris starts automatically at sign-in."
        if (-not $RegisterOnly) {
            try { $task.Run($null) | Out-Null } catch { Write-Warning 'The task was registered but could not be started immediately.' }
        }
    }
    'run' {
        try {
            Start-Igris
        } catch {
            $failure = $_
            try {
                New-Item -ItemType Directory -Path $logDirectory -Force | Out-Null
                Add-Content -LiteralPath (Join-Path $logDirectory 'startup.log') `
                    -Value "$(Get-Date -Format s) $($failure.Exception.Message)"
            } catch { }
            throw $failure
        }
    }
    'status' {
        try {
            $folder = (Connect-TaskScheduler).GetFolder('\')
            $task = Get-StartupTask $folder
            if (-not $task) { $task = Get-StartupTask $folder $legacyTaskName }
            if ($task) {
                $state = @('unknown', 'disabled', 'queued', 'ready', 'running')[[int]$task.State]
                Write-Host "Startup task: $state (last result $($task.LastTaskResult))"
            } else { Write-Host 'Startup task: not registered' }
        } catch { Write-Host "Startup task: $($_.Exception.GetBaseException().Message)" }
        $shortcutPath = Get-StartupShortcutPath
        if ($shortcutPath -and (Test-Path -LiteralPath $shortcutPath)) { Write-Host 'Startup shortcut: installed' }
        else { Write-Host 'Startup shortcut: not installed' }
        foreach ($service in @('Ollama', 'Igris API', 'Web app')) {
            $state = if (Test-Service $service) { 'ready' } else { 'offline' }
            Write-Host "${service}: $state"
        }
        try {
            $info = Invoke-RestMethod "$apiUrl/v1/info" -Headers $headers -TimeoutSec 3
            if ($info.model) { Write-Host "Model: $($info.model)" }
        } catch { }
        Write-Host "Web app: $webUrl"
    }
    'uninstall' {
        foreach ($shortcutPath in @((Get-StartupShortcutPath), (Get-StartupShortcutPath -Legacy))) {
            if ($shortcutPath -and (Test-Path -LiteralPath $shortcutPath)) {
                Remove-Item -LiteralPath $shortcutPath
                Write-Host 'Removed an Igris Startup shortcut.'
            }
        }
        try {
            $folder = (Connect-TaskScheduler).GetFolder('\')
            foreach ($name in @($taskName, $legacyTaskName)) {
                $task = Get-StartupTask $folder $name
                if ($task) {
                    if ($task.State -eq 4) { $task.Stop(0) }
                    $folder.DeleteTask($name, 0)
                    Write-Host "Removed $name."
                }
            }
        } catch { Write-Warning "Could not check Task Scheduler: $($_.Exception.GetBaseException().Message)" }
    }
}
