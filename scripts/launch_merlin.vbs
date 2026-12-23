' Silent background launcher for MerlinDesk (no black console window).
' Ensures WorkingDirectory is always the repository root so .env and data/ resolve correctly.
Option Explicit

Dim fso, shell, scriptDir, repoRoot, pythonw, cmd
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
repoRoot = fso.GetParentFolderName(scriptDir)
pythonw = repoRoot & "\.venv\Scripts\pythonw.exe"

If Not fso.FileExists(pythonw) Then
    MsgBox "Virtual environment tidak ditemukan: " & pythonw, vbExclamation, "MerlinDesk"
    WScript.Quit 1
End If

shell.CurrentDirectory = repoRoot
cmd = """" & pythonw & """ -m src.main"
shell.Run cmd, 0, False
