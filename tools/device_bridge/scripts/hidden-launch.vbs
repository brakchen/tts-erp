' Launch a console command with no visible window and propagate its exit code.
'
' Task Scheduler starts console programs (node.exe, frpc.exe) in the user's
' interactive session, so a terminal window appears on every logon. Wrapping the
' command here runs it with window style 0 (hidden) and waits for it, which keeps
' the scheduled task "running" and lets Task Scheduler restart it on failure.
'
' Usage:
'   wscript.exe //B hidden-launch.vbs "<exe>" "<arg1>" "<arg2>" ...
'
Option Explicit

Dim shell, command, index, exitCode
Set shell = CreateObject("WScript.Shell")

command = ""
For index = 0 To WScript.Arguments.Count - 1
    command = command & Quote(WScript.Arguments(index)) & " "
Next

If Len(command) = 0 Then
    WScript.Quit 2
End If

exitCode = shell.Run(command, 0, True)
WScript.Quit exitCode

Function Quote(value)
    Quote = """" & Replace(value, """", """""") & """"
End Function
