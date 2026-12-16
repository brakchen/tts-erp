#Requires -Version 5.1
[CmdletBinding()]
param(
    [ValidateSet('Wizard','Check','DryRun','Apply','Repair','Rollback','Uninstall')][string]$Mode='Wizard',
    [switch]$Relocate,
    [switch]$LaunchTray,
    [switch]$OpenWindow,
    [switch]$NoLoginTray,
    [switch]$AllowDevelopment,
    [string]$TrustedThumbprint,
    [string]$InstallDir
)
$ErrorActionPreference='Stop'
$name='TtsDeviceAgent'
$internal=$TrustedThumbprint -eq '82CB06564E9ED24193124DE9B2C890BEA83F3FB0'
$taskName='TtsDeviceAgentUpdate'
$taskRoot=Join-Path ([Environment]::GetFolderPath('ProgramFiles')) 'TtsDeviceUpdater'
function Install-UpdateTask {
    if (!(Test-Path -LiteralPath $taskRoot)) { New-AgentRoot $taskRoot }
    if ((Get-Item -LiteralPath $taskRoot -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'UNTRUSTED_PATH' }
    Assert-AgentRoot $taskRoot
    $path=Join-Path $taskRoot 'updater.exe'
    Copy-Item -LiteralPath "$PSScriptRoot/updater.exe" -Destination $path -Force
    & $path --bind
    if ($LASTEXITCODE -ne 0) { throw 'INSTALL_ROOT_CHANGED' }
    $action=New-ScheduledTaskAction -Execute $path -WorkingDirectory $taskRoot
    $timer=New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 1)
    $settings=New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 5)
    Register-ScheduledTask -TaskName $taskName -Action $action -User SYSTEM -RunLevel Highest -Settings $settings -Trigger @($timer,(New-ScheduledTaskTrigger -AtStartup)) -Force | Out-Null
}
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
        $cms.CheckSignature($internal)
        if ($cms.SignerInfos.Count -ne 1 -or $cms.SignerInfos[0].Certificate.Thumbprint -ne $TrustedThumbprint) { throw 'PUBLISHER_MISMATCH' }
        $signedFiles=@('setup.ps1','install-device-agent.ps1','agent.exe','agentctl.exe','tray.exe')
        if ($internal) { $signedFiles+='updater.exe' }
        foreach($file in $signedFiles){
            $signed=Get-AuthenticodeSignature -LiteralPath "$Dir/$file"
            if ((!$internal -and $signed.Status -ne 'Valid') -or $signed.SignerCertificate.Thumbprint -ne $TrustedThumbprint) { throw 'SIGNATURE_INVALID' }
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
    if ($internal -and !$AllowDevelopment -and !$files['updater.exe']) { throw 'MISSING_UPDATER' }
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
function Start-AgentDesktop([string]$Dir,[bool]$Register) {
    try {
        if (!(Start-AgentTray $Dir)) {return 'TRAY_FAILED'}
        if ($OpenWindow -or $Mode -eq 'Wizard') {
            $exe=Join-Path $Dir 'tray.exe'
            if ($Register -and (Get-DesktopOperator).Value -eq [Security.Principal.WindowsIdentity]::GetCurrent().User.Value) {
                # Use this already approved administrator token only for the registration window.
                $launch=[Diagnostics.ProcessStartInfo]::new($exe,'--manage')
                $launch.UseShellExecute=$true
                $launch.WorkingDirectory=$Dir
                $null=[Diagnostics.Process]::Start($launch)
            } else {
                $windows=(New-Object -ComObject Shell.Application).Windows()
                $desktop=$windows.FindWindowSW([ref]([object]0),[ref]([object]0),8,[ref]([int]0),1)
                $desktop.Document.Application.ShellExecute($exe,'--window',$Dir,'open',1)
            }
        }
        return 'TRAY_OK'
    } catch { return 'TRAY_FAILED' }
}

function Get-DesktopOperator {
    $session=[Diagnostics.Process]::GetCurrentProcess().SessionId
    if (!$session) { return }
    $owners=@(foreach ($process in Get-CimInstance Win32_Process -Filter "Name='explorer.exe' AND SessionId=$session") {
        if ($process.ExecutablePath -eq "$env:windir\explorer.exe") {
            $owner=Invoke-CimMethod -InputObject $process -MethodName GetOwnerSid
            if ($owner.ReturnValue -eq 0) { $owner.Sid }
        }
    })
    $ids=@($owners | Sort-Object -Unique)
    if ($ids.Count -eq 1) { return [Security.Principal.SecurityIdentifier]::new($ids[0]) }
}

function Get-PendingDesktopOperator {
    if (!$LaunchTray -and $Mode -ne 'Wizard') { return }
    # Resolve Explorer's account, including when UAC used a different administrator.
    $sid=Get-DesktopOperator
    if (!$sid) { throw 'DESKTOP_ACCOUNT_UNKNOWN' }
    $group=Get-LocalGroup -Name TtsDeviceAgentUsers -ErrorAction SilentlyContinue
    if ($group -and (Get-LocalGroupMember -Group $group | Where-Object { $_.SID.Value -eq $sid.Value })) { return }
    return $sid
}

# agentctl always writes UTF-8 JSON. Windows PowerShell otherwise uses the
# machine OEM code page when the installer has no console.
function Get-AgentStatus([string]$Dir) {
    $info=[Diagnostics.ProcessStartInfo]::new((Join-Path $Dir 'agentctl.exe'),'status')
    $info.UseShellExecute=$false
    $info.CreateNoWindow=$true
    $info.RedirectStandardOutput=$true
    $info.StandardOutputEncoding=[Text.UTF8Encoding]::new($false,$true)
    $proc=[Diagnostics.Process]::Start($info)
    try {
        $reply=$proc.StandardOutput.ReadToEndAsync()
        if (!$proc.WaitForExit(6500)) { $proc.Kill(); throw 'STATUS_TIMEOUT' }
        if ($proc.ExitCode -ne 0) { throw "STATUS_EXIT_$($proc.ExitCode)" }
        $data=($reply.Result | ConvertFrom-Json -ErrorAction Stop).data
        if (!$data.state) { throw 'SERVICE_STATUS_INVALID' }
        return $data
    } finally { $proc.Dispose() }
}

function Stop-InstalledTray([string]$Dir) {
    if (!$Dir) { return }
    $target=Join-Path $Dir 'tray.exe'
    $session=[Diagnostics.Process]::GetCurrentProcess().SessionId
    $running=@(Get-Process -Name tray -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $target })
    if (($running.Count -and !$LaunchTray -and $Mode -ne 'Wizard') -or ($running | Where-Object {$_.SessionId -ne $session})) { throw 'TRAY_IN_USE' }
    if ($LaunchTray -or $Mode -eq 'Wizard') {
        $active=$false
        if ((Get-Service -Name $name -ErrorAction SilentlyContinue).Status -eq 'Running') {
            try {
                $info=Get-AgentStatus $PSScriptRoot
                $active= $info.activeSession -or $info.sessions.Count
            } catch { $active=$true }
        }
        $oldUI=($running | Where-Object {$_.MainWindowHandle -ne 0})
        if ($active -or $oldUI) {
            Add-Type -AssemblyName System.Windows.Forms
            $reason=if ($active) {'远控进行中或服务状态无法确认，继续会中断连接。'} else {'设备助手窗口已打开，未保存的设置可能丢失。'}
            if ([Windows.Forms.MessageBox]::Show("$reason 确定关闭并继续吗？",'设备助手','YesNo','Question','Button2') -ne 'Yes') { throw 'USER_CANCELLED' }
        }
    }
    if (!$running.Count) {return}
    foreach ($proc in $running) {
        if (!$proc.HasExited -and $proc.Path -eq $target) {
            $proc.Kill()
            if (!$proc.WaitForExit(5000)) {throw 'TRAY_IN_USE'}
        }
    }
    $script:restoreTray=$true
}

