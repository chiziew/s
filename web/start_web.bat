@echo off
REM Start script for web panel on Windows
cd /d "%~dp0"

REM Load environment
if exist .env (
    for /f "usebackq delims=" %%A in (".env") do (
        set "%%A"
    )
)

REM Install/update dependencies
pip install -r requirements.txt

REM Start the web panel
uvicorn app:app --host 0.0.0.0 --port 8080 --workers 1