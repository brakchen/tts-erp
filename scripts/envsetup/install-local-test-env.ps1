<#
.SYNOPSIS
  本地测试环境安装（Windows 主机，经 WSL）。

.DESCRIPTION
  缺什么装什么，幂等。步骤：

    1. 不是 Windows            -> SKIP_USE_CI（退出码 10）
    2. 没有 WSL / 没有发行版   -> 默认 SKIP_USE_CI（退出码 10）；
                                   只有显式给 -InstallWsl 才会安装（需要管理员 + 可能重启）
    3. WSL 内没有仓库          -> 从 Windows 侧仓库克隆到 WSL 原生路径，并把 origin 指回真实远端
    4. 委派 scripts/envsetup/install-local-test-env.sh 在 WSL 内安装 PostgreSQL 18、
       Python 3.13 venv、Node 22、.env.test、前端依赖，并重建测试模板库 + 冒烟

  WSL 内可能提示输入 sudo 密码；在真实终端里运行即可输入。

.PARAMETER RepoPath
  WSL 内的仓库路径（Linux 原生文件系统）。默认 ~/tts-erp。

.PARAMETER Distro
  指定 WSL 发行版；默认优先选 WSL2 发行版。

.PARAMETER WindowsRepoPath
  作为克隆来源的 Windows 仓库路径。默认是本脚本所在的仓库根目录。

.PARAMETER InstallWsl
  没有 WSL / 没有发行版时，真正执行 wsl --install（需要管理员权限，可能需要重启）。

.PARAMETER DryRun
  只打印将要执行的命令，不改动系统。

.PARAMETER SkipApt
  不安装系统包（PostgreSQL 18 已装好时用）。

.PARAMETER SkipTemplate
  不重建测试模板库、不跑冒烟。

.EXAMPLE
  pwsh scripts/envsetup/install-local-test-env.ps1

.EXAMPLE
  pwsh scripts/envsetup/install-local-test-env.ps1 -InstallWsl

.EXAMPLE
  pwsh scripts/envsetup/install-local-test-env.ps1 -DryRun
#>
[CmdletBinding()]
param(
  [string]$RepoPath = '~/tts-erp',
  [string]$Distro = '',
  [string]$WindowsRepoPath = '',
  [switch]$InstallWsl,
  [switch]$DryRun,
  [switch]$SkipApt,
  [switch]$SkipTemplate
)

$ErrorActionPreference = 'Stop'
$NullChar = [string][char]0

function Write-Section([string]$Text) { Write-Host ''; Write-Host "-- $Text" }
function Write-Ok([string]$Text)      { Write-Host "  [OK]   $Text" }
function Write-Warn([string]$Text)    { Write-Host "  [WARN] $Text" }
function Write-Fail([string]$Text)    { Write-Host "  [FAIL] $Text" }
function Write-Skip([string]$Text)    { Write-Host "  [SKIP] $Text" }

function Exit-SkipUseCi([string]$Reason) {
  Write-Skip $Reason
  Write-Host ''
  Write-Host '== 结论: SKIP_USE_CI =='
  Write-Host '   本机不做本地测试；推送分支并开 PR，用 GitHub Actions 的 lint / frontend / backend 三个 job 验证。'
  exit 10
}

