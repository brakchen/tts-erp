#Requires -Version 7.2
param([Parameter(Mandatory)][string]$Installer)
$ErrorActionPreference='Stop'
$file=(Resolve-Path -LiteralPath $Installer).Path
if ((Get-FileHash -LiteralPath $file).Hash -ne ((Get-Content -LiteralPath "$file.sha256" -Raw) -split '  ')[0]) { throw 'EXE_HASH_MISMATCH' }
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
