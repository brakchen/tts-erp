<#
Prepare an explicit private Windows venv. Check/DryRun never install packages.
Python venv/pip are the only installers; no global pip, legacy venv copying,
phone commands, cron changes, credentials or skill installation.
Refs: https://docs.python.org/3/library/venv.html
      https://pip.pypa.io/en/stable/topics/local-project-installs/
#>
[CmdletBinding()]
param(
    [ValidateSet('Check', 'DryRun', 'Apply')][string]$Mode = 'Check',
    [string]$Python = 'python',
    [Parameter(Mandatory = $true)][string]$VenvDirectory,
    [string]$RepositoryRoot = (Join-Path $PSScriptRoot '../..'),
    [string]$Config,
    [string]$BusinessDate
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$repo = (Resolve-Path -LiteralPath $RepositoryRoot).Path
$venv = [IO.Path]::GetFullPath($VenvDirectory)
$targetPython = Join-Path $venv 'Scripts/python.exe'
if (-not (Test-Path -LiteralPath (Join-Path $repo 'pyproject.toml') -PathType Leaf)) {
    throw 'REPOSITORY_INVALID'
}
if ($Config -and -not $BusinessDate) { throw 'BUSINESS_DATE_REQUIRED' }
if ($Config) { $Config = (Resolve-Path -LiteralPath $Config).Path }
$plan = @{
    mode = $Mode; venv = $venv; python = $targetPython; repository = $repo
    steps = @('Create private venv if absent', 'Install this repository into that venv', 'Install uiautomator2==3.7.0', 'Inspect local package metadata')
    deviceActionsRun = $false; skillsInstalled = $false; plansCreated = $false
}
if ($Mode -eq 'DryRun') { $plan | ConvertTo-Json -Depth 5; exit 0 }
if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) { throw 'WINDOWS_REQUIRED' }
if ($Mode -eq 'Check' -and -not (Test-Path -LiteralPath $targetPython -PathType Leaf)) {
    $plan['ok'] = $false
    $plan['reasonCode'] = 'PRIVATE_VENV_MISSING'
    $plan | ConvertTo-Json -Depth 5
    exit 2
}
if ($Mode -eq 'Apply') {
    if (-not (Test-Path -LiteralPath $targetPython -PathType Leaf)) {
        if ((Test-Path -LiteralPath $venv) -and (Get-ChildItem -LiteralPath $venv -Force | Select-Object -First 1)) {
            throw 'VENV_DIRECTORY_NOT_EMPTY'
        }
        & $Python -c 'import sys; raise SystemExit(0 if sys.version_info >= (3,13) else 2)'
        if ($LASTEXITCODE -ne 0) { throw 'PYTHON_313_REQUIRED' }
        & $Python -m venv $venv
        if ($LASTEXITCODE -ne 0) { throw 'PRIVATE_VENV_CREATION_FAILED' }
    }
    if (-not (Test-Path -LiteralPath (Join-Path $venv 'pyvenv.cfg') -PathType Leaf)) {
        throw 'PRIVATE_VENV_REQUIRED'
    }
    & $targetPython -c 'import sys; raise SystemExit(0 if sys.prefix != sys.base_prefix and sys.version_info >= (3,13) else 2)'
    if ($LASTEXITCODE -ne 0) { throw 'PRIVATE_VENV_INVALID' }
    & $targetPython -m pip install --disable-pip-version-check $repo 'uiautomator2==3.7.0'
    if ($LASTEXITCODE -ne 0) { throw 'PRIVATE_PACKAGE_INSTALL_FAILED' }
}
Push-Location -LiteralPath $repo
try {
    if ($Config) {
        & $targetPython -m tts_erp_v2.publishing.daily.node_setup check --config $Config --date $BusinessDate
        $code = $LASTEXITCODE
    } else {
        & $targetPython -c 'import importlib.metadata as m,json,sys; names=("tts-erp","httpx","uiautomator2","adbutils","Pillow"); versions={}; missing=[]
for name in names:
 try: versions[name]=m.version(name)
 except m.PackageNotFoundError: missing.append(name)
ok=not missing and sys.version_info >= (3,13) and sys.prefix != sys.base_prefix and versions.get("uiautomator2")=="3.7.0"
print(json.dumps({"ok":ok,"python":sys.executable,"packages":versions,"missing":missing,"readiness":"local_packages_only","deviceActionsRun":False})); raise SystemExit(0 if ok else 2)'
        $code = $LASTEXITCODE
    }
} finally { Pop-Location }
exit $code
