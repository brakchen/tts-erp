#Requires -Version 7.2
[CmdletBinding()]
param(
    [ValidateSet('Wizard','Check','DryRun','Apply','Repair','Rollback','Uninstall')][string]$Mode='Wizard',
    [switch]$AllowDevelopment,
    [string]$TrustedThumbprint
)
$ErrorActionPreference='Stop'
$name='TtsDeviceAgent'
$root=Join-Path $env:ProgramFiles $name
$versions=Join-Path $root versions
$prior=Join-Path $root previous.txt
function Confirm-AgentPackage([string]$Dir) {
    $manifest=Join-Path $Dir SHA256SUMS
    if (Test-Path -LiteralPath "$Dir/DEVELOPMENT") {
        if (!$AllowDevelopment) { throw 'UNSIGNED_DEVELOPMENT_PACKAGE' }
        Write-Warning '未签名开发包，仅限隔离测试。'
    } else {
        if (!$TrustedThumbprint) { throw 'TRUSTED_PUBLISHER_REQUIRED' }
        Add-Type -AssemblyName System.Security.Cryptography.Pkcs
        $cms=[Security.Cryptography.Pkcs.SignedCms]::new([Security.Cryptography.Pkcs.ContentInfo]::new([IO.File]::ReadAllBytes($manifest)),$true)
        $cms.Decode([IO.File]::ReadAllBytes("$manifest.p7s"))
        $cms.CheckSignature($false)
        if ($cms.SignerInfos.Count -ne 1 -or $cms.SignerInfos[0].Certificate.Thumbprint -ne $TrustedThumbprint) { throw 'PUBLISHER_MISMATCH' }
        foreach($file in 'setup.ps1','install-device-agent.ps1','agent.exe','agentctl.exe','tray.exe'){
            $signed=Get-AuthenticodeSignature -LiteralPath "$Dir/$file"
            if ($signed.Status -ne 'Valid' -or $signed.SignerCertificate.Thumbprint -ne $TrustedThumbprint) { throw 'SIGNATURE_INVALID' }
        }
    }
    $files=@{}
    foreach ($line in Get-Content -LiteralPath $manifest) {
        if ($line -notmatch '^([a-f0-9]{64})  ([A-Za-z0-9._+/-]+)$') { throw 'INVALID_MANIFEST' }
        $hash=$Matches[1]; $file=$Matches[2]
        if ($file.Contains('..') -or $file.StartsWith('/') -or $files.ContainsKey($file)) { throw 'INVALID_ENTRY' }
        if ((Get-FileHash -LiteralPath "$Dir/$file").Hash -ne $hash) { throw "HASH_MISMATCH $file" }
        $files[$file]=$true
    }
    foreach($file in 'agent.exe','agentctl.exe','tray.exe','setup.ps1','install-device-agent.ps1','VERSION','platform-tools/adb.exe','platform-tools/AdbWinApi.dll','platform-tools/AdbWinUsbApi.dll','assets/scrcpy-server-v3.3.3'){
        if (!$files[$file]) { throw "MISSING $file" }
    }
    foreach($item in Get-ChildItem -LiteralPath $Dir -Recurse -Force) {
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'REPARSE_POINT' }
        $rel=[IO.Path]::GetRelativePath($Dir,$item.FullName).Replace('\','/')
        if (!$item.PSIsContainer -and !$files[$rel] -and $rel -notin 'SHA256SUMS','SHA256SUMS.p7s') { throw "UNLISTED_FILE $rel" }
    }
}
function Invoke-AgentSwitch([string]$Dir) {
    Confirm-AgentPackage $Dir
    $service=Get-Service -Name $name -ErrorAction SilentlyContinue
    if ($service -and $service.Status -ne 'Stopped') {
        Stop-Service -Name $name
        $service.WaitForStatus('Stopped',[TimeSpan]::FromSeconds(15))
    }
    & "$Dir/install-device-agent.ps1" -Mode Apply -AgentPath "$Dir/agent.exe"
    Start-Sleep -Seconds 2
    & "$Dir/agentctl.exe" status | Out-Null
    if ($LASTEXITCODE) { throw 'SERVICE_HEALTH_FAILED' }
}
Confirm-AgentPackage $PSScriptRoot
$version=(Get-Content -LiteralPath "$PSScriptRoot/VERSION" -Raw).Trim()
if ($version -notmatch '^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z]+)?$') { throw 'INVALID_VERSION' }
$webview=Get-ChildItem 'HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients','HKCU:\SOFTWARE\Microsoft\EdgeUpdate\Clients' -ErrorAction SilentlyContinue | Get-ItemProperty | Where-Object { $_.name -like '*WebView2*' -and $_.pv -and $_.pv -ne '0.0.0.0' }
$service=Get-CimInstance Win32_Service -Filter "Name='TtsDeviceAgent'"
$current=$null
if ($service) {
    $path=[IO.Path]::GetFullPath($service.PathName.Trim('"'))
    if (!$path.StartsWith("$versions\",[StringComparison]::OrdinalIgnoreCase) -or $service.StartName -ne "NT SERVICE\$name") { throw 'SERVICE_CONFLICT' }
    $current=Split-Path $path
}
if ($Mode -notin 'Uninstall','Rollback' -and !$webview) { throw 'WEBVIEW2_MISSING 请安装 Microsoft Edge WebView2 Evergreen 离线运行时后重试。' }
if ($Mode -eq 'DryRun') { Write-Output "VERIFIED $version -> $versions"; return }
if ($Mode -eq 'Check') {
    if (!$current) { throw 'NOT_INSTALLED' }
    Confirm-AgentPackage $current
    & "$current/install-device-agent.ps1" -Check -AgentPath "$current/agent.exe"
    exit $LASTEXITCODE
}
if ($Mode -eq 'Wizard') {
    Add-Type -AssemblyName System.Windows.Forms
    $reply=[Windows.Forms.MessageBox]::Show("版本 $version　安装到 $versions`n将启用开机服务和登录托盘，并保留原有身份。请先退出旧托盘。`n请阅读 PACKAGE.md 和 licenses 后确认安装。",'TTS 设备助手安装向导','OKCancel','Information')
    if ($reply -ne 'OK') { return }
}
$user=[Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
if (!$user.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'ELEVATION_REQUIRED' }
foreach($dir in $root,$versions) {
    if ((Test-Path -LiteralPath $dir) -and ((Get-Item -LiteralPath $dir).Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'UNTRUSTED_PATH' }
}
if ($Mode -eq 'Uninstall') {
    if ($service) {
        Stop-Service -Name $name
        & "$env:SystemRoot/System32/sc.exe" delete $name
        if ($LASTEXITCODE) { throw 'DELETE_SERVICE_FAILED' }
        Remove-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Run' -Name $name -ErrorAction SilentlyContinue
    }
    if (Test-Path -LiteralPath $versions) {
        $resolved=(Resolve-Path -LiteralPath $versions).Path
        if ($resolved -ne (Join-Path $env:ProgramFiles 'TtsDeviceAgent\versions')) { throw 'UNTRUSTED_PATH' }
        Remove-Item -LiteralPath $resolved -Recurse -Force
    }
    Remove-Item -LiteralPath $prior -ErrorAction SilentlyContinue
    return
}
if ($Mode -eq 'Rollback') {
    $next=[IO.Path]::GetFullPath((Get-Content -LiteralPath $prior -Raw).Trim())
    if ((Split-Path $next) -ne $versions) { throw 'INVALID_PREVIOUS' }
} else {
    [IO.Directory]::CreateDirectory($versions) | Out-Null
    $next=Join-Path $versions "$version-$([guid]::NewGuid().ToString('N'))"
    Copy-Item -LiteralPath $PSScriptRoot -Destination $next -Recurse
}
try {
    Invoke-AgentSwitch $next
    if ($current) { Set-Content -LiteralPath $prior -Value $current }
} catch {
    if ($current) { Invoke-AgentSwitch $current }
    throw
}
Write-Output "ACTIVE $next"
