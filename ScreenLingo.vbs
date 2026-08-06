Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
appDir = fso.GetParentFolderName(WScript.ScriptFullName)
shell.CurrentDirectory = appDir
pythonwPath = appDir & "\.venv\Scripts\pythonw.exe"
If fso.FileExists(pythonwPath) Then
    command = """" & pythonwPath & """ """ & appDir & "\main.py"""
Else
    command = "pythonw.exe """ & appDir & "\main.py"""
End If
shell.Run command, 0, False