function Test-IsAdmin {
  $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
  $principal = New-Object Security.Principal.WindowsPrincipal($identity)
  return $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Get-WslDistros {
  $rows = @()
  $env:WSL_UTF8 = '1'
  $raw = @()
  try { $raw = @(& wsl.exe -l -v 2>$null) } catch { $raw = @() }
  foreach ($line in $raw) {
    $text = ($line -replace $NullChar, '').TrimEnd()
    if ($text -match '^\s*\*?\s*(?<name>\S+)\s+(?<state>\S+)\s+(?<version>\d+)\s*$') {
      $rows += [pscustomobject]@{
        Name    = $Matches['name']
        State   = $Matches['state']
        Version = [int]$Matches['version']
      }
    }
  }
  return $rows
}

Write-Host '== tts-erp 本地测试环境安装（Windows / WSL）=='

# ---------- 0. 平台判定 ----------
$onWindows = if ($null -ne $IsWindows) { $IsWindows } else { [System.Environment]::OSVersion.Platform -eq 'Win32NT' }
if (-not $onWindows) {
  Exit-SkipUseCi '当前不是 Windows；Linux 主机请直接运行 scripts/envsetup/install-local-test-env.sh'
}

# ---------- 1. WSL ----------
Write-Section 'WSL'
$wsl = Get-Command wsl.exe -ErrorAction SilentlyContinue
$rows = @()
if ($wsl) { $rows = @(Get-WslDistros) }

if ($rows.Count -eq 0) {
  if (-not $InstallWsl) {
    Write-Host '   如需安装 WSL（管理员权限，安装后可能需要重启 Windows）：'
    Write-Host '     pwsh scripts/envsetup/install-local-test-env.ps1 -InstallWsl'
    Exit-SkipUseCi '没有可用的 WSL 发行版'
  }
  if (-not (Test-IsAdmin)) {
    Write-Fail '安装 WSL 需要管理员权限：请以管理员身份打开终端后重跑本脚本'
    exit 1
  }
  Write-Warn '即将执行：wsl.exe --install -d Ubuntu-24.04 --no-launch'
  if ($DryRun) {
    Write-Host '  [dry-run] 未执行任何命令'
    exit 0
  }
  & wsl.exe --install -d Ubuntu-24.04 --no-launch
  if ($LASTEXITCODE -ne 0) {
    Write-Fail ('wsl --install 失败（退出码 {0}）' -f $LASTEXITCODE)
    exit 1
  }
  Write-Host ''
  Write-Host '== 结论: LOCAL_NOT_READY（等待重启）=='
  Write-Host '   重启 Windows 后重新运行本脚本；在此之前请用 GitHub Actions CI 验证。'
  exit 1
}

foreach ($row in $rows) {
  Write-Ok ('发行版 {0}（状态 {1}，WSL {2}）' -f $row.Name, $row.State, $row.Version)
}
if ($Distro) {
  $target = $rows | Where-Object { $_.Name -eq $Distro } | Select-Object -First 1
  if (-not $target) {
    Write-Fail ('指定的发行版 {0} 不存在；可用: {1}' -f $Distro, (($rows | ForEach-Object Name) -join ', '))
    exit 1
  }
} else {
  $target = $rows | Sort-Object -Property Version -Descending | Select-Object -First 1
}

# ---------- 2. WSL 内的仓库 ----------
Write-Section 'WSL 内的仓库'
$repoCheck = "test -d '$RepoPath/.git' && echo REPO_OK"
$repoOut = (& wsl.exe -d $target.Name -e bash -lc $repoCheck 2>$null)
if (($repoOut -join '').Trim() -eq 'REPO_OK') {
  Write-Ok ('仓库已存在：{0}' -f $RepoPath)
} else {
  if (-not $WindowsRepoPath) {
    $WindowsRepoPath = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
  }
  if (-not (Test-Path (Join-Path $WindowsRepoPath '.git'))) {
    Write-Fail ('Windows 侧仓库路径无效：{0}（用 -WindowsRepoPath 指定含 .git 的仓库根目录）' -f $WindowsRepoPath)
    exit 1
  }
  $wslSource = (& wsl.exe -d $target.Name -e wslpath -a $WindowsRepoPath 2>$null)
  if ($LASTEXITCODE -ne 0 -or -not $wslSource) {
    Write-Fail ('无法把 {0} 转换成 WSL 路径' -f $WindowsRepoPath)
    exit 1
  }
  $wslSource = ($wslSource -join '').Trim()
  $originUrl = ''
  try { $originUrl = (& git -C $WindowsRepoPath remote get-url origin 2>$null) } catch { $originUrl = '' }
  if ($originUrl) { $originUrl = ($originUrl -join '').Trim() }

  Write-Warn ('WSL 内没有仓库，将从 {0} 克隆到 {1}' -f $wslSource, $RepoPath)
  if ($DryRun) {
    Write-Host ("  [dry-run] git clone '{0}' '{1}'" -f $wslSource, $RepoPath)
    if ($originUrl) { Write-Host ("  [dry-run] git -C '{0}' remote set-url origin '{1}'" -f $RepoPath, $originUrl) }
  } else {
    $parentDir = Split-Path -Parent $RepoPath
    $cloneCommand = "mkdir -p '$parentDir' 2>/dev/null; git clone '$wslSource' '$RepoPath'"
    & wsl.exe -d $target.Name -e bash -lc $cloneCommand
    if ($LASTEXITCODE -ne 0) {
      Write-Fail '克隆失败'
      exit 1
    }
    if ($originUrl) {
      & wsl.exe -d $target.Name -e bash -lc "git -C '$RepoPath' remote set-url origin '$originUrl'"
      Write-Ok ('origin 已指回 {0}' -f $originUrl)
    }
    Write-Ok ('仓库已就绪：{0}' -f $RepoPath)
    Write-Host ('   如需切分支：wsl -d {0} -e bash -lc "git -C {1} checkout <branch>"' -f $target.Name, $RepoPath)
  }
}

# ---------- 3. 委派给 bash 安装 ----------
Write-Section '委派 scripts/envsetup/install-local-test-env.sh'
$flags = @()
if ($DryRun)       { $flags += '--dry-run' }
if ($SkipApt)      { $flags += '--skip-apt' }
if ($SkipTemplate) { $flags += '--skip-template' }
$flagText = ($flags -join ' ')
$command = "cd '$RepoPath' && bash scripts/envsetup/install-local-test-env.sh $flagText"
Write-Host ('  命令: wsl -d {0} -e bash -lc "{1}"' -f $target.Name, $command)
& wsl.exe -d $target.Name -e bash -lc $command
$code = $LASTEXITCODE
exit $code
