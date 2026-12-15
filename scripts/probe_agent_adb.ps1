# Requires PowerShell 7 on a Windows lab host. No adb server lifecycle commands.
param([switch]$Check,[switch]$DryRun,[ValidateRange(1,65535)][int]$Port=5037,
    [ValidateSet('missing','occupied','unauthorized','empty','pair')][string]$Fixture)
$ErrorActionPreference='Stop'
$report=[ordered]@{Account=[Environment]::UserName; Port=$Port; Owner=$null; Simulation=[bool]$Fixture; Status='empty'; Authorized=0}
if ($DryRun) { $report.Status='dry-run'; return [pscustomobject]$report }
if ($Fixture) {
    $installed=$Fixture -ne 'missing'
    $processName=if ($Fixture -eq 'occupied') {'other'} else {'adb'}
    $rows=switch ($Fixture) {
        unauthorized {"TESTPHONE01`tunauthorized"}
        pair {"TESTPHONE01`tdevice";"TESTPHONE02`tdevice"}
    }
} else {
    $installed=Get-Command adb.exe -ErrorAction SilentlyContinue
    $listener=Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
        Where-Object LocalAddress -in '127.0.0.1','0.0.0.0' | Select-Object -First 1
    if ($listener) {
        $server=Get-Process -Id $listener.OwningProcess
        $processName=$server.ProcessName
        $report.Owner=(Get-Process -Id $server.Id -IncludeUserName -ErrorAction SilentlyContinue).UserName
    } else { $processName=$null }
}
if (!$installed) { $report.Status='missing' }
elseif (!$processName) { $report.Status='no-listener' }
elseif ($processName -ne 'adb') { $report.Status='occupied' }
else {
    if (!$Fixture) {
        $client=[Net.Sockets.TcpClient]::new()
        try {
            $client.ReceiveTimeout=2000
            $client.Connect('127.0.0.1',$Port)
            $stream=$client.GetStream()
            function Read-FrameBytes([int]$Count) {
                $buf=[byte[]]::new($Count)
                $stream.ReadExactly($buf,0,$Count)
                [Text.Encoding]::ASCII.GetString($buf)
            }
            $stream.Write([Text.Encoding]::ASCII.GetBytes('000chost:devices'),0,16)
            if ((Read-FrameBytes 4) -ne 'OKAY') { throw 'ADB rejected query' }
            $rows=(Read-FrameBytes ([Convert]::ToInt32((Read-FrameBytes 4),16))) -split "\n"
        } finally { $client.Dispose() }
    }
    $report.Authorized=@(@($rows) -match '\sdevice$' | Where-Object { $_ -is [string] }).Count
    if ($rows -match '\sunauthorized$') { $report.Status='unauthorized' }
    elseif ($report.Authorized -ge 2) { $report.Status='pair' }
    elseif ($rows -match '\S') { $report.Status='incomplete' }
}
[pscustomobject]$report

