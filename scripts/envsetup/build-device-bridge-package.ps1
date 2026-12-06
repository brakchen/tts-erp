<#
Build a self-contained Windows package for the device bridge.

The package contains:
  bridge.exe                 windowsgui build (no console window)
  assets/scrcpy-server-*     pinned scrcpy server (Apache-2.0)
  platform-tools/            pinned adb.exe + DLLs + NOTICE (Apache-2.0)
  install-device-bridge.ps1  installer used by setup.ps1
  setup.ps1                  one-shot prompt + Apply wrapper
  .env.example / README.md / QUICKSTART.md

Usage:
  pwsh -NoProfile -File scripts/envsetup/build-device-bridge-package.ps1
  pwsh -NoProfile -File scripts/envsetup/build-device-bridge-package.ps1 `
    -OutputDirectory dist -Version 20261207 -SkipAdb
  pwsh ... -PlatformToolsZip C:\downloads\platform-tools_r37.0.3-win.zip
#>
[CmdletBinding()]
param(
    [string]$OutputDirectory,
    [string]$Version = (Get-Date -Format 'yyyyMMdd'),
    [switch]$SkipAdb,
    [string]$PlatformToolsZip
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$repo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../..')).Path
$bridge = Join-Path $repo 'tools/device_bridge'
if (-not $OutputDirectory) { $OutputDirectory = Join-Path $repo 'dist' }

$PlatformToolsVersion = '37.0.3'
$PlatformToolsUrl = 'https://dl.google.com/android/repository/platform-tools_r37.0.3-win.zip'
$PlatformToolsSha256 = '89d108360a3bf2924d3bea837239edaccc22fd6ff5befd3787c4348a9fe4f09d'

$go = Get-Command go -ErrorAction SilentlyContinue
if (-not $go) { throw 'GO_NOT_FOUND: build the package on a machine with Go 1.24+' }

New-Item -ItemType Directory -Path $OutputDirectory -Force | Out-Null
$stage = Join-Path $OutputDirectory "tts-device-bridge-$Version"
if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage -Recurse -Force }
New-Item -ItemType Directory -Path $stage -Force | Out-Null

Push-Location -LiteralPath $bridge
try {
    & $go.Source build '-trimpath' '-ldflags=-s -w -H=windowsgui' '-o' (Join-Path $stage 'bridge.exe') '.'
    if ($LASTEXITCODE -ne 0) { throw 'BRIDGE_BUILD_FAILED' }
} finally {
    Pop-Location
}

# scrcpy-server: reuse the local asset when present, otherwise fetch and verify.
$assetSource = Join-Path $bridge 'assets/scrcpy-server-v3.3.3'
$assetTarget = Join-Path $stage 'assets'
New-Item -ItemType Directory -Path $assetTarget -Force | Out-Null
if (Test-Path -LiteralPath $assetSource -PathType Leaf) {
    Copy-Item -LiteralPath $assetSource -Destination (Join-Path $assetTarget 'scrcpy-server-v3.3.3') -Force
} else {
    $fetch = Start-Process -FilePath (Join-Path $stage 'bridge.exe') -ArgumentList '-fetch-server' `
        -WorkingDirectory $stage -Wait -PassThru -NoNewWindow
    if ($fetch.ExitCode -ne 0) { throw 'SCRCPY_SERVER_FETCH_FAILED' }
}

