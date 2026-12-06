<#
Install the tts-erp device bridge on a Windows host.

The bridge is a single Go executable (``bridge.exe``, windowsgui subsystem): it
needs no Node.js runtime and opens no console window. Check/DryRun never change
state. Apply builds the executable when Go is available (or reuses an existing
one), fetches the pinned scrcpy server, writes tools/device_bridge/.env when
needed, and registers a per-user scheduled task that starts at logon. Running at
logon keeps the current user's ADB authorization keys visible to the bridge.

The bridge itself stays on 127.0.0.1. Publish it to browsers through the
frp + Nginx subdomain recipe in docs/video-publish/daily/device-control.md.

Usage:
  pwsh -NoProfile -File scripts/envsetup/install-device-bridge.ps1 -Mode Check
  pwsh -NoProfile -File scripts/envsetup/install-device-bridge.ps1 -Mode DryRun
  $env:TTS_ERP_DEVICE_BRIDGE_SECRET = '<at least 32 chars>'
  pwsh -NoProfile -File scripts/envsetup/install-device-bridge.ps1 -Mode Apply `
    -AllowedOrigins 'https://chen.daqiangplatform.com'
  pwsh -NoProfile -File scripts/envsetup/install-device-bridge.ps1 -Mode Uninstall
#>
[CmdletBinding()]
param(
    [ValidateSet('Check', 'DryRun', 'Apply', 'Uninstall')][string]$Mode = 'Check',
    [string]$RepositoryRoot,
    [string]$BridgeDirectory,
    [string]$BridgeHost = '127.0.0.1',
    [int]$Port = 15038,
    [string]$AllowedOrigins = 'https://chen.daqiangplatform.com',
    [string]$BridgeSecret,
    [string]$ErpApiUrl,
    [string]$ErpApiKey,
    [switch]$BundleAdb,
    [string]$PlatformToolsZip,
    [string]$TaskName = 'TtsErpDeviceBridge',
    [string]$TaskPath = '\TtsErp\',
    [switch]$NoStart
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

if (-not $BridgeDirectory) {
    if (-not $RepositoryRoot) { $RepositoryRoot = Join-Path $PSScriptRoot '../..' }
    $repo = (Resolve-Path -LiteralPath $RepositoryRoot).Path
    $BridgeDirectory = Join-Path $repo 'tools/device_bridge'
}
$bridge = (Resolve-Path -LiteralPath $BridgeDirectory).Path
$bridgeExe = Join-Path $bridge 'bridge.exe'
$envFile = Join-Path $bridge '.env'
$sealedFile = Join-Path $bridge '.env.enc'
$serverFile = Join-Path $bridge 'assets/scrcpy-server-v3.3.3'
$platformTools = Join-Path $bridge 'platform-tools'
$PlatformToolsVersion = '37.0.3'
$PlatformToolsUrl = 'https://dl.google.com/android/repository/platform-tools_r37.0.3-win.zip'
$PlatformToolsSha256 = '89d108360a3bf2924d3bea837239edaccc22fd6ff5befd3787c4348a9fe4f09d'
$taskPath = $TaskPath
if (-not $taskPath.StartsWith('\')) { $taskPath = '\' + $taskPath }
if (-not $taskPath.EndsWith('\')) { $taskPath += '\' }
$userName = [Security.Principal.WindowsIdentity]::GetCurrent().Name

function Get-GoCommand {
    return Get-Command go -ErrorAction SilentlyContinue
}

function Invoke-BridgeBuild {
    $go = Get-GoCommand
    if (-not $go) { throw 'BRIDGE_BINARY_MISSING_AND_GO_NOT_FOUND' }
    Push-Location -LiteralPath $bridge
    try {
        & $go.Source build '-trimpath' '-ldflags=-s -w -H=windowsgui' '-o' 'bridge.exe' '.'
        if ($LASTEXITCODE -ne 0) { throw 'BRIDGE_BUILD_FAILED' }
    } finally {
        Pop-Location
    }
}

function Install-PlatformTools {
    $adb = Join-Path $platformTools 'adb.exe'
    $properties = Join-Path $platformTools 'source.properties'
    if ((Test-Path -LiteralPath $adb -PathType Leaf) -and (Test-Path -LiteralPath $properties -PathType Leaf)) {
        $revision = (Get-Content -LiteralPath $properties | Where-Object { $_ -like 'Pkg.Revision=*' }) -replace '^Pkg.Revision=', ''
        if ($revision.Trim() -eq $PlatformToolsVersion) { return }
    }

    $tempRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("tts-platform-tools-" + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $tempRoot -Force | Out-Null
    try {
        $zip = $PlatformToolsZip
        if (-not $zip) {
            $zip = Join-Path $tempRoot 'platform-tools.zip'
            Invoke-WebRequest -Uri $PlatformToolsUrl -OutFile $zip -UseBasicParsing
        }
        $actual = (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($actual -ne $PlatformToolsSha256) { throw 'PLATFORM_TOOLS_CHECKSUM_MISMATCH' }

        Expand-Archive -LiteralPath $zip -DestinationPath $tempRoot -Force
        New-Item -ItemType Directory -Path $platformTools -Force | Out-Null
        foreach ($name in 'adb.exe', 'AdbWinApi.dll', 'AdbWinUsbApi.dll', 'NOTICE.txt', 'source.properties', 'libwinpthread-1.dll') {
            $source = Join-Path $tempRoot "platform-tools/$name"
            if (Test-Path -LiteralPath $source -PathType Leaf) {
                Copy-Item -LiteralPath $source -Destination (Join-Path $platformTools $name) -Force
            }
        }
    } finally {
        Remove-Item -LiteralPath $tempRoot -Recurse -Force -ErrorAction SilentlyContinue
    }
}

function Read-SealedSecret([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $null }
    if ([System.Environment]::OSVersion.Platform -ne [System.PlatformID]::Win32NT) { return $null }
    try {
        Add-Type -AssemblyName System.Security -ErrorAction SilentlyContinue
        $bytes = [System.IO.File]::ReadAllBytes($Path)
        $plain = [System.Security.Cryptography.ProtectedData]::Unprotect(
            $bytes, $null, [System.Security.Cryptography.DataProtectionScope]::CurrentUser)
        $text = [System.Text.Encoding]::UTF8.GetString($plain)
        foreach ($line in ($text -split "`r?`n")) {
            if ($line -match '^DEVICE_BRIDGE_SECRET=(.*)$') {
                return $Matches[1].Trim().Trim('"').Trim("'")
            }
        }
    } catch {
        return $null
    }
    return $null
}

function Read-EnvFile([string]$Path) {
    $values = [ordered]@{}
    if (Test-Path -LiteralPath $Path -PathType Leaf) {
        foreach ($line in Get-Content -LiteralPath $Path) {
            $trimmed = $line.Trim()
            if (-not $trimmed -or $trimmed.StartsWith('#')) { continue }
            $separator = $trimmed.IndexOf('=')
            if ($separator -lt 1) { continue }
            $values[$trimmed.Substring(0, $separator).Trim()] = $trimmed.Substring($separator + 1).Trim()
        }
    }
    return $values
}

function Protect-SecretFile([string]$Path) {
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    & icacls.exe $Path /inheritance:r /grant:r "*${sid}:(F)" "*S-1-5-18:(F)" "*S-1-5-32-544:(F)" | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'SECRET_ACL_FAILED' }
}

function Write-EnvFile([string]$Path, $Values) {
    $preferred = @(
        'DEVICE_BRIDGE_HOST',
        'DEVICE_BRIDGE_PORT',
        'DEVICE_BRIDGE_SECRET',
        'DEVICE_BRIDGE_ALLOWED_ORIGINS',
        'DEVICE_BRIDGE_SCRCPY_SERVER',
        'ADB_SERVER_HOST',
        'ADB_SERVER_PORT',
        'TTS_ERP_API_URL',
        'TTS_ERP_API_KEY',
        'DEVICE_PRESENCE_INTERVAL_SECONDS'
    )
    $lines = New-Object System.Collections.Generic.List[string]
    $lines.Add('# Generated by scripts/envsetup/install-device-bridge.ps1')
    $lines.Add('# Keep this file private; the bridge verifies ERP-issued HMAC tokens.')
    foreach ($key in $preferred) {
        if ($Values.Contains($key) -and $Values[$key]) {
            $lines.Add("$key=$($Values[$key])")
        }
    }
    foreach ($key in $Values.Keys) {
        if ($preferred -notcontains $key) {
            $lines.Add("$key=$($Values[$key])")
        }
    }
    $content = ($lines -join "`r`n") + "`r`n"
    $existing = if (Test-Path -LiteralPath $Path -PathType Leaf) { Get-Content -LiteralPath $Path -Raw } else { '' }
    if ($existing -ne $content) {
        [IO.File]::WriteAllText($Path, $content, (New-Object System.Text.UTF8Encoding($false)))
    }
    Protect-SecretFile $Path
}

function Test-TaskPresent {
    return $null -ne (Get-ScheduledTask -TaskName $TaskName -TaskPath $taskPath -ErrorAction SilentlyContinue)
}

function Get-Health {
    try {
        return Invoke-RestMethod -Uri "http://127.0.0.1:$Port/healthz" -TimeoutSec 2
    } catch {
        return $null
    }
}

function Stop-BridgeProcess {
    foreach ($process in Get-CimInstance Win32_Process -Filter "Name='bridge.exe'" -ErrorAction SilentlyContinue) {
        if ($process.ExecutablePath -and $process.ExecutablePath.Equals($bridgeExe, [StringComparison]::OrdinalIgnoreCase)) {
            Stop-Process -Id $process.ProcessId -Force -ErrorAction SilentlyContinue
        }
    }
    Start-Sleep -Milliseconds 300
}

if (-not (Test-Path -LiteralPath $bridgeExe -PathType Leaf) -and
    -not (Test-Path -LiteralPath (Join-Path $bridge 'main.go') -PathType Leaf)) {
    throw 'BRIDGE_BINARY_MISSING'
}

$go = Get-GoCommand
$bridgeExePresent = Test-Path -LiteralPath $bridgeExe -PathType Leaf

$adbCommand = Get-Command adb -ErrorAction SilentlyContinue
$adbDevices = @()
if ($adbCommand) {
    try {
        $adbDevices = @((& $adbCommand.Source devices) | Where-Object { $_ -match '\tdevice$' })
    } catch {
        $adbDevices = @()
    }
}

$existing = Read-EnvFile $envFile
$secret = $BridgeSecret
if (-not $secret) { $secret = $env:TTS_ERP_DEVICE_BRIDGE_SECRET }
if (-not $secret -and $existing.Contains('DEVICE_BRIDGE_SECRET')) { $secret = $existing['DEVICE_BRIDGE_SECRET'] }
if (-not $secret) { $secret = Read-SealedSecret $sealedFile }
if (-not $secret -and $Mode -eq 'Apply') {
    $secure = Read-Host -AsSecureString 'DEVICE_BRIDGE_SECRET (at least 32 characters)'
    $secret = (New-Object System.Net.NetworkCredential('', $secure)).Password
}
$secretPresent = [bool]$secret
$secretLengthOk = $secretPresent -and $secret.Length -ge 32

$values = Read-EnvFile $envFile
if ($PSBoundParameters.ContainsKey('BridgeHost')) { $values['DEVICE_BRIDGE_HOST'] = $BridgeHost }
elseif (-not $values.Contains('DEVICE_BRIDGE_HOST')) { $values['DEVICE_BRIDGE_HOST'] = '127.0.0.1' }
if ($PSBoundParameters.ContainsKey('Port')) { $values['DEVICE_BRIDGE_PORT'] = [string]$Port }
elseif (-not $values.Contains('DEVICE_BRIDGE_PORT')) { $values['DEVICE_BRIDGE_PORT'] = '15038' }
if ($PSBoundParameters.ContainsKey('AllowedOrigins')) { $values['DEVICE_BRIDGE_ALLOWED_ORIGINS'] = $AllowedOrigins }
elseif (-not $values.Contains('DEVICE_BRIDGE_ALLOWED_ORIGINS')) { $values['DEVICE_BRIDGE_ALLOWED_ORIGINS'] = 'https://chen.daqiangplatform.com' }
if ($secret) { $values['DEVICE_BRIDGE_SECRET'] = $secret }
if (-not $values.Contains('DEVICE_BRIDGE_SCRCPY_SERVER')) {
    $values['DEVICE_BRIDGE_SCRCPY_SERVER'] = $serverFile
} elseif (-not [IO.Path]::IsPathRooted([string]$values['DEVICE_BRIDGE_SCRCPY_SERVER'])) {
    $values['DEVICE_BRIDGE_SCRCPY_SERVER'] = Join-Path $bridge ([string]$values['DEVICE_BRIDGE_SCRCPY_SERVER'])
}
if (-not $values.Contains('ADB_SERVER_HOST')) { $values['ADB_SERVER_HOST'] = '127.0.0.1' }
if (-not $values.Contains('ADB_SERVER_PORT')) { $values['ADB_SERVER_PORT'] = '5037' }
if ($PSBoundParameters.ContainsKey('ErpApiUrl')) { $values['TTS_ERP_API_URL'] = $ErpApiUrl }
if ($PSBoundParameters.ContainsKey('ErpApiKey')) { $values['TTS_ERP_API_KEY'] = $ErpApiKey }
if ($values.Contains('DEVICE_BRIDGE_PORT')) { $Port = [int]$values['DEVICE_BRIDGE_PORT'] }

$task = Get-ScheduledTask -TaskName $TaskName -TaskPath $taskPath -ErrorAction SilentlyContinue
$taskInfo = if ($task) { Get-ScheduledTaskInfo -TaskName $TaskName -TaskPath $taskPath } else { $null }
$health = Get-Health
$serverPresent = Test-Path -LiteralPath $serverFile -PathType Leaf

$plan = [ordered]@{
    mode = $Mode
    bridgeDirectory = $bridge
    bridgeBinary = $bridgeExe
    bridgeBinaryPresent = [bool]$bridgeExePresent
    go = if ($go) { $go.Source } else { $null }
    adb = if ($adbCommand) { $adbCommand.Source } else { $null }
    adbDeviceCount = $adbDevices.Count
    envPresent = (Test-Path -LiteralPath $envFile -PathType Leaf)
    secretPresent = $secretPresent
    secretLengthOk = [bool]$secretLengthOk
    scrcpyServerPresent = $serverPresent
    bundleAdb = [bool]$BundleAdb
    sealedConfigPresent = Test-Path -LiteralPath $sealedFile -PathType Leaf
    platformToolsPresent = Test-Path -LiteralPath (Join-Path $platformTools 'adb.exe') -PathType Leaf
    taskName = $TaskName
    taskPath = $taskPath
    taskPresent = [bool]$task
    taskState = if ($task) { $task.State } else { $null }
    taskLastResult = if ($taskInfo) { $taskInfo.LastTaskResult } else { $null }
    health = if ($health) { $health.status } else { $null }
    actions = @(
        'Build bridge.exe with Go when it is missing (windowsgui, no console window)',
        'Run bridge.exe -fetch-server (scrcpy-server 3.3.3 SHA-256)',
        'Download and verify platform-tools when -BundleAdb is set',
        'Write tools/device_bridge/.env with current-user/SYSTEM/Administrators ACL',
        "Register scheduled task $taskPath$TaskName at logon for $userName",
        'Start the task unless -NoStart is set'
    )
}

if ($Mode -eq 'DryRun') {
    $plan['buildNeeded'] = -not $bridgeExePresent
    $plan | ConvertTo-Json -Depth 6
    exit 0
}

if ($Mode -eq 'Uninstall') {
    if ($task) {
        Stop-ScheduledTask -TaskName $TaskName -TaskPath $taskPath -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $TaskName -TaskPath $taskPath -Confirm:$false
        $plan['removed'] = $true
    } else {
        $plan['removed'] = $false
    }
    Stop-BridgeProcess
    $plan['health'] = if (Get-Health) { 'ok' } else { $null }
    $plan | ConvertTo-Json -Depth 6
    exit 0
}

if ($Mode -eq 'Check') {
    $ok = $bridgeExePresent -and $serverPresent -and $secretLengthOk
    $plan['ok'] = $ok
    if (-not $bridgeExePresent) { $plan['reasonCode'] = 'BRIDGE_BINARY_MISSING' }
    elseif (-not $serverPresent) { $plan['reasonCode'] = 'SCRCPY_SERVER_MISSING' }
    elseif (-not $secretLengthOk) { $plan['reasonCode'] = 'BRIDGE_SECRET_MISSING_OR_SHORT' }
    $plan | ConvertTo-Json -Depth 6
    if (-not $ok) { exit 2 }
    exit 0
}

if (Test-Path -LiteralPath $sealedFile -PathType Leaf) {
    throw 'SEALED_CONFIG_PRESENT: delete .env.enc before re-running Apply, or keep using the sealed config'
}
if (-not $secretLengthOk) { throw 'BRIDGE_SECRET_MISSING_OR_SHORT_32' }

if (-not $bridgeExePresent) {
    Invoke-BridgeBuild
    $bridgeExePresent = Test-Path -LiteralPath $bridgeExe -PathType Leaf
    if (-not $bridgeExePresent) { throw 'BRIDGE_BUILD_FAILED' }
}

if ($BundleAdb) { Install-PlatformTools }

$fetch = Start-Process -FilePath $bridgeExe -ArgumentList '-fetch-server' `
    -WorkingDirectory $bridge -Wait -PassThru -NoNewWindow
