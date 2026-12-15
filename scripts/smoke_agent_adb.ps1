foreach ($case in 'missing','occupied','unauthorized','empty','pair') {
    $result = & "$PSScriptRoot/probe_agent_adb.ps1" -Fixture $case
    if ($result.Status -ne $case) { throw $case }
}
