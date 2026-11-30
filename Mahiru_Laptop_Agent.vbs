Set WshShell = CreateObject("WScript.Shell")

' SATU-SATUNYA entry point: backend 8000.
' main.py otomatis menyalakan WhatsApp Bridge (8001) dan Laptop Agent RVC (8002)
' kalau port-nya belum listening (lihat ensure_services_running di backend/main.py).
' JANGAN start agent_server.py / node server.js manual di sini - bikin proses dobel,
' rebutan port 8001/8002 dan VRAM GPU.
WshShell.CurrentDirectory = "C:\Users\User\Documents\Projects\To do list and reminder\new app(mahiru)\backend"

On Error Resume Next
WshShell.Run """C:\Users\User\AppData\Local\hermes\hermes-agent\venv\Scripts\pythonw.exe"" ""C:\Users\User\Documents\Projects\To do list and reminder\new app(mahiru)\backend\main.py"" --no-browser", 0, False
If Err.Number <> 0 Then
    ' Fallback kalau venv Hermes tidak ada
    WshShell.Run """pythonw.exe"" ""C:\Users\User\Documents\Projects\To do list and reminder\new app(mahiru)\backend\main.py"" --no-browser", 0, False
End If
