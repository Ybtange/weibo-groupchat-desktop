' Zero-console launcher for the Qt/WebEngine view (path B, P3 portable launcher).
' Single desktop entry: web_app.py.
' No absolute interpreter path: FindPythonW probes .venv, PATH and common installs.
Option Explicit

Dim sh, fso, here, py, app, code
Set sh = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

here = fso.GetParentFolderName(WScript.ScriptFullName)
py = FindPythonW()
app = fso.BuildPath(here, "web_app.py")

If py = "" Then
    MsgBox "pythonw.exe not found." & vbCrLf & vbCrLf & _
           "Install Python 3.10+ (or create .venv in this folder), then run:" & vbCrLf & _
           "python -m pip install -r requirements.txt -r requirements-web.txt", _
           16, "Weibo chat client (web view)"
    WScript.Quit 1
End If
If Not fso.FileExists(app) Then
    MsgBox "web_app.py not found:" & vbCrLf & app, 16, "Weibo chat client (web view)"
    WScript.Quit 1
End If

sh.CurrentDirectory = here
' 1 = SW_SHOWNORMAL. Do NOT use 0 (SW_HIDE): WScript.Shell passes it as
' STARTUPINFO.wShowWindow, which hides the first Qt window while pythonw
' itself has no console. The process then stays alive holding the mutex with
' an invisible window ("client already running" on the next double-click).
code = sh.Run(Q(py) & " " & Q(app), 1, True)
If code <> 0 Then
    MsgBox "Web view exited with code " & code & "." & vbCrLf & vbCrLf & _
           "For diagnostics run: python.exe web_app.py in the project folder.", _
           16, "Weibo chat client (web view)"
    WScript.Quit code
End If

Function Q(s)
    Q = Chr(34) & s & Chr(34)
End Function

' Probe order: project .venv -> PATH -> %LOCALAPPDATA%\Programs\Python\Python* .
' An interpreter whose Lib\site-packages\PySide6 exists wins, so the Qt view
' never silently starts with a Python that lacks requirements-web.txt.
Function FindPythonW()
    Dim cands, dirs, i, d, base, folder, raw, p, sp, vp
    cands = ""
    cands = cands & fso.BuildPath(here, ".venv\Scripts\pythonw.exe") & vbCrLf
    dirs = Split(sh.ExpandEnvironmentStrings("%PATH%"), ";")
    For i = 0 To UBound(dirs)
        d = Trim(dirs(i))
        If Len(d) > 0 Then cands = cands & fso.BuildPath(d, "pythonw.exe") & vbCrLf
    Next
    base = sh.ExpandEnvironmentStrings("%LOCALAPPDATA%") & "\Programs\Python"
    If fso.FolderExists(base) Then
        For Each folder In fso.GetFolder(base).SubFolders
            cands = cands & fso.BuildPath(folder.Path, "pythonw.exe") & vbCrLf
        Next
    End If
    raw = Split(cands, vbCrLf)
    For i = 0 To UBound(raw)
        p = raw(i)
        If Len(p) > 0 And fso.FileExists(p) Then
            sp = fso.BuildPath(fso.GetParentFolderName(p), "Lib\site-packages\PySide6\__init__.py")
            vp = fso.BuildPath(fso.GetParentFolderName(fso.GetParentFolderName(p)), "Lib\site-packages\PySide6\__init__.py")
            If fso.FileExists(sp) Or fso.FileExists(vp) Then
                FindPythonW = p
                Exit Function
            End If
        End If
    Next
    For i = 0 To UBound(raw)
        p = raw(i)
        If Len(p) > 0 And fso.FileExists(p) Then
            FindPythonW = p
            Exit Function
        End If
    Next
    FindPythonW = ""
End Function
