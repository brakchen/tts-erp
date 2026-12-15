#Requires -Version 7.2
param([Parameter(Mandatory)][string]$PackageDir)
$ErrorActionPreference='Stop'
$setup=Join-Path $PackageDir setup.ps1
$mockAgentRecord=$null
function Get-CimInstance {
    param($ClassName,$Filter)
    if ($ClassName -ne 'Win32_Service' -or $Filter -ne "Name='TtsDeviceAgent'") { throw 'UNEXPECTED_QUERY' }
    return $mockAgentRecord
}
function Test-LocationPlan([string]$Target,[string]$Expected,[string]$Failure) {
    try { $result=& $setup -Mode DryRun -AllowDevelopment -InstallDir $Target -WarningAction SilentlyContinue }
    catch { if ($Failure -and $_.Exception.Message -eq $Failure) { return }; throw }
    if ($Failure -or !([string]$result).EndsWith(" -> $Expected\versions")) { throw "Unexpected plan $result for $Target" }
}
$id=[guid]::NewGuid().ToString('N')
$drive=[IO.DriveInfo]::GetDrives() | Where-Object {
    $_.DriveType -eq 'Fixed' -and $_.IsReady -and $_.DriveFormat -eq 'NTFS' -and $_.Name -ne "$env:SystemDrive\"
} | Select-Object -First 1
$base=if ($drive) { $drive.Name } else { "$env:SystemDrive\" }
$custom=Join-Path $base "应用 测试-$id\TtsDeviceAgent"
$atRoot=Join-Path $base TtsDeviceAgent
Test-LocationPlan $custom $custom
if (!(Test-Path -LiteralPath $atRoot)) { Test-LocationPlan $atRoot $atRoot }
foreach ($invalid in "\\server\share\TtsDeviceAgent","$env:windir\TtsDeviceAgent","$env:ProgramData\TtsDeviceAgent","$base..\TtsDeviceAgent","${base}其他目录","$base\other\TtsDeviceAgent") {
    Test-LocationPlan $invalid '' INVALID_INSTALL_DIR
}
$mockAgentRecord=[pscustomobject]@{PathName='"'+$custom+"\versions\2.0.1-$id\agent.exe"+'"'; StartName='NT SERVICE\TtsDeviceAgent'}
Test-LocationPlan '' $custom
Test-LocationPlan $custom $custom
Test-LocationPlan $atRoot '' INSTALL_LOCATION_CONFLICT
$mockAgentRecord.StartName='LocalSystem'
Test-LocationPlan '' '' SERVICE_CONFLICT
if (Test-Path -LiteralPath $custom) { throw 'DRY_RUN_CREATED_DIRECTORY' }
'OK install location'
