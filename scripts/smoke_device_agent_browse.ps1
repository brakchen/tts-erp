#Requires -Version 5.1
param([Parameter(Mandatory)][string]$Installer)
$ErrorActionPreference='Stop'
if ((Get-FileHash -LiteralPath $Installer).Hash -ne ((Get-Content "$Installer.sha256" -Raw) -split '  ')[0]) { throw 'HASH' }
Add-Type -AssemblyName System.Windows.Forms
Add-Type -TypeDefinition '
using System;
using System.Runtime.InteropServices;
public static class PickerProbe {
    [DllImport("user32.dll")] public static extern IntPtr GetLastActivePopup(IntPtr hwnd);
    [DllImport("user32.dll")] public static extern IntPtr GetWindow(IntPtr hwnd, int flag);
    [DllImport("user32.dll")] public static extern bool PostMessage(IntPtr h, uint m, IntPtr w, IntPtr l);
}'
$entry=[Reflection.Assembly]::LoadFile($Installer).EntryPoint
$target='D:\应用 测试\TtsDeviceAgent'
$arguments=[string[]]@('--directory',[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($target)))
$timer=[Windows.Forms.Timer]::new()
$timer.Interval=400
$script:result='NOT_RUN'
$timer.Add_Tick({
    $form=[Windows.Forms.Application]::OpenForms[0]
    if (!$form) { return }
    if ($script:result -eq 'BROWSING') {
        $popup=[PickerProbe]::GetLastActivePopup($form.Handle)
        if ($popup -ne $form.Handle -and [PickerProbe]::GetWindow($popup,4) -eq $form.Handle) {
            $timer.Stop()
            $script:result='OK'
            [void][PickerProbe]::PostMessage($popup,16,[IntPtr]::Zero,[IntPtr]::Zero)
        }
        return
    }
    $browse=$form.Controls | Where-Object Text -eq '浏览…'
    $location=$form.Controls | Where-Object { $_ -is [Windows.Forms.TextBox] }
    $move=$form.Controls | Where-Object Text -eq '迁移并更新'
    $remove=$form.Controls | Where-Object Text -eq '卸载'
    if (!$browse.Enabled -or $location.Text -ne $target -or !$move -or $remove.Enabled) {
        $script:result='BAD_CONTROLS'
    } else {
        $script:result='BROWSING'
        $browse.PerformClick()
    }
    $timer.Stop()
    $form.Close()
})
$timer.Start()
$null=$entry.Invoke($null,(,$arguments))
if ($script:result -ne 'OK') { throw $script:result }
'OK browse dialog and relocation controls'