if (-not $SkipAdb) {
    $tempRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("tts-package-tools-" + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $tempRoot -Force | Out-Null
    try {
        $zip = $PlatformToolsZip
        if (-not $zip) {
            $zip = Join-Path $tempRoot 'platform-tools.zip'
            Invoke-WebRequest -Uri $PlatformToolsUrl -OutFile $zip -UseBasicParsing
        }
        $actual = (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($actual -ne $PlatformToolsSha256) { throw 'PLATFORM_TOOLS_CHECKSUM_MISMATCH' }
        Expand-Archive -LiteralPath $zip -DestinationPath $tempRoot -Force

        $tools = Join-Path $stage 'platform-tools'
        New-Item -ItemType Directory -Path $tools -Force | Out-Null
        foreach ($name in 'adb.exe', 'AdbWinApi.dll', 'AdbWinUsbApi.dll', 'NOTICE.txt', 'source.properties', 'libwinpthread-1.dll') {
            $source = Join-Path $tempRoot "platform-tools/$name"
            if (Test-Path -LiteralPath $source -PathType Leaf) {
                Copy-Item -LiteralPath $source -Destination (Join-Path $tools $name) -Force
            }
        }
    } finally {
        Remove-Item -LiteralPath $tempRoot -Recurse -Force -ErrorAction SilentlyContinue
    }
}

Copy-Item -LiteralPath (Join-Path $bridge '.env.example') -Destination (Join-Path $stage '.env.example') -Force
Copy-Item -LiteralPath (Join-Path $bridge 'README.md') -Destination (Join-Path $stage 'README.md') -Force
Copy-Item -LiteralPath (Join-Path $repo 'scripts/envsetup/install-device-bridge.ps1') `
    -Destination (Join-Path $stage 'install-device-bridge.ps1') -Force

$setup = @'
<#
One-shot setup for this device bridge package.

  pwsh -NoProfile -File .\setup.ps1

Without parameters the installer prompts for DEVICE_BRIDGE_SECRET. Pass
-ErpApiUrl / -ErpApiKey to enable device-presence reporting.
#>
[CmdletBinding()]
param(
    [string]$BridgeSecret,
    [string]$ErpApiUrl = 'https://chen.daqiangplatform.com/tts',
    [string]$ErpApiKey,
    [string]$AllowedOrigins = 'https://chen.daqiangplatform.com',
    [switch]$NoStart
)
$ErrorActionPreference = 'Stop'
$arguments = @{
    Mode = 'Apply'
    BridgeDirectory = $PSScriptRoot
    AllowedOrigins = $AllowedOrigins
}
if ($BridgeSecret) { $arguments.BridgeSecret = $BridgeSecret }
if ($ErpApiUrl) { $arguments.ErpApiUrl = $ErpApiUrl }
if ($ErpApiKey) { $arguments.ErpApiKey = $ErpApiKey }
if ($NoStart) { $arguments.NoStart = $true }
& (Join-Path $PSScriptRoot 'install-device-bridge.ps1') @arguments
'@
[IO.File]::WriteAllText((Join-Path $stage 'setup.ps1'), $setup, (New-Object System.Text.UTF8Encoding($false)))

$quickstart = @"
# tts-erp device bridge ($Version)

1. 解压本目录到任意位置（例如 ``C:\tts-device-bridge``）。
2. 安装手机 USB 驱动并开启 USB 调试；首次连接时在手机上允许调试授权。
3. 右键 ``setup.ps1`` → “使用 PowerShell 运行”，或：

   ``powershell -ExecutionPolicy Bypass -File .\setup.ps1``

   按提示输入：
   - ``DEVICE_BRIDGE_SECRET``：与 ERP 的 ``TTS_ERP_DEVICE_BRIDGE_SECRET`` 相同；
   - ``TTS_ERP_API_KEY``：在 API 服务器创建的 readwrite key（用于在线状态上报，可留空）。

4. 脚本会启动随包的 ADB Server、写入 ``.env``、注册登录计划任务并检查 ``/healthz``。
5. 打开 ERP 设备绑定页，约 30 秒内应看到设备“在线”。

可选：把 ``.env`` 加密为 ``.env.enc``（Windows DPAPI，绑定当前用户）：

``Start-Process .\bridge.exe -ArgumentList '-seal' -Wait -NoNewWindow``

验证能正常启动后可删除明文 ``.env``。

日志：``bridge.log``。卸载：``powershell -ExecutionPolicy Bypass -File .\install-device-bridge.ps1 -Mode Uninstall -BridgeDirectory .``。

platform-tools 与 scrcpy-server 的许可证见各自目录下的 NOTICE 文件。
"@
[IO.File]::WriteAllText((Join-Path $stage 'QUICKSTART.md'), $quickstart, (New-Object System.Text.UTF8Encoding($false)))

$zipPath = Join-Path $OutputDirectory "tts-device-bridge-$Version.zip"
if (Test-Path -LiteralPath $zipPath) { Remove-Item -LiteralPath $zipPath -Force }
Compress-Archive -Path (Join-Path $stage '*') -DestinationPath $zipPath -Force

[ordered]@{
    package = $zipPath
    stage = $stage
    bundleAdb = (-not $SkipAdb)
    platformToolsVersion = $PlatformToolsVersion
    files = (Get-ChildItem -LiteralPath $stage -Recurse -File | Measure-Object).Count
} | ConvertTo-Json -Depth 4
