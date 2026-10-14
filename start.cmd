@echo off
cd /d "%~dp0"
echo Starting OpsAgent MCP Trace Dashboard on http://127.0.0.1:8004 ...
.venv\Scripts\uvicorn.exe ops_agent.api:app --host 127.0.0.1 --port 8004
