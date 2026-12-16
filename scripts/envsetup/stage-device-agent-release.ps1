#Requires -Version 7.2
# Prepare an immutable Windows release. ERP activation is a separate, authenticated
# action performed by the development agent (docs/guides/device-agent-release.md).
[CmdletBinding()]
param(
    [string]$OutputDirectory=(Join-Path $HOME 'Documents/ChatGPT/tts-erp/outputs'),
    [string]$CacheDirectory,
    [switch]$Offline,
    [switch]$DryRun
)
$ErrorActionPreference='Stop'
$repo=(Resolve-Path "$PSScriptRoot/../..").Path
$base='742c02ab94f5a1e432f499443a14edb7bb45fd75' # master at 2.0.19
$inputs=@(
    'tools/device_bridge/cmd','tools/device_bridge/internal',
    'tools/device_bridge/go.mod','tools/device_bridge/go.sum',
    'tools/device_bridge/deploy/setup.ps1','tools/device_bridge/deploy/SetupTest.cs',
    'scripts/envsetup/install-device-agent.ps1','scripts/envsetup/build-device-agent-package.ps1',
    'scripts/envsetup/build-device-agent-test-exe.ps1',
    ':(exclude)**/*_test.go',':(exclude)**/*.md',':(exclude)**/testdata/**',
    ':(exclude)**/*_linux.go'
)
function Invoke-ReleaseGit {
    $result=git -C $repo @args
    if ($LASTEXITCODE) { throw "GIT_FAILED $args" }
    return $result
}
$sha=Invoke-ReleaseGit rev-parse HEAD
# Count first-parent changes, not commits on the feature branch. Replays of a
# merge (including after withdrawal) always resolve to the same version.
if ((Invoke-ReleaseGit rev-parse --is-shallow-repository) -ne 'false') { throw 'FULL_HISTORY_REQUIRED' }
Invoke-ReleaseGit merge-base --is-ancestor $base $sha
$changes=@(Invoke-ReleaseGit rev-list --first-parent "$base..$sha" '--' @inputs)
if (!$changes.Count -or $changes[0] -ne $sha) {
    Write-Output "SKIP $sha (no Windows client changes)"
    return
}
$patch=19+$changes.Count
if ($patch -gt 9999) { throw 'NEW_VERSION_BASE_REQUIRED' }
$v="2.0.$patch"
$out=Join-Path ([IO.Path]::GetFullPath($OutputDirectory)) "Windows-EXE-$v"
$manifest=Join-Path $out "$v.json"
$zip=Join-Path $out "tts-device-agent-$v-win-x64.zip"
$exe=Join-Path $out "TTS-Device-Agent-$v-Windows-x64-Setup.exe"
if ($DryRun) { Write-Output "PLAN $sha -> $v -> $out"; return }
if (!$IsWindows) { throw 'WINDOWS_SIGNER_REQUIRED' }
Invoke-ReleaseGit -c http.sslBackend=schannel fetch origin master
$latest=Invoke-ReleaseGit rev-list --first-parent -1 "$base..origin/master" '--' @inputs
if (!$latest) { Write-Output 'SKIP (no Windows client changes)'; return }
if ($sha -ne $latest) { throw "CHECKOUT_LATEST_CLIENT_MERGE $latest" }
if (Invoke-ReleaseGit status --porcelain --untracked-files=all) { throw 'DIRTY_CHECKOUT' }
$ci=gh run list --workflow ci.yml --branch master --event push --commit $sha --limit 1 --json conclusion --jq '.[0].conclusion'
if ($LASTEXITCODE -or [string]$ci -ne 'success') { throw 'MASTER_CI_NOT_GREEN' }

function Invoke-ReleaseHost([string]$Command) {
    $reply=ssh -o BatchMode=yes tts-erp-prod $Command
    if ($LASTEXITCODE) { throw 'RELEASE_HOST_FAILED' }
    return $reply
}
$store='/srv/tts-device-releases'
$remote=Invoke-ReleaseHost "set -eu; cd $store; if test -e $v.json; then sha256sum $v.json; fi"
if ($remote -and !(Test-Path -LiteralPath $manifest)) { throw "EXISTING_RELEASE_VERIFY_BEFORE_RESUMING $v" }
if (!(Test-Path -LiteralPath $manifest)) {
    if (Test-Path -LiteralPath $out) { throw "INCOMPLETE_RELEASE $out" }
    & "$PSScriptRoot/build-device-agent-release.ps1" -Version $v -OutputDirectory $out -CacheDirectory $CacheDirectory -Offline:$Offline
}
$envelope=Get-Content -LiteralPath $manifest -Raw | ConvertFrom-Json
$meta=[Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($envelope.body)) | ConvertFrom-Json
$hash=(Get-FileHash -LiteralPath $zip).Hash.ToLowerInvariant()
$signatureHash=(Get-FileHash -LiteralPath $manifest).Hash.ToLowerInvariant()
if ($meta.version -ne $v -or $meta.commit -ne $sha -or $hash -ne $meta.sha256) { throw 'WRONG_RELEASE' }
if ($remote -and $remote.Split(' ')[0] -ne $signatureHash) { throw 'VERSION_CONFLICT' }
if ((Get-FileHash -LiteralPath $exe).Hash -ne (Get-Content -LiteralPath "$exe.sha256" -Raw).Split(' ')[0]) { throw 'INSTALLER_MISMATCH' }
$old=$env:AGENT_SIGNED_MANIFEST
Push-Location "$repo/tools/device_bridge"
try {
    $env:AGENT_SIGNED_MANIFEST=$manifest
    go test -count=1 -run '^TestBuiltPackage$' ./internal/updates
    if ($LASTEXITCODE) { throw 'RELEASE_VERIFICATION_FAILED' }
} finally {
    $env:AGENT_SIGNED_MANIFEST=$old
    Pop-Location
}
if (!$remote) {
    Invoke-ReleaseGit -c http.sslBackend=schannel fetch origin master
    if ($sha -ne (Invoke-ReleaseGit rev-list --first-parent -1 "$base..origin/master" '--' @inputs)) { throw 'NEWER_CLIENT_MERGED' }
    $stage=Invoke-ReleaseHost "mktemp -d $store/.stage-XXXXXXXX"
    if ($stage -cnotmatch '^/srv/tts-device-releases/\.stage-[A-Za-z0-9]{8}$') { throw 'INVALID_STAGING_DIRECTORY' }
    scp -q -o BatchMode=yes $zip $manifest "tts-erp-prod:$stage/"
    if ($LASTEXITCODE) { throw "UPLOAD_FAILED $stage" }
    # Publish the manifest last. Hard links never overwrite an existing release.
    $zipName=Split-Path -Leaf $zip
    Invoke-ReleaseHost "set -eu; cd $stage; echo '$hash  $zipName' | sha256sum -c -; echo '$signatureHash  $v.json' | sha256sum -c -; chmod 0644 $zipName $v.json; ln $zipName ../$hash.zip || echo '$hash  ../$hash.zip' | sha256sum -c -; ln $v.json ../$v.json; unlink $zipName; unlink $v.json; cd ..; rmdir $stage"
}
Invoke-ReleaseHost "set -eu; cd $store; echo '$hash  $hash.zip' | sha256sum -c -; echo '$signatureHash  $v.json' | sha256sum -c -"
Write-Output "STAGED $v $sha $hash $exe"
Write-Output 'Continue with the ERP release and receipt checks in docs/guides/device-agent-release.md.'
