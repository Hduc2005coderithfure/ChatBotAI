@echo off
chcp 65001 >nul
title Sieu Thi DT - Chatbot AI & Admin Server (Port 8000)
cd /d d:\ChatBotAI_Management

echo ============================================================================
echo   KHOI DONG HE THONG CHATBOT AI SIEU THI DT (CHONG TREO CONSOLE WINDOWS)
echo ============================================================================
echo.
echo [1/2] Dang giai phong moi tien trinh cu dang chiem cong 8000...
powershell -NoProfile -Command "Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique | ForEach-Object { taskkill /F /T /PID $_ 2>$null }"

echo [2/2] Dang khoi dong may chu FastAPI (tu dong mo Web Chat & Admin khi san sang)...
echo.

"d:\ChatBotAI_Management\.venv\Scripts\python.exe" "d:\ChatBotAI_Management\scripts\run_server.py" --host 127.0.0.1 --port 8000 --open-browser
pause
