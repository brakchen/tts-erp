#Requires -Version 7.2
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$OutputDirectory,
    [string]$CacheDirectory,
    [ValidatePattern('^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z]+)?$')][string]$Version,
    [switch]$InternalRelease,
    [switch]$Offline
)
$ErrorActionPreference='Stop'
$repo=(Resolve-Path "$PSScriptRoot/../..").Path
$bridge=Join-Path $repo tools/device_bridge
if (!$Version) {
    $Version=[regex]::Match((Get-Content "$bridge/internal/enroll/manager.go" -Raw),'var Version = "([0-9.]+)"').Groups[1].Value
    if (!$Version) { throw 'VERSION_MISSING' }
}
if ($InternalRelease) {
    $cert=Get-Item 'Cert:/CurrentUser/My/82CB06564E9ED24193124DE9B2C890BEA83F3FB0'
    if (!$cert.HasPrivateKey -or $cert.NotAfter -lt (Get-Date)) { throw 'SIGNER_UNAVAILABLE' }
    Add-Type -AssemblyName System.Security.Cryptography.Pkcs
}
$out=[IO.Path]::GetFullPath($OutputDirectory)
if (!$CacheDirectory) { $CacheDirectory=Join-Path $out cache }
$cache=[IO.Path]::GetFullPath($CacheDirectory)
[IO.Directory]::CreateDirectory($cache) | Out-Null
[IO.Directory]::CreateDirectory($out) | Out-Null
function Get-AgentAsset($Url,$Hash,$Name) {
    $path=Join-Path $cache $Name
    if (!(Test-Path -LiteralPath $path)) {
        if ($Offline) { throw "OFFLINE_DEPENDENCY_MISSING $Name" }
        Invoke-WebRequest -Uri $Url -OutFile $path
    }
    if ((Get-FileHash -LiteralPath $path).Hash -ne $Hash) { throw "HASH_MISMATCH $Name" }
    return $path
}
$jar=Get-AgentAsset 'https://github.com/Genymobile/scrcpy/releases/download/v3.3.3/scrcpy-server-v3.3.3' '7e70323ba7f259649dd4acce97ac4fefbae8102b2c6d91e2e7be613fd5354be0' 'scrcpy-server-v3.3.3'
$license=Get-AgentAsset 'https://raw.githubusercontent.com/Genymobile/scrcpy/v3.3.3/LICENSE' '5e6597827749877cca06765747bf29ed9205ed5021c6aec1ad42373711bcda05' 'scrcpy-LICENSE'
$hashes=@{win='89d108360a3bf2924d3bea837239edaccc22fd6ff5befd3787c4348a9fe4f09d';linux='214548146cadb2ca3508143d8a1d4be4c59de5bb837253e3ede89ed74cf450d1'}
$oldOS=$env:GOOS; $oldArch=$env:GOARCH; $oldProxy=$env:GOPROXY
$stage=Join-Path $out ("build-"+[guid]::NewGuid().ToString("N"))
Push-Location $bridge
try {
    if ($Offline) { $env:GOPROXY='off' }
    $env:GOARCH='amd64'
    foreach($os in 'win','linux') {
        if ($InternalRelease -and $os -ne 'win') { continue }
        $env:GOOS=if($os -eq 'win'){'windows'}else{'linux'}
        $suffix=if($os -eq 'win'){'.exe'}else{''}
        $file="platform-tools_r37.0.3-$os.zip"
        $zip=Get-AgentAsset "https://dl.google.com/android/repository/$file" $hashes[$os] $file
        $name="tts-device-agent-$Version-$os-x64-DEVELOPMENT"
        if ($InternalRelease) { $name="tts-device-agent-$Version-win-x64" }
        $dir=Join-Path $stage $name
        foreach($sub in 'assets','platform-tools','licenses') { [IO.Directory]::CreateDirectory("$dir/$sub") | Out-Null }
        Copy-Item -LiteralPath $jar -Destination "$dir/assets"
        Copy-Item -LiteralPath $license -Destination "$dir/licenses"
        Copy-Item -LiteralPath "$bridge/deploy/PACKAGE.md" -Destination $dir
        Copy-Item -LiteralPath "$(go env GOROOT)/LICENSE" -Destination "$dir/licenses/Go-LICENSE"
        $tools=@('NOTICE.txt','source.properties')
        $cmds=@('agent','agentctl')
        if ($os -eq 'win') {
            $cmds+='tray'
            if ($InternalRelease) { $cmds+='updater' }
            $tools+=@('adb.exe','AdbWinApi.dll','AdbWinUsbApi.dll')
            Copy-Item -LiteralPath "$PSScriptRoot/install-device-agent.ps1","$bridge/deploy/setup.ps1" -Destination $dir
        } else {
            $tools+=@('adb','lib64/libc++.so')
            Copy-Item -LiteralPath "$PSScriptRoot/install-device-agent.sh","$bridge/deploy/tts-device-agent.service","$bridge/deploy/linux.md" -Destination $dir
        }
        $archive=[IO.Compression.ZipFile]::OpenRead($zip)
        try {
            foreach($part in $tools) {
                $entry=$archive.GetEntry("platform-tools/$part")
                if (!$entry) { throw "ADB_DEPENDENCY_MISSING $part" }
                $target=Join-Path $dir $entry.FullName
                [IO.Directory]::CreateDirectory((Split-Path $target)) | Out-Null
                [IO.Compression.ZipFileExtensions]::ExtractToFile($entry,$target)
            }
        } finally { $archive.Dispose() }
        foreach($cmd in $cmds) {
            $flags=if($cmd -eq 'tray'){'-s -w -H=windowsgui'}else{'-s -w'}
            $flags+=" -X github.com/brakchen/tts-erp/tools/device_bridge/internal/enroll.Version=$Version"
            go build -trimpath -ldflags $flags -o "$dir/$cmd$suffix" "./cmd/$cmd"
            if ($LASTEXITCODE) { throw "BUILD_FAILED $cmd" }
        }
        $deps=go list -deps -f '{{if .Module}}{{if not .Module.Main}}{{.Module.Path}}|{{.Module.Dir}}{{end}}{{end}}' ./cmd/... | Sort-Object -Unique
        if ($LASTEXITCODE) { throw 'LICENSE_SCAN_FAILED' }
        if ($os -eq 'win' -and !($deps -match '^github.com/rodrigocfd/windigo\|')) { throw 'NATIVE_GUI_MISSING' }
        foreach($dep in $deps) {
            if (!$dep) { continue }
            $mod,$path=$dep.Split('|')
            $notice=Get-ChildItem -LiteralPath $path -File -Filter 'LICENSE*' | Select-Object -First 1
            if (!$notice) { throw "LICENSE_MISSING $mod" }
            Copy-Item -LiteralPath $notice.FullName -Destination "$dir/licenses/$($mod.Replace('/','_')).txt"
        }
        [IO.File]::WriteAllText("$dir/VERSION","$Version`n")
        if ($InternalRelease) {
            foreach ($file in 'agent.exe','tray.exe','agentctl.exe','updater.exe','setup.ps1','install-device-agent.ps1') {
                $sig=Set-AuthenticodeSignature -LiteralPath "$dir/$file" -Certificate $cert -HashAlgorithm SHA256
                if ($sig.SignerCertificate.Thumbprint -ne $cert.Thumbprint) { throw "SIGN_FAILED $file" }
            }
        } else { [IO.File]::WriteAllText("$dir/DEVELOPMENT","UNSIGNED - INTERNAL TEST ONLY`n") }
        $lines=Get-ChildItem -LiteralPath $dir -Recurse -File | Sort-Object FullName | ForEach-Object {
            $relative=[IO.Path]::GetRelativePath($dir,$_.FullName).Replace('\','/')
            (Get-FileHash -LiteralPath $_.FullName).Hash.ToLowerInvariant()+"  "+$relative
        }
        [IO.File]::WriteAllText("$dir/SHA256SUMS",($lines -join "`n")+"`n")
        if ($InternalRelease) {
            $cms=[Security.Cryptography.Pkcs.SignedCms]::new([Security.Cryptography.Pkcs.ContentInfo]::new([IO.File]::ReadAllBytes("$dir/SHA256SUMS")),$true)
            $cms.ComputeSignature([Security.Cryptography.Pkcs.CmsSigner]::new($cert))
            [IO.File]::WriteAllBytes("$dir/SHA256SUMS.p7s",$cms.Encode())
            & powershell.exe -NoProfile -File "$dir/setup.ps1" -Mode DryRun -TrustedThumbprint $cert.Thumbprint
            if ($LASTEXITCODE) { throw 'SIGNATURE_CHECK_FAILED' }
        }
        $target="$out/$name.zip"
        if (Test-Path -LiteralPath $target) { throw "OUTPUT_EXISTS $target" }
        [IO.Compression.ZipFile]::CreateFromDirectory($dir,$target)
        $digest=(Get-FileHash -LiteralPath $target).Hash.ToLowerInvariant()
        [IO.File]::WriteAllText("$target.sha256","$digest  $name.zip`n")
        Write-Output "$digest  $target"
    }
} finally {
    Pop-Location
    $env:GOOS=$oldOS; $env:GOARCH=$oldArch; $env:GOPROXY=$oldProxy
}
