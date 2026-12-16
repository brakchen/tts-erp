#Requires -Version 5.1
param([switch]$InteractiveTest,[string]$Setup="$PSScriptRoot/../tools/device_bridge/deploy/setup.ps1")
$ErrorActionPreference='Stop'
# Load only the desktop functions. Never switch the machine's service in this test.
$ast=[Management.Automation.Language.Parser]::ParseFile((Resolve-Path $Setup).Path,[ref]$null,[ref]$null)
foreach ($name in 'Start-AgentDesktop','Start-AgentTray','Show-AgentPairing','Send-AgentPairing') {
    $fn=$ast.Find({param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name},$true)
    if (!$fn) { throw "MISSING $name" }
    . ([scriptblock]::Create($fn.Extent.Text))
}
if ($InteractiveTest) {
    $testDir=Join-Path $env:TEMP ("助手 验证-"+[guid]::NewGuid().ToString('N'))
    [IO.Directory]::CreateDirectory($testDir) | Out-Null
    $source=Join-Path $testDir 'test.cs'
    $tray=Join-Path $testDir 'tray.exe'
    $ctl=Join-Path $testDir 'agentctl.exe'
    try {
        Set-Content $source 'using System; class Test { static int Main(string[] args) {
            if(args.Length != 1) return 1;
            if(args[0]=="--background"){ System.Threading.Thread.Sleep(2200); return 0; }
            if(args[0]!="enroll") return 2;
            var line=Console.ReadLine();
            return line.Contains("TEST-DUMMY") && line.Contains("https://example.invalid") && line.Contains("confirm") ? 0 : 3;
        }}' -Encoding ascii
        & "$env:windir\Microsoft.NET\Framework64\v4.0.30319\csc.exe" /nologo /target:winexe "/out:$tray" $source
        if ($LASTEXITCODE) { throw 'CSC_FAILED' }
        Copy-Item $tray $ctl
        if (!(Start-AgentTray $testDir)) { throw 'SHELL_HANDOFF_FAILED' }
        if (!(Send-AgentPairing $testDir 'https://example.invalid' 'TEST-DUMMY')) { throw 'STDIN_FAILED' }
        $dialog=(Get-Command Show-AgentPairing).Definition
        $dialog=$dialog.Replace('$form.Activate(); $secret.Select()','
            try {
                if ($address.Text -ne "https://chen.daqiangplatform.com/tts" -or $address.ReadOnly -or $confirm.Checked -or $secret.Text) { return }
                $address.Text="https://example.invalid"
                $secret.Text="TEST-DUMMY"
                $confirm.Checked=$true
                $submit.PerformClick()
            } finally { if ($form.DialogResult -ne "OK") { $form.DialogResult="Cancel" } }
        ')
        if ((& ([scriptblock]::Create($dialog)) $testDir) -ne 'SUBMITTED') { throw 'PAIR_FORM_FAILED' }
        'OK shell, form and standard input'
    } finally {
        Start-Sleep -Milliseconds 2400
        foreach ($file in $tray,$ctl,$source) { if (Test-Path $file) { Remove-Item -LiteralPath $file } }
        [IO.Directory]::Delete($testDir)
    }
}
$script:called=0
function Show-AgentPairing($Dir) { $script:called++; return 'SKIPPED' }
function Start-AgentTray($Dir) { if ($Dir -ne 'verified') { throw 'unexpected target' }; return $true }
if ((Start-AgentDesktop verified $false) -ne 'TRAY_OK PAIRED' -or $called) { throw 'UPGRADE' }
if ((Start-AgentDesktop verified $true) -ne 'TRAY_OK SKIPPED' -or $called -ne 1) { throw 'FIRST_INSTALL' }
function Start-AgentTray($Dir) { throw 'no shell' }
function Show-AgentPairing($Dir) { return 'SUBMITTED' }
if ((Start-AgentDesktop verified $true) -ne 'TRAY_FAILED SUBMITTED') { throw 'TRAY_FAILURE' }
function Show-AgentPairing($Dir) { throw 'dialog failure' }
if ((Start-AgentDesktop verified $true) -ne 'TRAY_FAILED PAIR_FAILED') { throw 'DIALOG_FAILURE' }
'OK desktop handoff'
