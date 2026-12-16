#Requires -Version 7.2
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Package,
    [Parameter(Mandatory)][ValidatePattern('^[0-9a-fA-F]{64}$')][string]$ExpectedSHA256,
    [Parameter(Mandatory)][string]$OutputDirectory,
    [switch]$InternalRelease,
    [switch]$DryRun
)
$ErrorActionPreference='Stop'
$zip=(Resolve-Path -LiteralPath $Package).Path
$hash=(Get-FileHash -LiteralPath $zip).Hash
if ($hash -ne $ExpectedSHA256) { throw 'PACKAGE_HASH_MISMATCH' }
$archive=[IO.Compression.ZipFile]::OpenRead($zip)
try {
    $marker=if ($InternalRelease) {'SHA256SUMS.p7s'} else {'DEVELOPMENT'}
    if ($InternalRelease -and ($archive.GetEntry('DEVELOPMENT') -or !$archive.GetEntry('updater.exe'))) { throw 'INVALID_RELEASE' }
    foreach ($item in $marker,'VERSION','setup.ps1','SHA256SUMS','agent.exe','tray.exe','agentctl.exe') {
        if (!$archive.GetEntry($item)) { throw "MISSING $item" }
    }
    $reader=[IO.StreamReader]::new($archive.GetEntry('VERSION').Open())
    try { $version=$reader.ReadToEnd().Trim() } finally { $reader.Dispose() }
    if ($version -notmatch '^\d+\.\d+\.\d+$') { throw 'INVALID_VERSION' }
} finally { $archive.Dispose() }
$out=[IO.Path]::GetFullPath($OutputDirectory)
$exe=Join-Path $out "TTS-Device-Agent-$version-Windows-x64-TEST-Setup.exe"
if ($InternalRelease) {
    $cert=Get-Item 'Cert:/CurrentUser/My/82CB06564E9ED24193124DE9B2C890BEA83F3FB0'
    $exe=Join-Path $out "TTS-Device-Agent-$version-Windows-x64-Setup.exe"
}
if (Test-Path -LiteralPath $exe) { throw 'OUTPUT_EXISTS' }
$csc="$env:windir/Microsoft.NET/Framework64/v4.0.30319/csc.exe"
if (!(Test-Path -LiteralPath $csc)) { throw 'CSC_MISSING' }
if ($DryRun) { Write-Output "Ready: $exe"; return }
[IO.Directory]::CreateDirectory($out) | Out-Null
$src=Join-Path $out ("setup-"+[guid]::NewGuid().ToString("N")+".cs")
try {
    $template=Get-Content -LiteralPath "$PSScriptRoot/../../tools/device_bridge/deploy/SetupTest.cs" -Raw
    if ($InternalRelease) {
        $template=$template.Replace('DEVELOPMENT','SHA256SUMS.p7s').Replace('需要内部测试包','需要签名包').Replace('未签名内部测试版，请核对来源和摘要后仅在测试机使用。','空闲时自动更新，保留已连接的 ERP 和本机设置。').Replace('内部测试','内部').Replace(' TEST','').Replace('-AllowDevelopment',"-TrustedThumbprint $($cert.Thumbprint)").Replace('--allow-development','--internal')
        if ($template.Contains('AllowDevelopment')) { throw 'INVALID_TEMPLATE' }
    }
    $policy=if ($InternalRelease) { '-ExecutionPolicy RemoteSigned ' } else { '' }
    $template=$template.Replace('@POLICY@',$policy)
    [IO.File]::WriteAllText($src,$template.Replace('@HASH@',$hash).Replace('@VERSION@',$version),[Text.UTF8Encoding]::new($true))
    & $csc /nologo /target:winexe /platform:x64 /optimize+ /r:System.IO.Compression.dll /r:System.Windows.Forms.dll /r:System.Drawing.dll "/resource:$zip,agent.zip" "/out:$exe" $src
    if ($LASTEXITCODE) { throw "CSC_FAILED $LASTEXITCODE" }
} finally { if (Test-Path -LiteralPath $src) { Remove-Item -LiteralPath $src } }
if ($InternalRelease) {
    $sig=Set-AuthenticodeSignature -LiteralPath $exe -Certificate $cert -HashAlgorithm SHA256
    if ($sig.SignerCertificate.Thumbprint -ne $cert.Thumbprint) { throw 'SIGN_FAILED' }
}
$digest=(Get-FileHash -LiteralPath $exe).Hash.ToLowerInvariant()
[IO.File]::WriteAllText("$exe.sha256","$digest  $([IO.Path]::GetFileName($exe))`n")
Write-Output "$digest  $exe"
