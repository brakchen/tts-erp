#Requires -Version 7.2
[CmdletBinding()]
param([Parameter(Mandatory)][string]$OutputDirectory,[string]$CacheDirectory,[switch]$Offline,[switch]$DryRun,
    [ValidatePattern('^(0|[1-9][0-9]{0,3})(\.(0|[1-9][0-9]{0,3})){2}$')][string]$Version)
$ErrorActionPreference='Stop'
$out=[IO.Path]::GetFullPath($OutputDirectory)
$cert=Get-Item 'Cert:/CurrentUser/My/82CB06564E9ED24193124DE9B2C890BEA83F3FB0'
$pin=(Get-Content "$PSScriptRoot/../../tools/device_bridge/internal/updates/publisher.b64" -Raw).Trim()
if ([Convert]::ToBase64String($cert.RawData) -ne $pin) {throw 'PUBLISHER_MISMATCH'}
if ($DryRun) { Write-Output "Ready: $out"; return }
$overrides=@{}
if ($Version) { $overrides.Version=$Version }
& "$PSScriptRoot/build-device-agent-package.ps1" -InternalRelease @overrides -Offline:$Offline -CacheDirectory $CacheDirectory -OutputDirectory $out
$files=@(Get-ChildItem -LiteralPath $out -Filter 'tts-device-agent-*-win-x64.zip')
if ($files.Count -ne 1) {throw 'USE_EMPTY_OUTPUT_DIRECTORY'}
$zip=$files[0]
$built=$zip.Name.Split('-')[3]
if ($Version -and $Version -ne $built) { throw 'VERSION_MISMATCH' }
$version=$built
$v=[version]$version
$hash=(Get-FileHash -LiteralPath $zip.FullName).Hash.ToLowerInvariant()
& "$PSScriptRoot/build-device-agent-test-exe.ps1" -Package $zip.FullName -ExpectedSHA256 $hash -OutputDirectory $out -InternalRelease
$exe=Join-Path $out "TTS-Device-Agent-$version-Windows-x64-Setup.exe"
# Exercise the actual EXE with inherited Restricted policy without changing the signing host.
$info=[Diagnostics.ProcessStartInfo]::new($exe,'--check --internal')
$info.UseShellExecute=$false
$info.CreateNoWindow=$true
$info.Environment['PSExecutionPolicyPreference']='Restricted'
$check=[Diagnostics.Process]::Start($info)
try {
    $check.WaitForExit()
    if ($check.ExitCode) {throw 'INSTALLER_CHECK_FAILED_RESTRICTED'}
} finally { $check.Dispose() }
$issued=[DateTimeOffset]::UtcNow
$meta=[ordered]@{
    product='TtsDeviceAgent';platform='windows-amd64';channel='stable';protocol=1
    version=$version;sequence=([long]$v.Major*100000000+$v.Minor*10000+$v.Build)
    size=$zip.Length;sha256=$hash;issued=$issued.ToUnixTimeSeconds();expires=$issued.AddYears(1).ToUnixTimeSeconds()
}
$commit=git -C "$PSScriptRoot/../.." rev-parse HEAD
if ($LASTEXITCODE -or $commit -notmatch '^[0-9a-f]{40}$') { throw 'SOURCE_COMMIT_REQUIRED' }
$meta.commit=$commit
$raw=[Text.Encoding]::UTF8.GetBytes(($meta|ConvertTo-Json -Compress))
$key=[Security.Cryptography.X509Certificates.RSACertificateExtensions]::GetRSAPrivateKey($cert)
try {
    $signature=$key.SignData($raw,[Security.Cryptography.HashAlgorithmName]::SHA256,[Security.Cryptography.RSASignaturePadding]::Pkcs1)
} finally { $key.Dispose() }
@{body=[Convert]::ToBase64String($raw);signature=[Convert]::ToBase64String($signature)}|ConvertTo-Json -Compress|Set-Content "$out/$version.json" -Encoding utf8NoBOM