function Get-VerifiedVersions([string]$Dir) {
    if (!(Test-Path -LiteralPath $Dir)) {return}
    if ((Get-Item -LiteralPath $Dir -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'UNTRUSTED_PATH' }
    foreach ($item in Get-ChildItem -LiteralPath $Dir -Force) {
        if (!$item.PSIsContainer -or $item.Name -notmatch '^[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z]+)?-[0-9a-f]{32}$' -or
            ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'UNTRUSTED_PATH' }
        # Legacy files may be inventoried for removal, never used as an automatic rollback target.
        if ($internal -and (Test-Path -LiteralPath "$($item.FullName)/DEVELOPMENT")) {
            & { $AllowDevelopment=$true; Confirm-AgentPackage $item.FullName }
        } else { Confirm-AgentPackage $item.FullName }
        $item.FullName
    }
}

function Test-RemovalReady([string]$Dir) {
    if (!(Test-Path -LiteralPath $Dir)) {return}
    foreach ($file in Get-ChildItem -LiteralPath $Dir -File -Recurse -Force) {
        try { [IO.File]::Open($file.FullName,'Open','ReadWrite','None').Dispose() }
        catch { throw 'INSTALL_FILES_BUSY' }
    }
}

function Undo-FirstInstall([string]$Dir) {
    # Only undo registration if it points to the unique version from this attempt.
    $created=Get-CimInstance Win32_Service -Filter "Name='TtsDeviceAgent'"
    if ($created -and $created.PathName.Trim('"') -eq (Join-Path $Dir agent.exe) -and $created.StartName -eq "NT SERVICE\$name") {
        if ($created.State -ne 'Stopped') { Stop-Service -Name $name }
        & "$env:SystemRoot/System32/sc.exe" delete $name | Out-Null
        if ($LASTEXITCODE) { throw 'DELETE_SERVICE_FAILED' }
    }
    $key='HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Run'
    $run=(Get-ItemProperty -LiteralPath $key -ErrorAction SilentlyContinue).$name
    if ($run -eq ('"'+(Join-Path $Dir tray.exe)+'" --background')) {
        Remove-ItemProperty -LiteralPath $key -Name $name
    }
}

function Copy-VerifiedVersion([string]$Source,[string]$Target) {
    $stage=Join-Path $root ('.staging-'+[guid]::NewGuid().ToString('N'))
    if (Test-Path -LiteralPath $stage) {throw 'INSTALL_DIR_OCCUPIED'}
    try {
        Copy-Item -LiteralPath $Source -Destination $stage -Recurse -Force
        Confirm-AgentPackage $stage
        [IO.Directory]::Move($stage,$Target)
    } finally {
        if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage -Force -Recurse }
    }
}
function Invoke-AgentSwitch([string]$Dir,[bool]$SkipLogin) {
    Confirm-AgentPackage $Dir
    $service=Get-Service -Name $name -ErrorAction SilentlyContinue
    if ($service -and $service.Status -ne 'Stopped') {
        Stop-Service -Name $name
        $service.WaitForStatus('Stopped',[TimeSpan]::FromSeconds(15))
    }
    & "$PSScriptRoot/install-device-agent.ps1" -Mode Apply -NoLoginTray:$SkipLogin -InstallDir ([IO.Directory]::GetParent($Dir).Parent.FullName) -AgentPath "$Dir/agent.exe"
    # SCM Running precedes the first IPC accept on cold ADB startup.
    $timer=[Diagnostics.Stopwatch]::StartNew()
    $reason='SERVICE_STARTING'
    do {
        Start-Sleep -Milliseconds 500
        try {
            $status=Get-AgentStatus $Dir
            if ($status.state -ne 'starting') { break }
        } catch {
            $status=$null
            $reason=$_.Exception.GetType().Name
            if ($_.Exception.Message -match '^STATUS_(TIMEOUT|EXIT_[0-9]+)$') { $reason=$_.Exception.Message }
        }
    } while ($timer.Elapsed.TotalSeconds -lt 25)
    if (!$status -or $status.state -eq 'starting') { throw "SERVICE_HEALTH_FAILED $reason" }
    $script:needsPairing=$status.register
    if ($script:needsPairing -isnot [bool]) { throw 'SERVICE_STATUS_INVALID' }
}
Confirm-AgentPackage $PSScriptRoot
$version=(Get-Content -LiteralPath "$PSScriptRoot/VERSION" -Raw).Trim()
if ($version -notmatch '^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z]+)?$') { throw 'INVALID_VERSION' }
$service=Get-CimInstance Win32_Service -Filter "Name='TtsDeviceAgent'"
$previouslyDisabled=(Get-ItemProperty -LiteralPath "HKLM:\SYSTEM\CurrentControlSet\Services\$name" -ErrorAction SilentlyContinue).TrayLoginDisabled -eq 1
if (!$PSBoundParameters.ContainsKey('NoLoginTray') -and !$LaunchTray) { $NoLoginTray=$previouslyDisabled }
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
    if ($moving -or !$current) {
        # A prior failed registration may have left complete, verified versions.
        foreach ($entry in Get-ChildItem -LiteralPath $root -Force) {
            if ($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'UNTRUSTED_PATH' }
            # Never execute, enumerate or delete abandoned transactions on retry.
            if ($entry.PSIsContainer -and $entry.Name -match '^\.(staging|uninstall)-[0-9a-f]{32}$') { continue }
            if ($entry.Name -in 'previous.txt','update.lock' -and !$entry.PSIsContainer) { continue }
            if ($entry.Name -ne 'versions' -or !$entry.PSIsContainer) { throw 'INSTALL_DIR_OCCUPIED' }
            $null=Get-VerifiedVersions $versions
        }
    }
}
foreach ($entry in $versions,$prior,$current) {
    if ($entry -and (Test-Path -LiteralPath $entry) -and ((Get-Item -Force -LiteralPath $entry).Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'UNTRUSTED_PATH' }
}
if ($Mode -in 'Uninstall','Rollback' -and !$current) { throw 'NOT_INSTALLED' }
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
if (!(Test-Path -LiteralPath $root)) { New-AgentRoot $root }
Assert-AgentRoot $root
$guard=[IO.File]::Open((Join-Path $root 'update.lock'),'OpenOrCreate','ReadWrite','None')
try {
if ($Mode -eq 'Uninstall') {
    $owned=@(Get-VerifiedVersions $versions)
    $detached=Join-Path $root ('.uninstall-'+[guid]::NewGuid().ToString('N'))
    $wasRunning=$service.State -eq 'Running'
    Stop-InstalledTray $current
    $staged=$false
    try {
        if ($wasRunning) { Stop-Service -Name $name }
        Test-RemovalReady $versions
        if (Test-Path -LiteralPath $versions) {
            [IO.Directory]::Move($versions,$detached)
            $staged=$true
        }
        & "$env:SystemRoot/System32/sc.exe" delete $name | Out-Null
        if ($LASTEXITCODE) { throw 'DELETE_SERVICE_FAILED' }
    } catch {
        if ($staged) { [IO.Directory]::Move($detached,$versions) }
        if ($wasRunning -and (Get-Service -Name $name).Status -eq 'Stopped') { Start-Service -Name $name }
        if ($restoreTray) { $null=Start-AgentTray $current }
        throw
    }
    Remove-ItemProperty -LiteralPath 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Run' -Name $name -ErrorAction SilentlyContinue
    if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
        Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
    }
    if (Test-Path -LiteralPath $taskRoot) {
        Assert-AgentRoot $taskRoot
        foreach ($extra in 'updater.exe','installation.id') {
            Remove-Item -LiteralPath (Join-Path $taskRoot $extra) -ErrorAction SilentlyContinue
        }
    }
    foreach ($extra in 'update.json','update.json.tmp') {
        Remove-Item -LiteralPath (Join-Path $root $extra) -ErrorAction SilentlyContinue
    }
    Remove-Item -LiteralPath $prior -ErrorAction SilentlyContinue
    if ($staged) {
        try {
            foreach ($folder in $owned) {
                $path=Join-Path $detached ([IO.Path]::GetFileName($folder))
                Remove-Item -LiteralPath $path -Recurse -Force
            }
            [IO.Directory]::Delete($detached)
        } catch {throw "UNINSTALL_CLEANUP_PENDING $detached"}
    }
    return
}
$operatorSid=$null
if ($Mode -in 'Apply','Wizard') { $operatorSid=Get-PendingDesktopOperator }
$added=$false
$attempted=$false
$wasRunning=$service -and $service.State -eq 'Running'
try {
    Stop-InstalledTray $current
if ($Mode -eq 'Rollback') {
    $next=[IO.Path]::GetFullPath((Get-Content -LiteralPath $prior -Raw -Encoding UTF8).Trim())
    if ([IO.Path]::GetDirectoryName($next) -ne $versions -or
        ((Get-Item -LiteralPath $next -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'INVALID_PREVIOUS' }
} else {
    if (!(Test-Path -LiteralPath $root)) { New-AgentRoot $root }
    Assert-AgentRoot $root
    [IO.Directory]::CreateDirectory($versions) | Out-Null
    $next=Join-Path $versions "$version-$([guid]::NewGuid().ToString('N'))"
    Copy-VerifiedVersion $PSScriptRoot $next
}
$previous=$current
if ($moving) {
    # Keep rollback local to the destination even if the old disk goes offline.
    $leaf=[IO.Path]::GetFileName($current) -replace '-[0-9a-f]{32}$',''
    $previous=Join-Path $versions "$leaf-$([guid]::NewGuid().ToString('N'))"
    Copy-VerifiedVersion $current $previous
}
Confirm-AgentPackage $next
    if ($operatorSid) {
        if (!(Get-LocalGroup -Name TtsDeviceAgentUsers -ErrorAction SilentlyContinue)) {
            New-LocalGroup -Name TtsDeviceAgentUsers -Description 'Local device agent operators' | Out-Null
        }
        Add-LocalGroupMember -Group TtsDeviceAgentUsers -Member $operatorSid.Value
        $added=$true
    }
    $attempted=$true
    Invoke-AgentSwitch $next $NoLoginTray
    if ($internal) { Install-UpdateTask }
    if ($current -and !($internal -and (Test-Path -LiteralPath "$current/DEVELOPMENT"))) { Set-Content -LiteralPath $prior -Value $previous -Encoding UTF8 }
} catch {
    $failure=$_
    try {
        if ($added) { Remove-LocalGroupMember -Group TtsDeviceAgentUsers -Member $operatorSid.Value }
        if ($attempted -and $current -and $internal -and (Test-Path -LiteralPath "$current/DEVELOPMENT")) {
            # The previous development build cannot be a signed rollback target.
            # Keep the registered service available instead of stopping it before verification.
            $registered=(Get-CimInstance Win32_Service -Filter "Name='TtsDeviceAgent'").PathName.Trim('"')
            if ($registered -eq (Join-Path $next 'agent.exe')) {
                if ((Get-Service $name).Status -eq 'Stopped') { Start-Service $name }
                elseif ($added) {
                    # The pipe snapshots direct operator SIDs at service startup.
                    # Refresh it after undoing this install's new membership.
                    Restart-Service -Name $name
                }
                if ($LaunchTray) { $null=Start-AgentTray $next }
            } elseif ($registered -eq (Join-Path $current 'agent.exe')) {
                # A failure before the SCM change needs no reconfiguration.
                if ($wasRunning -and (Get-Service $name).Status -eq 'Stopped') { Start-Service $name }
                if ($restoreTray) { $null=Start-AgentTray $current }
            } else { throw 'SERVICE_PATH_CHANGED' }
        } else {
            if ($attempted) {
                if ($current) { Invoke-AgentSwitch $current $previouslyDisabled }
                else { Undo-FirstInstall $next }
            }
            if ($restoreTray -and $current) { $null=Start-AgentTray $current }
        }
    } catch { throw "INSTALL_FAILED $($failure.Exception.Message) / RECOVERY_FAILED $($_.Exception.Message)" }
    throw $failure
}
Write-Output "ACTIVE $next"
# Desktop failures must never roll back a healthy service.
if ($Mode -eq 'Wizard' -or ($Mode -eq 'Apply' -and $LaunchTray)) {
    $desktopResult=Start-AgentDesktop $next $script:needsPairing
    Write-Output $desktopResult
}

} finally { $guard.Dispose() }
