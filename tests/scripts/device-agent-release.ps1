#Requires -Version 7.2
# Exercise first-parent versioning in a disposable history. No signer, network or ERP.
$ErrorActionPreference='Stop'
$source=Get-Content "$PSScriptRoot/../../scripts/envsetup/stage-device-agent-release.ps1" -Raw
$fixture=Join-Path ([IO.Path]::GetTempPath()) ('tts-release-test-'+[guid]::NewGuid().ToString('N'))
$script=Join-Path $fixture 'scripts/envsetup/stage-device-agent-release.ps1'
function Invoke-FixtureGit {
    git -C $fixture -c user.name=TEST_release -c user.email=test@example.invalid -c commit.gpgSign=false @args
    if ($LASTEXITCODE) { throw "git failed: $args" }
}
function Add-FixtureChange([string]$Path) {
    $file=Join-Path $fixture $Path
    [IO.Directory]::CreateDirectory((Split-Path $file)) | Out-Null
    Add-Content -LiteralPath $file -Value 'test'
    Invoke-FixtureGit add '--' $Path
    Invoke-FixtureGit commit -qm test
}
function Assert-Plan([string]$Expected) {
    $line=& $script -DryRun
    if ($line -notlike $Expected) { throw "Expected $Expected, got $line" }
    Write-Output $line
}
[IO.Directory]::CreateDirectory((Split-Path $script)) | Out-Null
try {
    Invoke-FixtureGit init -q -b master
    Add-FixtureChange 'docs/baseline.md'
    $base=Invoke-FixtureGit rev-parse HEAD
    $source.Replace('742c02ab94f5a1e432f499443a14edb7bb45fd75',$base) | Set-Content -LiteralPath $script
    Assert-Plan 'SKIP *'
    Add-FixtureChange 'scripts/envsetup/build-device-agent-release.ps1'
    Add-FixtureChange 'tools/device_bridge/internal/agent/update_test.go'
    Add-FixtureChange 'tools/device_bridge/internal/agent/lock_linux.go'
    Add-FixtureChange 'tools/device_bridge/internal/README.md'
    Add-FixtureChange 'tts_erp_v2/device_agents/updates.py'
    Assert-Plan 'SKIP *'
    Invoke-FixtureGit switch -qc feature
    Add-FixtureChange 'tools/device_bridge/internal/agent/update.go'
    Add-FixtureChange 'tools/device_bridge/cmd/tray/main_windows.go'
    Invoke-FixtureGit switch -q master
    Invoke-FixtureGit merge --no-ff -qm signed feature
    Assert-Plan 'PLAN * -> 2.0.20 -> *'
    Assert-Plan 'PLAN * -> 2.0.20 -> *'
    Add-FixtureChange 'AGENTS.md'
    Assert-Plan 'SKIP *'
    Add-FixtureChange 'tools/device_bridge/deploy/setup.ps1'
    Assert-Plan 'PLAN * -> 2.0.21 -> *'
} finally {
    $resolved=(Resolve-Path -LiteralPath $fixture).Path
    if ($resolved -eq [IO.Path]::GetFullPath($fixture) -and (Split-Path $resolved -Leaf) -match '^tts-release-test-[a-f0-9]{32}$') {
        Remove-Item -LiteralPath $resolved -Recurse -Force
    }
}
