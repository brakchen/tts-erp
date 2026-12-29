#Requires -Version 5.1
[CmdletBinding()]
param(
    [ValidateSet('Check', 'DryRun', 'Apply')][string]$Mode = 'Check',
    [string]$RepositoryRoot,
    [string]$InstallDir = (Join-Path $env:LOCALAPPDATA 'TtsErpVideoEncoder'),
    [string]$Python = 'F:\MiniMax Work Result\video-same-style-search\demo\.venv-gpu\Scripts\pythonw.exe',
    [string]$EncoderApp = 'D:\douzy_vector\sq_v1\app',
    [string]$SshTarget = 'tts-erp-prod',
    [int]$Port = 9765
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
if (-not $RepositoryRoot) { $RepositoryRoot = Join-Path $PSScriptRoot '../..' }
$repo = [IO.Path]::GetFullPath($RepositoryRoot)
$source = Join-Path $repo 'tts_erp_v2/video_search/encoder_worker.py'
$installed = Join-Path $InstallDir 'encoder_worker.py'
$ssh = Join-Path $env:SystemRoot 'System32/OpenSSH/ssh.exe'
$workerTask = 'TtsErpVideoEncoder'
$tunnelTask = 'TtsErpVideoEncoderTunnel'
$plan = [pscustomobject]@{
    mode = $Mode; source = $source; installDir = $InstallDir; python = $Python
    encoderApp = $EncoderApp; sshTarget = $SshTarget; port = $Port
    tasks = @($workerTask, $tunnelTask)
}
if ($Mode -eq 'DryRun') { $plan | ConvertTo-Json -Depth 4; exit 0 }
if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) { throw 'WINDOWS_REQUIRED' }
if ($Mode -eq 'Apply') {
    foreach ($path in @($source, $Python, $ssh, (Join-Path $EncoderApp 'encoder/enc.py'))) {
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "MISSING_$path" }
    }
    foreach ($name in @($workerTask, $tunnelTask)) {
        $task = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
        if ($task) { Stop-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue }
    }
    [IO.Directory]::CreateDirectory($InstallDir) | Out-Null
    Copy-Item -LiteralPath $source -Destination $installed -Force
    $principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
    $trigger = New-ScheduledTaskTrigger -AtLogOn
    $settings = New-ScheduledTaskSettingsSet -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable
    $workerArgs = '-B -u "{0}" --app "{1}" --port {2}' -f $installed, $EncoderApp, $Port
    $workerAction = New-ScheduledTaskAction -Execute $Python -Argument $workerArgs -WorkingDirectory $InstallDir
    Register-ScheduledTask -TaskName $workerTask -Action $workerAction -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null
    $tunnelArgs = '-N -T -o BatchMode=yes -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -o ServerAliveCountMax=3 -R 127.0.0.1:{0}:127.0.0.1:{0} {1}' -f $Port, $SshTarget
    $tunnelAction = New-ScheduledTaskAction -Execute $ssh -Argument $tunnelArgs -WorkingDirectory $InstallDir
    Register-ScheduledTask -TaskName $tunnelTask -Action $tunnelAction -Trigger $trigger -Settings $settings -Principal $principal -Force | Out-Null
    Start-ScheduledTask -TaskName $workerTask
    Start-ScheduledTask -TaskName $tunnelTask
}
$issues = [Collections.Generic.List[string]]::new()
foreach ($path in @($installed, $Python, $ssh)) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { $issues.Add("MISSING_$path") }
}
if ((Test-Path -LiteralPath $source -PathType Leaf) -and (Test-Path -LiteralPath $installed -PathType Leaf)) {
    if ((Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash -ne (Get-FileHash -LiteralPath $installed -Algorithm SHA256).Hash) {
        $issues.Add('ENCODER_VERSION_MISMATCH')
    }
}
foreach ($name in @($workerTask, $tunnelTask)) {
    $task = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
    if (-not $task) { $issues.Add("TASK_MISSING_$name") }
    elseif ($task.State -ne 'Running') { $issues.Add("TASK_NOT_RUNNING_$name") }
}
$localHealth = $null
try { $localHealth = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/healthz" -TimeoutSec 5 }
catch { $issues.Add('ENCODER_UNHEALTHY') }
$remoteHealth = $null
if (Test-Path -LiteralPath $ssh -PathType Leaf) {
    $remoteHealth = & $ssh -o BatchMode=yes -o ConnectTimeout=10 $SshTarget "curl --fail --silent --show-error http://127.0.0.1:$Port/healthz" 2>$null
    if ($LASTEXITCODE -ne 0) { $issues.Add('TUNNEL_UNHEALTHY') }
}
$result = [pscustomobject]@{
    ok = $issues.Count -eq 0; mode = $Mode; issues = $issues
    localHealth = $localHealth; remoteHealth = $remoteHealth
    tasks = @($workerTask, $tunnelTask); installDir = $InstallDir
}
$result | ConvertTo-Json -Depth 6
if ($issues.Count) { exit 1 }
