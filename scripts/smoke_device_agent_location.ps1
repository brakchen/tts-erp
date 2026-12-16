#Requires -Version 5.1
param([Parameter(Mandatory)][string]$PackageDir)
$ErrorActionPreference='Stop'
$setup=Join-Path $PackageDir setup.ps1
$mockAgentRecord=$null
function Get-CimInstance {
    param($ClassName,$Filter)
    if ($ClassName -ne 'Win32_Service' -or $Filter -ne "Name='TtsDeviceAgent'") { throw 'UNEXPECTED_QUERY' }
    return $mockAgentRecord
}
function Test-LocationPlan([string]$Target,[string]$Expected,[string]$Failure,[switch]$Move) {
    try { $result=& $setup -Mode DryRun -Relocate:$Move -AllowDevelopment -InstallDir $Target -WarningAction SilentlyContinue }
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
Test-LocationPlan "$custom\sub\TtsDeviceAgent" '' INVALID_INSTALL_DIR -Move
Test-LocationPlan (Join-Path $base "新位置-$id\TtsDeviceAgent") '' SOURCE_MISSING -Move
$mockAgentRecord.StartName='LocalSystem'
Test-LocationPlan '' '' SERVICE_CONFLICT
if (Test-Path -LiteralPath $custom) { throw 'DRY_RUN_CREATED_DIRECTORY' }
'OK install location'

# Exercise only the transaction block against simulated directory copies and service switches.
$source=Get-Content -LiteralPath $setup -Raw -Encoding UTF8
$first=$source.IndexOf('$previous=$current')
$last=$source.IndexOf('Write-Output "ACTIVE $next"')
if ($first -lt 0 -or $last -le $first) { throw 'MISSING_TRANSACTION' }
$transaction=[scriptblock]::Create($source.Substring($first,$last-$first))
$moving=$true
$current="C:\Program Files\TtsDeviceAgent\versions\2.0.0-$id"
$versions=Join-Path $custom versions
$next=Join-Path $versions "2.0.4-$id"
$prior=Join-Path $custom previous.txt
function Stop-InstalledTray($Dir) {}
function Copy-VerifiedVersion($LiteralPath,$Destination) {
    if ($LiteralPath -ne $current -or (Split-Path $Destination) -ne $versions) { throw 'COPY' }
    $script:copied=$Destination
}
function Confirm-AgentPackage($Dir) { if ($Dir -ne $next) { throw 'VERIFY' } }
function Set-Content($LiteralPath,$Value,$Encoding) {
    if ($LiteralPath -ne $prior -or $Value -ne $script:copied) { throw 'PREVIOUS' }
    $script:recorded=$true
}
function Invoke-AgentSwitch($Dir) {
    $script:switches+=$Dir
    if ($failSwitch -and $Dir -eq $next) { throw 'SIMULATED_FAILURE' }
}
foreach ($failSwitch in $true,$false) {
    $script:switches=@()
    $script:recorded=$false
    try { & $transaction } catch { if ($_.Exception.Message -ne 'SIMULATED_FAILURE') { throw } }
    if ($failSwitch) {
        if (($switches -join '|') -ne "$next|$current" -or $recorded) { throw 'RESTORE_FAILED' }
    } elseif (($switches -join '|') -ne $next -or !$recorded) { throw 'RELOCATION_FAILED' }
}
'OK simulated migration and recovery'
