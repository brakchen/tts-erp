#Requires -Version 5.1
param([Parameter(Mandatory)][string]$PackageDir)
$ErrorActionPreference='Stop'
$version=(Get-Content (Join-Path $PackageDir VERSION) -Raw).Trim()
$setup=Join-Path $PackageDir 'setup.ps1'
$ast=[Management.Automation.Language.Parser]::ParseFile($setup,[ref]$null,[ref]$null)
foreach($name in 'Get-DesktopOperator','Stop-InstalledTray','Test-RemovalReady','Get-VerifiedVersions','Undo-FirstInstall') {
    $fn=$ast.Find({param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name},$true)
    if (!$fn) { throw "MISSING $name" }
    . ([scriptblock]::Create($fn.Extent.Text))
}
$reported=& (Join-Path $PackageDir agent.exe) --version
if ($LASTEXITCODE -or $reported -ne $version) { throw 'VERSION_MISMATCH' }
$testRoot=Join-Path $env:TEMP ("设备助手 安装恢复 "+[guid]::NewGuid().ToString('N'))
$versions=Join-Path $testRoot versions
$copy=Join-Path $versions ("2.0.7-"+[guid]::NewGuid().ToString('N'))
$null=[IO.Directory]::CreateDirectory($copy)
$lockFile=Join-Path $copy 'tray.exe'
[IO.File]::WriteAllText($lockFile,'test')
function Confirm-AgentPackage($Dir) { if($Dir -ne $copy){throw 'unexpected directory'} }
try {
    if ((Get-VerifiedVersions $versions) -ne $copy) {throw 'recovery not recognized'}
    $stream=[IO.File]::Open($lockFile,'Open','Read','None')
    try {
        try { Test-RemovalReady $versions; throw 'MISSED_LOCK' }
        catch { if ($_.Exception.Message -ne 'INSTALL_FILES_BUSY') {throw} }
    } finally { $stream.Dispose() }
    Test-RemovalReady $versions
    $null=[IO.Directory]::CreateDirectory((Join-Path $versions 'unrelated'))
    try { Get-VerifiedVersions $versions; throw 'UNKNOWN_FOLDER_ACCEPTED' }
    catch { if ($_.Exception.Message -ne 'UNTRUSTED_PATH') {throw} }
} finally {
    [IO.File]::Delete($lockFile)
    if(Test-Path (Join-Path $versions 'unrelated')){[IO.Directory]::Delete((Join-Path $versions 'unrelated'))}
    [IO.Directory]::Delete($copy)
    [IO.Directory]::Delete($versions)
    [IO.Directory]::Delete($testRoot)
}
'OK version, managed residuals, file locks'

# Exercise the actual setup transaction without invoking SCM, user groups or the desktop.
$source=Get-Content $setup -Raw -Encoding UTF8
$i=$source.IndexOf('$previous=$current')
$j=$source.IndexOf('Write-Output "ACTIVE $next"')
if ($i -lt 0 -or $j -le $i) {throw 'MISSING_TRANSACTION'}
$transaction=[scriptblock]::Create($source.Substring($i,$j-$i))
function Stop-InstalledTray($Dir) { $script:events+='tray' }
function Get-LocalGroup($Name,$ErrorAction) { return $true }
function Add-LocalGroupMember($Group,$Member) { $script:events+='grant' }
function Remove-LocalGroupMember($Group,$Member) { $script:events+='revoke' }
function Invoke-AgentSwitch($Dir) { $script:events+='switch';throw 'SIMULATED_START_FAILURE' }
function Undo-FirstInstall($Dir) { if($Dir -ne $next){throw 'BAD_UNDO'}; $script:events+='undo' }
function Confirm-AgentPackage($Dir) { $script:events+='verify' }
$script:events=@()
$current=$null
$moving=$false
$next='SIMULATED_VERSION'
$operatorSid=[pscustomobject]@{Value='TEST_ONLY'}
try { & $transaction;throw 'MISSED_FAILURE' }
catch { if($_.Exception.Message -ne 'SIMULATED_START_FAILURE'){throw} }
if (($events -join ',') -ne 'verify,tray,grant,switch,revoke,undo'){throw 'INCORRECT_UNDO'}
'OK simulated rollback of first registration and newly granted membership'
