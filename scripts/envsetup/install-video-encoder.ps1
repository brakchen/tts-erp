#Requires -Version 5.1
[CmdletBinding()]
param(
    [ValidateSet('Check', 'DryRun', 'Apply')][string]$Mode = 'Check',
    [Alias('dry-run')][switch]$DryRun,
    [switch]$Check,
    [string]$RepositoryRoot,
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'TtsErpVideoEncoder'),
    [string]$Python = 'F:\MiniMax Work Result\video-same-style-search\demo\.venv-gpu\Scripts\pythonw.exe',
    [string]$EncoderApp = 'D:\douzy_vector\sq_v1\app',
    [string]$SshTarget = 'tts-erp-prod',
    [int]$Port = 9765
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
if ($DryRun) { $Mode = 'DryRun' } elseif ($Check) { $Mode = 'Check' }
if (-not $RepositoryRoot) { $RepositoryRoot = Join-Path $PSScriptRoot '../..' }
$repo = [IO.Path]::GetFullPath($RepositoryRoot)
$source = Join-Path $repo 'tts_erp_v2/video_search/encoder_worker.py'
$installed = Join-Path $InstallDir 'encoder_worker.py'
$ssh = Join-Path $env:SystemRoot 'System32/OpenSSH/ssh.exe'
$cmdExe = Join-Path $env:SystemRoot 'System32/cmd.exe'
$startupDir = [IO.Path]::GetFullPath((Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Startup'))
$workerLauncher = Join-Path $startupDir 'TtsErpVideoEncoder.cmd'
$tunnelLauncher = Join-Path $startupDir 'TtsErpVideoEncoderTunnel.cmd'
$workerArgs = '-B -u "{0}" --app "{1}" --port {2}' -f $installed, $EncoderApp, $Port
$tunnelArgs = '-N -T -o BatchMode=yes -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -o ServerAliveCountMax=3 -R 127.0.0.1:{0}:127.0.0.1:{0} {1}' -f $Port, $SshTarget
$workerCommand = '"{0}" {1}' -f $Python, $workerArgs
$tunnelCommand = '"{0}" {1}' -f $ssh, $tunnelArgs
$workerSupervisorCommand = '"{0}" /c start "" /min "{1}"' -f $cmdExe, $workerLauncher
$tunnelSupervisorCommand = '"{0}" /c start "" /min "{1}"' -f $cmdExe, $tunnelLauncher
$workerLauncherContent = "@echo off`r`ncd /d `"$InstallDir`"`r`ncurl.exe --fail --silent http://127.0.0.1:$Port/healthz >nul 2>&1`r`nif %errorlevel% == 0 exit /b 0`r`n:restart`r`n$workerCommand`r`ntimeout /t 5 /nobreak >nul`r`ngoto restart`r`n"
$tunnelLauncherContent = "@echo off`r`ncd /d `"$InstallDir`"`r`ncurl.exe --fail --silent http://127.0.0.1:$Port/healthz >nul 2>&1`r`nif %errorlevel% == 0 exit /b 0`r`n:restart`r`n$tunnelCommand`r`ntimeout /t 5 /nobreak >nul`r`ngoto restart`r`n"
$plan = [pscustomobject]@{
    mode = $Mode; source = $source; installDir = $InstallDir; python = $Python
    encoderApp = $EncoderApp; sshTarget = $SshTarget; port = $Port
    startupFiles = @($workerLauncher, $tunnelLauncher)
}
if ($Mode -eq 'DryRun') { $plan | ConvertTo-Json -Depth 4; exit 0 }
if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) { throw 'WINDOWS_REQUIRED' }
if ($Mode -eq 'Apply') {
    foreach ($path in @($source, $Python, $ssh, (Join-Path $EncoderApp 'encoder/enc.py'))) {
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "MISSING_$path" }
    }
    foreach ($process in (Get-CimInstance Win32_Process -Filter "Name='cmd.exe'" -ErrorAction SilentlyContinue)) {
        if ($process.CommandLine -and ($process.CommandLine.Contains($workerLauncher) -or $process.CommandLine.Contains($tunnelLauncher))) {
            Stop-Process -Id $process.ProcessId -Force -ErrorAction SilentlyContinue
        }
    }
    foreach ($process in (Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" -ErrorAction SilentlyContinue)) {
        if ($process.CommandLine -and $process.CommandLine.Contains($installed)) {
            Stop-Process -Id $process.ProcessId -Force -ErrorAction SilentlyContinue
        }
    }
    foreach ($process in (Get-CimInstance Win32_Process -Filter "Name='ssh.exe'" -ErrorAction SilentlyContinue)) {
        if ($process.CommandLine -and $process.CommandLine.Contains("-R 127.0.0.1:$Port")) {
            Stop-Process -Id $process.ProcessId -Force -ErrorAction SilentlyContinue
        }
    }
    Start-Sleep -Milliseconds 500
    [IO.Directory]::CreateDirectory($InstallDir) | Out-Null
    [IO.Directory]::CreateDirectory($startupDir) | Out-Null
    Copy-Item -LiteralPath $source -Destination $installed -Force
    [IO.File]::WriteAllText($workerLauncher, $workerLauncherContent, [Text.Encoding]::ASCII)
    [IO.File]::WriteAllText($tunnelLauncher, $tunnelLauncherContent, [Text.Encoding]::ASCII)
    $workerCreate = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = $workerSupervisorCommand; CurrentDirectory = $InstallDir }
    if ($workerCreate.ReturnValue -ne 0) { throw "WORKER_CREATE_FAILED_$($workerCreate.ReturnValue)" }
    $tunnelCreate = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = $tunnelSupervisorCommand; CurrentDirectory = $InstallDir }
    if ($tunnelCreate.ReturnValue -ne 0) { throw "TUNNEL_CREATE_FAILED_$($tunnelCreate.ReturnValue)" }
}
$issues = [Collections.Generic.List[string]]::new()
foreach ($path in @($installed, $Python, $ssh, $workerLauncher, $tunnelLauncher)) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { $issues.Add("MISSING_$path") }
}
if ((Test-Path -LiteralPath $source -PathType Leaf) -and (Test-Path -LiteralPath $installed -PathType Leaf)) {
    if ((Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash -ne (Get-FileHash -LiteralPath $installed -Algorithm SHA256).Hash) {
        $issues.Add('ENCODER_VERSION_MISMATCH')
    }
}
foreach ($entry in @(
    @{ path = $workerLauncher; expected = $workerLauncherContent; code = 'WORKER_STARTUP_MISMATCH' },
    @{ path = $tunnelLauncher; expected = $tunnelLauncherContent; code = 'TUNNEL_STARTUP_MISMATCH' }
)) {
    if ((Test-Path -LiteralPath $entry.path -PathType Leaf) -and [IO.File]::ReadAllText($entry.path) -ne $entry.expected) {
        $issues.Add($entry.code)
    }
    $supervisorCount = @(Get-CimInstance Win32_Process -Filter "Name='cmd.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -and $_.CommandLine.Contains($entry.path) }).Count
    if ($supervisorCount -ne 1) { $issues.Add("SUPERVISOR_COUNT_$($entry.code)") }
}
$localHealth = $null
for ($attempt = 0; $attempt -lt 20 -and -not $localHealth; $attempt++) {
    try { $localHealth = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/healthz" -TimeoutSec 3 }
    catch { Start-Sleep -Milliseconds 500 }
}
if (-not $localHealth) { $issues.Add('ENCODER_UNHEALTHY') }
$remoteHealth = $null
if (Test-Path -LiteralPath $ssh -PathType Leaf) {
    for ($attempt = 0; $attempt -lt 20 -and -not $remoteHealth; $attempt++) {
        try {
            $remoteHealth = & $ssh -o BatchMode=yes -o ConnectTimeout=5 $SshTarget "curl --fail --silent --show-error http://127.0.0.1:$Port/healthz" 2>$null
            if ($LASTEXITCODE -ne 0) { $remoteHealth = $null; Start-Sleep -Milliseconds 500 }
        } catch { $remoteHealth = $null; Start-Sleep -Milliseconds 500 }
    }
    if (-not $remoteHealth) { $issues.Add('TUNNEL_UNHEALTHY') }
}
$result = [pscustomobject]@{
    ok = $issues.Count -eq 0; mode = $Mode; issues = $issues
    localHealth = $localHealth; remoteHealth = $remoteHealth
    startupFiles = @($workerLauncher, $tunnelLauncher); installDir = $InstallDir
}
$result | ConvertTo-Json -Depth 6
if ($issues.Count) { exit 1 }
