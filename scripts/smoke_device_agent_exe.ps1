#Requires -Version 7.2
param([Parameter(Mandatory)][string]$Installer)
$ErrorActionPreference='Stop'
$file=(Resolve-Path -LiteralPath $Installer).Path
if ((Get-FileHash -LiteralPath $file).Hash -ne ((Get-Content -LiteralPath "$file.sha256" -Raw) -split '  ')[0]) { throw 'EXE_HASH_MISMATCH' }
# Only inspect the installer produced by our build after verifying the digest.
$assembly=[Reflection.Assembly]::LoadFile($file)
$shell=$assembly.GetType('SetupTest').GetField('Shell',[Reflection.BindingFlags]'Static,NonPublic').GetValue($null)
if ($shell -ne (Join-Path ([Environment]::SystemDirectory) 'WindowsPowerShell\v1.0\powershell.exe')) { throw 'EXPECTED_INBOX_POWERSHELL' }
Write-Output "OK $shell"
$desktopStatus=$assembly.GetType('SetupTest').GetMethod('DesktopStatus',[Reflection.BindingFlags]'Static,NonPublic')
foreach ($case in @(
    @('TRAY_OK PAIRED','托盘已启动。$'),
    @('TRAY_OK SUBMITTED','托盘已启动。已提交注册'),
    @('TRAY_OK SKIPPED','已跳过配对'),
    @('TRAY_FAILED PAIR_FAILED','未确认托盘启动.*配对窗口未打开')
)) {
    $line=$desktopStatus.Invoke($null,[object[]]@("ACTIVE test`n"+$case[0]))
    if ($line -notmatch $case[1]) { throw "Unexpected status $line" }
}
Write-Output 'OK desktop status'
$dir=[IO.Directory]::CreateTempSubdirectory('设备助手 安装测试 ').FullName
$copy=Join-Path $dir "设备助手 测试.exe"
function Test-InstallerExit([int]$Expected,[string[]]$Arguments) {
    $p=Start-Process -FilePath $copy -ArgumentList $Arguments -WindowStyle Hidden -Wait -PassThru
    if ($p.ExitCode -ne $Expected) { throw "Expected $Expected got $($p.ExitCode)" }
    Write-Output "OK $Expected"
}
try {
    Copy-Item -LiteralPath $file -Destination $copy
    Test-InstallerExit 2 @('--check')
    Test-InstallerExit 2 @('--apply')
    Test-InstallerExit 0 @('--check','--allow-development')
    $bytes=[IO.File]::ReadAllBytes($copy)
    $offset=[int]($bytes.Length/2)
    $bytes[$offset]=$bytes[$offset] -bxor 1
    [IO.File]::WriteAllBytes($copy,$bytes)
    Test-InstallerExit 3 @('--check','--allow-development')
} finally {
    if (Test-Path -LiteralPath $copy) { Remove-Item -LiteralPath $copy }
    [IO.Directory]::Delete($dir)
}
