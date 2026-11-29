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
    [string]$PrivateDataDirectory,
    [string]$Config,
    [string]$BusinessDate
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$repo = (Resolve-Path -LiteralPath $RepositoryRoot).Path
$venv = [IO.Path]::GetFullPath($VenvDirectory)
$targetPython = Join-Path $venv 'Scripts/python.exe'
function Test-PrivateAcl([string]$Directory) {
    $currentSid = [Security.Principal.WindowsIdentity]::GetCurrent().User
    $allowed = @($currentSid.Value, 'S-1-5-18', 'S-1-5-32-544')
    $acl = Get-Acl -LiteralPath $Directory
    if (-not $acl.AreAccessRulesProtected) { return $false }
    if ($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -notin $allowed) { return $false }
    $full = @{}
    $inherit = [Security.AccessControl.InheritanceFlags]::ContainerInherit -bor [Security.AccessControl.InheritanceFlags]::ObjectInherit
    foreach ($rule in $acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])) {
        if ($rule.AccessControlType -ne [Security.AccessControl.AccessControlType]::Allow -or $rule.IdentityReference.Value -notin $allowed -or $rule.IsInherited) { return $false }
        if (($rule.FileSystemRights -band [Security.AccessControl.FileSystemRights]::FullControl) -eq [Security.AccessControl.FileSystemRights]::FullControl -and $rule.InheritanceFlags -eq $inherit -and $rule.PropagationFlags -eq [Security.AccessControl.PropagationFlags]::None) {
            $full[$rule.IdentityReference.Value] = $true
        }
    }
    return @($allowed | Where-Object { -not $full.ContainsKey($_) }).Count -eq 0
}
function Protect-NewPrivateDirectory([string]$Directory, [bool]$Apply) {
    $path = [IO.Path]::GetFullPath($Directory).TrimEnd('\', '/')
    $nodeRoot = [IO.Path]::GetDirectoryName($venv.TrimEnd('\', '/'))
    if (-not $path.StartsWith($nodeRoot.TrimEnd('\', '/') + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase) -or $path -eq $venv -or $path.StartsWith($venv + [IO.Path]::DirectorySeparatorChar, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'PRIVATE_DIRECTORY_OUTSIDE_NODE_ROOT'
    }
    $cursor = $path
    while ($cursor) {
        if (Test-Path -LiteralPath $cursor) {
            $item = Get-Item -LiteralPath $cursor -Force
            if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { throw 'PRIVATE_DIRECTORY_REPARSE_OR_FILE' }
        }
        $cursor = [IO.Path]::GetDirectoryName($cursor)
    }
    if (-not (Test-Path -LiteralPath $path)) {
        if (-not $Apply) { return $false }
        # No -Force: if another owner creates the path, never change its ACL.
        New-Item -ItemType Directory -Path $path -ErrorAction Stop | Out-Null
        $acl = New-Object Security.AccessControl.DirectorySecurity
        $acl.SetAccessRuleProtection($true, $false)
        $currentSid = [Security.Principal.WindowsIdentity]::GetCurrent().User
        $acl.SetOwner($currentSid)
        $inherit = [Security.AccessControl.InheritanceFlags]::ContainerInherit -bor [Security.AccessControl.InheritanceFlags]::ObjectInherit
        foreach ($sid in @($currentSid.Value, 'S-1-5-18', 'S-1-5-32-544')) {
            $identity = New-Object Security.Principal.SecurityIdentifier($sid)
            $rule = New-Object Security.AccessControl.FileSystemAccessRule($identity, [Security.AccessControl.FileSystemRights]::FullControl, $inherit, [Security.AccessControl.PropagationFlags]::None, [Security.AccessControl.AccessControlType]::Allow)
            $acl.AddAccessRule($rule)
        }
        Set-Acl -LiteralPath $path -AclObject $acl
    }
    return Test-PrivateAcl $path
}
if (-not (Test-Path -LiteralPath (Join-Path $repo 'pyproject.toml') -PathType Leaf)) {
    throw 'REPOSITORY_INVALID'
}
if ($Config -and -not $BusinessDate) { throw 'BUSINESS_DATE_REQUIRED' }
if ($Config) { $Config = (Resolve-Path -LiteralPath $Config).Path }
$plan = @{
    mode = $Mode; venv = $venv; python = $targetPython; repository = $repo
    steps = @('Create private venv if absent', 'Install this repository into that venv', 'Install uiautomator2==3.7.0', 'Inspect local package metadata')
    deviceActionsRun = $false; skillsInstalled = $false; plansCreated = $false
    ntfsAclVerified = $false; privacyStatus = 'operator_configuration_required'
}
if ($PrivateDataDirectory) {
    $plan['privateDataDirectory'] = [IO.Path]::GetFullPath($PrivateDataDirectory)
    $plan['steps'] += 'Protect only a newly created private data directory; verify existing ACL without changing it'
}
if ($Mode -eq 'DryRun') { $plan | ConvertTo-Json -Depth 5; exit 0 }
if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) { throw 'WINDOWS_REQUIRED' }
$aclVerified = $false
if ($PrivateDataDirectory) {
    $aclVerified = Protect-NewPrivateDirectory $PrivateDataDirectory ($Mode -eq 'Apply')
    if (-not $aclVerified) { throw 'PRIVATE_DIRECTORY_ACL_NOT_VERIFIED' }
}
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
        $resultJson = & $targetPython -m tts_erp_v2.publishing.daily.node_setup check --config $Config --date $BusinessDate
        $code = $LASTEXITCODE
    } else {
        $resultJson = @'
import importlib.metadata as m,json,sys
names=("tts-erp","httpx","uiautomator2","adbutils","Pillow"); versions={}; missing=[]
for name in names:
 try: versions[name]=m.version(name)
 except m.PackageNotFoundError: missing.append(name)
ok=not missing and sys.version_info >= (3,13) and sys.prefix != sys.base_prefix and versions.get("uiautomator2")=="3.7.0"
print(json.dumps({"ok":ok,"python":sys.executable,"packages":versions,"missing":missing,"readiness":"local_packages_only","deviceActionsRun":False,"ntfsAclVerified":False,"privacyStatus":"operator_configuration_required"}))
raise SystemExit(0 if ok else 2)
'@ | & $targetPython -
        $code = $LASTEXITCODE
    }
} finally { Pop-Location }
$result = $resultJson | ConvertFrom-Json
$result | Add-Member -NotePropertyName ntfsAclVerified -NotePropertyValue $aclVerified -Force
$result | Add-Member -NotePropertyName privacyStatus -NotePropertyValue $(if ($aclVerified) { 'verified_explicit_directory' } else { 'operator_configuration_required' }) -Force
if ($PrivateDataDirectory) { $result | Add-Member -NotePropertyName privateDataDirectory -NotePropertyValue ([IO.Path]::GetFullPath($PrivateDataDirectory)) -Force }
$result | ConvertTo-Json -Depth 8
exit $code
