#Requires -Version 5.1
[CmdletBinding()]
param(
    [ValidateSet('Wizard','Check','DryRun','Apply','Repair','Rollback','Uninstall')][string]$Mode='Wizard',
    [switch]$Relocate,
    [switch]$LaunchTray,
    [switch]$AllowDevelopment,
    [string]$TrustedThumbprint,
    [string]$InstallDir
)
$ErrorActionPreference='Stop'
$name='TtsDeviceAgent'
function Resolve-AgentRoot([string]$Path) {
    $Path=$Path.TrimEnd('\')
    if ($Path -notmatch '^[a-z]:\\' -or $Path.Substring(2) -match '[:*?"<>|\x00-\x1F]' -or
        $Path -match '([. ]|\\)\\' -or $Path -match '\\(CON|PRN|AUX|NUL|LPT[0-9]|COM[0-9])(\.|\\|$)' -or
        [IO.Path]::GetFileName($Path) -ne $name -or $Path.Length -gt 135) { throw 'INVALID_INSTALL_DIR' }
    $path=[IO.Path]::GetFullPath($Path)
    $drive=[IO.DriveInfo]::new([IO.Path]::GetPathRoot($path))
    if (!$drive.IsReady -or $drive.DriveType -ne 'Fixed' -or $drive.DriveFormat -ne 'NTFS') { throw 'LOCAL_NTFS_REQUIRED' }
    for ($part=[IO.DirectoryInfo]::new($path); $part; $part=$part.Parent) {
        if (Test-Path -LiteralPath $part.FullName) {
            $item=Get-Item -Force -LiteralPath $part.FullName
            if (!$item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'UNTRUSTED_PATH' }
        }
    }
    if ($path -eq (Join-Path $env:ProgramData $name) -or $path.StartsWith("$env:windir\",[StringComparison]::OrdinalIgnoreCase)) { throw 'INVALID_INSTALL_DIR' }
    return $path
}
function New-AgentRoot([string]$Path) {
    $acl=[Security.AccessControl.DirectorySecurity]::new()
    $acl.SetSecurityDescriptorSddlForm('O:BAD:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;BU)(A;OICI;0x1200a9;;;SU)')
    if ($PSVersionTable.PSEdition -eq 'Desktop') {
        [IO.Directory]::CreateDirectory($Path,$acl) | Out-Null
        return
    }
    [IO.FileSystemAclExtensions]::Create([IO.DirectoryInfo]::new($Path),$acl)
}
function Assert-AgentRoot([string]$Path) {
    $acl=Get-Acl -LiteralPath $Path
    $trusted='S-1-5-18','S-1-5-32-544','S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464'
    if ($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -notin $trusted) { throw 'UNTRUSTED_OWNER' }
    foreach ($ace in $acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])) {
        if ($ace.IdentityReference.Value -eq 'S-1-3-0' -and ($ace.PropagationFlags -band [Security.AccessControl.PropagationFlags]::InheritOnly)) { continue }
        if ($ace.AccessControlType -eq 'Allow' -and $ace.IdentityReference.Value -notin $trusted -and
            ($ace.FileSystemRights -band 0x500D0156)) { throw 'UNTRUSTED_WRITE_ACCESS' }
    }
}
function Confirm-AgentPackage([string]$Dir) {
    $manifest=Join-Path $Dir SHA256SUMS
    if (Test-Path -LiteralPath "$Dir/DEVELOPMENT") {
        if (!$AllowDevelopment) { throw 'UNSIGNED_DEVELOPMENT_PACKAGE' }
        Write-Warning '未签名开发包，仅限隔离测试。'
    } else {
        if (!$TrustedThumbprint) { throw 'TRUSTED_PUBLISHER_REQUIRED' }
        if ($PSVersionTable.PSEdition -eq 'Desktop') { Add-Type -AssemblyName System.Security }
        else { Add-Type -AssemblyName System.Security.Cryptography.Pkcs }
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
        $rel=$item.FullName.Substring($Dir.TrimEnd('\').Length+1).Replace('\','/')
        if (!$item.PSIsContainer -and !$files[$rel] -and $rel -notin 'SHA256SUMS','SHA256SUMS.p7s') { throw "UNLISTED_FILE $rel" }
    }
}
function Start-AgentTray([string]$Dir) {
    $target=Join-Path $Dir 'tray.exe'
    # Use the interactive desktop token, never the installer or service token.
    $windows=(New-Object -ComObject Shell.Application).Windows()
    $desktop=$windows.FindWindowSW([ref]([object]0),[ref]([object]0),8,[ref]([int]0),1)
    $desktop.Document.Application.ShellExecute($target,'--background',$Dir,'open',1)
    $session=[Diagnostics.Process]::GetCurrentProcess().SessionId
    $seen=$false
    for ($i=0; $i -lt 24; $i++) {
        Start-Sleep -Milliseconds 250
        $running=Get-Process -Name tray -ErrorAction SilentlyContinue | Where-Object { $_.SessionId -eq $session -and $_.Path -eq $target }
        if ($running -and $seen) { return $true }
        $seen=[bool]$running
    }
    return $false
}
function Send-AgentPairing([string]$Dir,[string]$Address,[string]$Code) {
    $info=[Diagnostics.ProcessStartInfo]::new((Join-Path $Dir 'agentctl.exe'),'enroll')
    $info.UseShellExecute=$false
    $info.CreateNoWindow=$true
    $info.RedirectStandardInput=$true
    $info.RedirectStandardOutput=$true
    $info.RedirectStandardError=$true
    $p=[Diagnostics.Process]::Start($info)
    try {
        $json=@{base=$Address.Trim();code=$Code.Trim();confirm=$true} | ConvertTo-Json -Compress
        $bytes=[Text.Encoding]::UTF8.GetBytes($json+"`n")
        $p.StandardInput.BaseStream.Write($bytes,0,$bytes.Length)
        $p.StandardInput.Close()
        if (!$p.WaitForExit(8000)) { $p.Kill(); return $false }
        return $p.ExitCode -eq 0
    } finally { $p.Dispose() }
}
function Show-AgentPairing([string]$Dir) {
    Add-Type -AssemblyName System.Windows.Forms
    $form=[Windows.Forms.Form]::new()
    try {
        $form.Text='TTS ERP · 注册本机'
        $form.Font=[Drawing.Font]::new('Microsoft YaHei UI',10)
        $form.AutoScaleMode='Dpi'
        $form.ClientSize=[Drawing.Size]::new(500,345)
        $form.StartPosition='CenterScreen'
        $form.FormBorderStyle='FixedDialog'
        $form.MaximizeBox=$false
        function Add-PairControl($Control,$Text,$X,$Y,$W,$H) {
            $Control.Text=$Text
            $Control.SetBounds($X,$Y,$W,$H)
            $form.Controls.Add($Control)
            return $Control
        }
        $null=Add-PairControl ([Windows.Forms.Label]::new()) '设备助手已安装。请输入 ERP 地址和一次性注册码。' 22 18 460 32
        $null=Add-PairControl ([Windows.Forms.Label]::new()) 'ERP 地址' 22 60 450 24
        $address=Add-PairControl ([Windows.Forms.TextBox]::new()) 'https://chen.daqiangplatform.com/tts' 22 86 456 30
        $address.MaxLength=1024
        $null=Add-PairControl ([Windows.Forms.Label]::new()) '一次性注册码' 22 126 450 24
        $secret=Add-PairControl ([Windows.Forms.TextBox]::new()) '' 22 152 456 30
        $secret.UseSystemPasswordChar=$true
        $secret.MaxLength=256
        $confirm=Add-PairControl ([Windows.Forms.CheckBox]::new()) '已核对服务器地址，确认注册这台电脑' 22 192 456 30
        $feedback=Add-PairControl ([Windows.Forms.Label]::new()) '' 22 231 456 50
        $later=Add-PairControl ([Windows.Forms.Button]::new()) '稍后配对' 228 289 118 36
        $later.DialogResult='Cancel'
        $form.CancelButton=$later
        $submit=Add-PairControl ([Windows.Forms.Button]::new()) '注册本机' 358 289 120 36
        $form.AcceptButton=$submit
        $submit.Add_Click({
            if (!$confirm.Checked -or !$address.Text.Trim() -or !$secret.Text.Trim()) {
                $feedback.Text='请填写地址、注册码并勾选确认。'
                return
            }
            try {
                $submit.Enabled=$false
                if (Send-AgentPairing $Dir $address.Text $secret.Text) { $form.DialogResult='OK' }
                else { $feedback.Text='未能提交，请核对地址、注册码及服务状态。' }
            } catch { $feedback.Text='提交失败，请检查本机服务。' }
            finally { $secret.Clear(); $submit.Enabled=$true }
        })
        $form.Add_Shown({$form.Activate(); $secret.Select()})
        if ($form.ShowDialog() -eq 'OK') { return 'SUBMITTED' }
        return 'SKIPPED'
    } finally { $form.Dispose() }
}
function Start-AgentDesktop([string]$Dir,[bool]$Register) {
    $tray='TRAY_FAILED'
    try { if (Start-AgentTray $Dir) { $tray='TRAY_OK' } } catch {}
    $pair='PAIRED'
    if ($Register) {
        try { $pair=Show-AgentPairing $Dir } catch { $pair='PAIR_FAILED' }
    }
    return "$tray $pair"
}

function Invoke-AgentSwitch([string]$Dir) {
    Confirm-AgentPackage $Dir
    $service=Get-Service -Name $name -ErrorAction SilentlyContinue
    if ($service -and $service.Status -ne 'Stopped') {
        Stop-Service -Name $name
        $service.WaitForStatus('Stopped',[TimeSpan]::FromSeconds(15))
    }
    & "$PSScriptRoot/install-device-agent.ps1" -Mode Apply -InstallDir ([IO.Directory]::GetParent($Dir).Parent.FullName) -AgentPath "$Dir/agent.exe"
    Start-Sleep -Seconds 2
    $health=& "$Dir/agentctl.exe" status
    if ($LASTEXITCODE) { throw 'SERVICE_HEALTH_FAILED' }
    $script:needsPairing=($health | ConvertFrom-Json).data.register
    if ($script:needsPairing -isnot [bool]) { throw 'SERVICE_STATUS_INVALID' }
}
Confirm-AgentPackage $PSScriptRoot
$version=(Get-Content -LiteralPath "$PSScriptRoot/VERSION" -Raw).Trim()
if ($version -notmatch '^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z]+)?$') { throw 'INVALID_VERSION' }
$webview=Get-ChildItem 'HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients','HKCU:\SOFTWARE\Microsoft\EdgeUpdate\Clients' -ErrorAction SilentlyContinue | Get-ItemProperty | Where-Object { $_.name -like '*WebView2*' -and $_.pv -and $_.pv -ne '0.0.0.0' }
$service=Get-CimInstance Win32_Service -Filter "Name='TtsDeviceAgent'"
$current=$null
$moving=$false
if ($service) {
    $path=[IO.Path]::GetFullPath($service.PathName.Trim('"'))
    if ($path -notmatch '^(.+\\TtsDeviceAgent)\\versions\\[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z]+)?-[0-9a-f]{32}\\agent\.exe$' -or
        $service.StartName -ne "NT SERVICE\$name") { throw 'SERVICE_CONFLICT' }
    $installed=$Matches[1]
    $current=[IO.Path]::GetDirectoryName($path)
    if (!$InstallDir) { $InstallDir=$installed }
    $target=Resolve-AgentRoot $InstallDir
    $moving=$target -ne $installed
    if ($moving) {
        if (!$Relocate -or $Mode -notin 'DryRun','Apply','Wizard') { throw 'INSTALL_LOCATION_CONFLICT' }
        if ($target.StartsWith("$installed\",[StringComparison]::OrdinalIgnoreCase) -or
            $installed.StartsWith("$target\",[StringComparison]::OrdinalIgnoreCase)) { throw 'INVALID_INSTALL_DIR' }
        if (!(Test-Path -LiteralPath $path -PathType Leaf)) { throw 'SOURCE_MISSING' }
        $null=Resolve-AgentRoot $installed
        Assert-AgentRoot $installed
        foreach ($folder in (Join-Path $installed versions),$current) {
            if ((Get-Item -LiteralPath $folder -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'UNTRUSTED_PATH' }
        }
        Confirm-AgentPackage $current
    }
}
if (!$InstallDir) { $InstallDir=Join-Path $env:ProgramFiles $name }
$root=Resolve-AgentRoot $InstallDir
# Use this verified installer for rollback too. Older helpers require PowerShell 7.
$versions=Join-Path $root versions
$prior=Join-Path $root previous.txt
if (Test-Path -LiteralPath $root) {
    Assert-AgentRoot $root
    if ($moving) {
        # Permit a return to an earlier location only if it contains verified agent versions.
        foreach ($entry in Get-ChildItem -LiteralPath $root -Force) {
            if ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'UNTRUSTED_PATH' }
            if ($entry.Name -eq 'previous.txt' -and !$entry.PSIsContainer) { continue }
            if ($entry.Name -ne 'versions' -or !$entry.PSIsContainer) { throw 'INSTALL_DIR_OCCUPIED' }
            foreach ($old in Get-ChildItem -LiteralPath $entry.FullName -Force) {
                if (!$old.PSIsContainer -or ($old.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
                    $old.Name -notmatch '^[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z]+)?-[0-9a-f]{32}$') { throw 'INSTALL_DIR_OCCUPIED' }
                Confirm-AgentPackage $old.FullName
            }
        }
    }
    if (!$current -and (Get-ChildItem -Force -LiteralPath $root | Select-Object -First 1)) { throw 'INSTALL_DIR_OCCUPIED' }
}
foreach ($entry in $versions,$prior,$current) {
    if ($entry -and (Test-Path -LiteralPath $entry) -and ((Get-Item -Force -LiteralPath $entry).Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'UNTRUSTED_PATH' }
}
if ($Mode -in 'Uninstall','Rollback' -and !$current) { throw 'NOT_INSTALLED' }
if ($Mode -notin 'Uninstall','Rollback' -and !$webview) { throw 'WEBVIEW2_MISSING 请安装 Microsoft Edge WebView2 Evergreen 离线运行时后重试。' }
if ($Mode -eq 'DryRun') { Write-Output "VERIFIED $version -> $versions"; return }
if ($Mode -eq 'Check') {
    if (!$current) { throw 'NOT_INSTALLED' }
    Confirm-AgentPackage $current
    & "$PSScriptRoot/install-device-agent.ps1" -Check -InstallDir $root -AgentPath "$current/agent.exe"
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
    $owned=@()
    if (Test-Path -LiteralPath $versions) {
        foreach ($item in Get-ChildItem -LiteralPath $versions -Force) {
            if (!$item.PSIsContainer -or $item.Name -notmatch '^[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z]+)?-[0-9a-f]{32}$' -or
                ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'UNTRUSTED_PATH' }
            Confirm-AgentPackage $item.FullName
            $owned+=$item.FullName
        }
    }
    if ($service) {
        Stop-Service -Name $name
        & "$env:SystemRoot/System32/sc.exe" delete $name
        if ($LASTEXITCODE) { throw 'DELETE_SERVICE_FAILED' }
        Remove-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Run' -Name $name -ErrorAction SilentlyContinue
    }
    if (Test-Path -LiteralPath $versions) {
        foreach ($folder in $owned) { Remove-Item -LiteralPath $folder -Recurse -Force }
        [IO.Directory]::Delete($versions)
    }
    Remove-Item -LiteralPath $prior -ErrorAction SilentlyContinue
    return
}
if ($Mode -eq 'Rollback') {
    $next=[IO.Path]::GetFullPath((Get-Content -LiteralPath $prior -Raw -Encoding UTF8).Trim())
    if ([IO.Path]::GetDirectoryName($next) -ne $versions -or
        ((Get-Item -LiteralPath $next -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'INVALID_PREVIOUS' }
} else {
    if (!(Test-Path -LiteralPath $root)) { New-AgentRoot $root }
    Assert-AgentRoot $root
    [IO.Directory]::CreateDirectory($versions) | Out-Null
    $next=Join-Path $versions "$version-$([guid]::NewGuid().ToString('N'))"
    Copy-Item -LiteralPath $PSScriptRoot -Destination $next -Recurse
}
$previous=$current
if ($moving) {
    # Keep rollback local to the destination even if the old disk goes offline.
    $leaf=[IO.Path]::GetFileName($current) -replace '-[0-9a-f]{32}$',''
    $previous=Join-Path $versions "$leaf-$([guid]::NewGuid().ToString('N'))"
    Copy-Item -LiteralPath $current -Destination $previous -Recurse -Force
    Confirm-AgentPackage $previous
}
try {
    Invoke-AgentSwitch $next
    if ($current) { Set-Content -LiteralPath $prior -Value $previous -Encoding UTF8 }
} catch {
    if ($current) { Invoke-AgentSwitch $current }
    throw
}
Write-Output "ACTIVE $next"
# Desktop failures must never roll back a healthy service.
if ($Mode -eq 'Wizard' -or ($Mode -eq 'Apply' -and $LaunchTray)) {
    Write-Output (Start-AgentDesktop $next $script:needsPairing)
}
