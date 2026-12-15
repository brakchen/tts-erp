#Requires -Version 5.1
[CmdletBinding()]
param(
    [ValidateSet('Check','DryRun','Apply')][string]$Mode='Check',
    [string]$InstallDir=(Join-Path $env:ProgramFiles 'TtsDeviceAgent'),
    [string]$AgentPath=(Join-Path $InstallDir 'agent.exe'),
    [switch]$NoLoginTray,
    [switch]$Check,
    [switch]$DryRun
)
$ErrorActionPreference='Stop'
if ($DryRun) { $Mode='DryRun' } elseif ($Check) { $Mode='Check' }
$name='TtsDeviceAgent'
$account="NT SERVICE\$name"
$data=Join-Path $env:ProgramData $name
if ($InstallDir -notmatch '^[A-Za-z]:\\' -or [IO.Path]::GetFileName($InstallDir) -ne $name) { throw 'INVALID_INSTALL_DIR' }
$root=[IO.Path]::GetFullPath($InstallDir)+'\'
if ($AgentPath -notmatch '^[a-z]:\\' -or $AgentPath.Contains('"')) { throw 'INVALID_BINARY_PATH' }
$exe=[IO.Path]::GetFullPath($AgentPath)
if (!$exe.StartsWith($root,[StringComparison]::OrdinalIgnoreCase) -or [IO.Path]::GetFileName($exe) -ne 'agent.exe') { throw 'UNTRUSTED_BINARY_PATH' }
if ($root -ne (Join-Path $env:ProgramFiles $name)+'\') {
    $relative=$exe.Substring($root.Length)
    if ($relative -notmatch '^versions\\[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z]+)?-[0-9a-f]{32}\\agent\.exe$') { throw 'UNTRUSTED_BINARY_PATH' }
    if ($Mode -eq 'Apply') {
        # Custom installs must come through setup's verified package and protected root.
        Assert-AgentRoot $InstallDir
        Confirm-AgentPackage ([IO.Path]::GetDirectoryName($exe))
    }
}
$tray=Join-Path (Split-Path -Parent $exe) "tray.exe"
$startup="HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Run"
$trayCommand='"'+$tray+'" --background'
$binary='"'+$exe+'"'
$service=Get-CimInstance Win32_Service -Filter "Name='TtsDeviceAgent'"
$issues=[Collections.Generic.List[string]]::new()
if (!(Test-Path -LiteralPath $exe -PathType Leaf)) { $issues.Add('AGENT_NOT_INSTALLED') }
if (!(Test-Path -LiteralPath $tray -PathType Leaf)) { $issues.Add("TRAY_MISSING") }
$serviceKey="HKLM:\SYSTEM\CurrentControlSet\Services\$name"
$disabled=(Get-ItemProperty -LiteralPath $serviceKey -ErrorAction SilentlyContinue).TrayLoginDisabled -eq 1
$expected=if (!$disabled) { $trayCommand }
if ((Get-ItemProperty -LiteralPath $startup -ErrorAction SilentlyContinue).$name -ne $expected) { $issues.Add("TRAY_STARTUP_MISSING") }
if (!$service) { $issues.Add('SERVICE_MISSING') }
else {
    if ($service.StartName -ne $account) { $issues.Add('ACCOUNT_MISMATCH') }
    if ($service.PathName -ne $binary) { $issues.Add('BINARY_MISMATCH') }
    if ($service.StartMode -ne 'Auto') { $issues.Add('NOT_AUTOMATIC') }
    if ($service.State -ne 'Running') { $issues.Add('SERVICE_STOPPED') }
    $reg=Get-ItemProperty -LiteralPath "HKLM:\SYSTEM\CurrentControlSet\Services\$name"
    if (!$reg.FailureActions -or !$reg.FailureActionsOnNonCrashFailures) { $issues.Add('RECOVERY_MISSING') }
}
if (!(Test-Path -LiteralPath $data -PathType Container)) { $issues.Add('DATA_MISSING') }
else {
    if ((Get-Item -LiteralPath $data).Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'UNTRUSTED_DATA_PATH' }
    try { $acl=Get-Acl -LiteralPath $data }
    catch [UnauthorizedAccessException] { $acl=$null; $issues.Add('DATA_ACL_REQUIRES_ADMIN') }
    if ($acl -and (!$acl.AreAccessRulesProtected -or !($acl.Access.IdentityReference.Value -contains $account))) { $issues.Add('DATA_ACL') }
}
if ($Mode -ne 'Apply') {
    [pscustomobject]@{Mode=$Mode;Name=$name;Issues=$issues;AutoStart=$true;RecoverySeconds=@(10,30,60);Account=$account;StopTimeoutSeconds=15} | ConvertTo-Json -Compress
    if ($Mode -eq 'Check' -and $issues.Count) { exit 1 }
    exit 0
}
if ($issues.Contains('AGENT_NOT_INSTALLED')) { throw 'AGENT_NOT_INSTALLED' }
if ($issues.Contains('ACCOUNT_MISMATCH')) { throw 'ACCOUNT_MISMATCH' }
if ($service -and $issues.Contains('BINARY_MISMATCH') -and $service.State -ne 'Stopped') { throw 'STOP_BEFORE_UPGRADE' }
$principal=[Security.Principal.WindowsPrincipal]::new([Security.Principal.WindowsIdentity]::GetCurrent())
if (!$principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'ELEVATION_REQUIRED' }
function Invoke-AgentSc {
    & "$env:SystemRoot\System32\sc.exe" @args | Out-Null
    if ($LASTEXITCODE) { throw "SC_FAILED_$LASTEXITCODE" }
}
if (!(Get-LocalGroup -Name 'TtsDeviceAgentUsers' -ErrorAction SilentlyContinue)) {
    New-LocalGroup -Name 'TtsDeviceAgentUsers' -Description 'Local device agent operators' | Out-Null
}
$action=if ($service) { 'config' } else { 'create' }
# Preserve literal quotes in the SCM path under both native argument parsers.
$startInfo=[Diagnostics.ProcessStartInfo]::new("$env:SystemRoot\System32\sc.exe")
$startInfo.UseShellExecute=$false
$startInfo.CreateNoWindow=$true
$startInfo.Arguments=('{0} {1} binPath= "\"{2}\"" start= auto obj= "{3}"' -f $action,$name,$exe,$account)
$sc=[Diagnostics.Process]::Start($startInfo)
try {
    $sc.WaitForExit()
    if ($sc.ExitCode) { throw "SC_FAILED_$($sc.ExitCode)" }
} finally { $sc.Dispose() }
Invoke-AgentSc sidtype $name unrestricted
Invoke-AgentSc failure $name 'reset=' 86400 'actions=' 'restart/10000/restart/30000/restart/60000'
Invoke-AgentSc failureflag $name 1
[IO.Directory]::CreateDirectory($data) | Out-Null
$acl=Get-Acl -LiteralPath $data
$acl.SetAccessRuleProtection($true,$false)
foreach ($rule in $acl.Access) { $acl.RemoveAccessRuleSpecific($rule) }
foreach ($id in @('S-1-5-18','S-1-5-32-544',$account)) {
    $sid=if ($id -eq $account) { [Security.Principal.NTAccount]::new($id).Translate([Security.Principal.SecurityIdentifier]) } else { [Security.Principal.SecurityIdentifier]::new($id) }
    $rights=if ($id -eq $account) { 'Modify' } else { 'FullControl' }
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($sid,$rights,'ContainerInherit,ObjectInherit','None','Allow'))
}
Set-Acl -LiteralPath $data -AclObject $acl
New-ItemProperty -LiteralPath $serviceKey -Name TrayLoginDisabled -PropertyType DWord -Value ([int]$NoLoginTray.IsPresent) -Force | Out-Null
if ($NoLoginTray) {
    if ($null -ne (Get-ItemProperty -LiteralPath $startup).$name) {
        Remove-ItemProperty -LiteralPath $startup -Name $name
    }
} elseif (Test-Path -LiteralPath $tray -PathType Leaf) {
    New-ItemProperty -LiteralPath $startup -Name $name -PropertyType String -Value $trayCommand -Force | Out-Null
}
Start-Service -Name $name
(Get-Service -Name $name).WaitForStatus('Running',[TimeSpan]::FromSeconds(20))
