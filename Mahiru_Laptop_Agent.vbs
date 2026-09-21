Set WshShell = CreateObject("WScript.Shell")

' 1. Start Laptop Agent (RVC GPU RTX 3050 & Remote Control) on port 8002
WshShell.CurrentDirectory = "C:\Users\User\Documents\Projects\To do list and reminder\new app(mahiru)\laptop_agent"
WshShell.Run """C:\Users\User\Documents\Projects\To do list and reminder\new app(mahiru)\rvc_env\Scripts\pythonw.exe"" ""C:\Users\User\Documents\Projects\To do list and reminder\new app(mahiru)\laptop_agent\agent_server.py""", 0, False

' 2. Start Mahiru Backend on port 8000
WshShell.CurrentDirectory = "C:\Users\User\Documents\Projects\To do list and reminder\new app(mahiru)\backend"
WshShell.Run """C:\Users\User\AppData\Local\hermes\hermes-agent\venv\Scripts\pythonw.exe"" ""C:\Users\User\Documents\Projects\To do list and reminder\new app(mahiru)\backend\main.py"" --no-browser", 0, False

' 3. Start WhatsApp Bridge on port 8001
WshShell.CurrentDirectory = "C:\Users\User\Documents\Projects\To do list and reminder\new app(mahiru)\wa_bridge"
WshShell.Run "cmd.exe /c node server.js", 0, False