if ($fetch.ExitCode -ne 0) { throw 'SCRCPY_SERVER_FETCH_FAILED' }

Write-EnvFile $envFile $values

if ($task) {
    Stop-ScheduledTask -TaskName $TaskName -TaskPath $taskPath -ErrorAction SilentlyContinue
}
Stop-BridgeProcess
$action = New-ScheduledTaskAction -Execute $bridgeExe -WorkingDirectory $bridge
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $userName
$principal = New-ScheduledTaskPrincipal -UserId $userName -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -RestartCount 999 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -MultipleInstances IgnoreNew
Register-ScheduledTask `
    -TaskName $TaskName `
    -TaskPath $taskPath `
    -Action $action `
    -Trigger $trigger `
    -Principal $principal `
    -Settings $settings `
    -Description 'tts-erp device bridge (ADB Server WebSocket relay, Go)' `
    -Force | Out-Null

$started = $false
if (-not $NoStart) {
    Start-ScheduledTask -TaskName $TaskName -TaskPath $taskPath
    for ($attempt = 0; $attempt -lt 20; $attempt++) {
        Start-Sleep -Milliseconds 500
        $health = Get-Health
        if ($health) { $started = $true; break }
    }
}
if (-not $NoStart -and -not $started) { throw 'BRIDGE_HEALTH_FAILED' }

$registered = Get-ScheduledTask -TaskName $TaskName -TaskPath $taskPath -ErrorAction SilentlyContinue
$registeredInfo = if ($registered) { Get-ScheduledTaskInfo -TaskName $TaskName -TaskPath $taskPath } else { $null }
$plan['ok'] = $true
$plan['bridgeBinaryPresent'] = $true
$plan['envPresent'] = $true
$plan['envWritten'] = $true
$plan['taskPresent'] = [bool]$registered
$plan['taskRegistered'] = [bool]$registered
$plan['taskState'] = if ($registered) { $registered.State } else { $null }
$plan['taskLastResult'] = if ($registeredInfo) { $registeredInfo.LastTaskResult } else { $null }
$plan['started'] = $started
$plan['health'] = if ($health) { $health.status } else { $null }
$plan | ConvertTo-Json -Depth 6
