<#
.SYNOPSIS
  本地测试环境体检（Windows 主机）。

.DESCRIPTION
  Windows 不能原生跑 tts-erp 的隔离测试（scripts/test_isolated.sh 依赖 bash 5、
  util-linux flock、POSIX 权限位）。本脚本的判定顺序：

    1. 不是 Windows            -> SKIP_USE_CI（退出码 10）
    2. 没有 WSL 或没有发行版   -> SKIP_USE_CI（退出码 10）
    3. WSL 可用                -> 在 WSL 里跑 scripts/envsetup/check-local-test-env.sh
                                  0  = LOCAL_READY
                                  1  = LOCAL_NOT_READY（先跑 install-local-test-env.ps1）
                                  10 = SKIP_USE_CI

  只读：不安装任何东西、不改 WSL 配置、不改仓库。

.PARAMETER RepoPath
  WSL 内的仓库路径（Linux 原生文件系统，不要用 /mnt/<盘>）。默认 ~/tts-erp。

.PARAMETER Distro
  指定 WSL 发行版名称；默认优先选 WSL2 发行版。

.EXAMPLE
  pwsh scripts/envsetup/check-local-test-env.ps1

.EXAMPLE
  pwsh scripts/envsetup/check-local-test-env.ps1 -RepoPath ~/work/tts-erp -Distro Ubuntu-22.04
#>
[CmdletBinding()]
param(
  [string]$RepoPath = '~/tts-erp',
  [string]$Distro = ''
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

function Get-WslHome([string]$Distro) {
  $out = @()
  try { $out = @(& wsl.exe -d $Distro -e bash -lc 'printf %s "$HOME"' 2>$null) } catch { $out = @() }
  if ($LASTEXITCODE -ne 0) { return '' }
  return (($out -join '').Trim())
}

function Expand-WslPath([string]$Path, [string]$WslHome) {
  # 参数不能叫 $Home：PowerShell 的 $HOME 是只读自动变量，赋值会报错。
  if ([string]::IsNullOrWhiteSpace($Path)) { return $Path }
  if ($Path -eq '~') { return $WslHome }
  if ($Path.StartsWith('~/')) { return ($WslHome.TrimEnd('/') + '/' + $Path.Substring(2)) }
  return $Path
}

function Quote-Bash([string]$Value) {
  # 单引号内是 bash 的字面量；内嵌单引号按 '\'' 转义。
  $q = [string][char]39
  $bs = [string][char]92
  $escaped = $Value.Replace($q, ($q + $bs + $q + $q))
  return $q + $escaped + $q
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

Write-Host '== tts-erp 本地测试环境体检（Windows）=='

# ---------- 0. 平台判定 ----------
$onWindows = if ($null -ne $IsWindows) { $IsWindows } else { [System.Environment]::OSVersion.Platform -eq 'Win32NT' }
if (-not $onWindows) {
  Exit-SkipUseCi '当前不是 Windows；Linux 主机请直接运行 scripts/envsetup/check-local-test-env.sh'
}

# ---------- 1. WSL ----------
Write-Section 'WSL'
$wsl = Get-Command wsl.exe -ErrorAction SilentlyContinue
if (-not $wsl) {
  Exit-SkipUseCi '没有找到 wsl.exe：本机未安装 WSL'
}

$rows = @(Get-WslDistros)
if ($rows.Count -eq 0) {
  Exit-SkipUseCi 'WSL 已安装但没有可用发行版'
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
if ($target.Version -lt 2) {
  Write-Warn ('发行版 {0} 是 WSL {1}；建议升级到 WSL2：wsl --set-version {0} 2' -f $target.Name, $target.Version)
}

$kernel = (& wsl.exe -d $target.Name -e bash -lc 'uname -s' 2>$null)
if ($LASTEXITCODE -ne 0 -or ($kernel -join '').Trim() -ne 'Linux') {
  Write-Fail ('发行版 {0} 无法执行 bash；先启动一次该发行版完成初始化，再重跑' -f $target.Name)
  exit 1
}
Write-Ok ('在 {0} 内执行 bash 正常' -f $target.Name)

# ---------- 2. WSL 内的仓库 ----------
Write-Section 'WSL 内的仓库'
# bash 只在未加引号时展开前导 ~；单引号里的 ~/tts-erp 会被当成字面目录名。
# 所以先取 WSL 用户家目录，在 PowerShell 侧展开成绝对路径，再统一加引号传给 bash。
$wslHome = Get-WslHome $target.Name
if (-not $wslHome) {
  Write-Fail ('无法读取发行版 {0} 的用户家目录；先启动一次该发行版完成初始化，再重跑' -f $target.Name)
  exit 1
}
$repoPath = Expand-WslPath $RepoPath $wslHome
$repoArg = Quote-Bash $repoPath
$repoGitArg = Quote-Bash ($repoPath + '/.git')
Write-Ok ('WSL 用户家目录：{0}；仓库路径：{1}' -f $wslHome, $repoPath)
$repoCheck = "test -d $repoGitArg && echo REPO_OK"
$repoOut = (& wsl.exe -d $target.Name -e bash -lc $repoCheck 2>$null)
if (($repoOut -join '').Trim() -ne 'REPO_OK') {
  Write-Fail ('WSL 内没有仓库：{0}' -f $repoPath)
  Write-Host '   修复：pwsh scripts/envsetup/install-local-test-env.ps1（会把 Windows 侧仓库克隆到 WSL 原生路径）'
  Write-Host '   或者不开本地环境：推送分支开 PR，用 GitHub Actions CI 验证。'
  exit 1
}
Write-Ok ('仓库存在：{0}' -f $repoPath)

# ---------- 3. 委派给 bash 体检 ----------
Write-Section '委派 scripts/envsetup/check-local-test-env.sh'
$command = "cd $repoArg && bash scripts/envsetup/check-local-test-env.sh"
& wsl.exe -d $target.Name -e bash -lc $command
$code = $LASTEXITCODE
exit $code
