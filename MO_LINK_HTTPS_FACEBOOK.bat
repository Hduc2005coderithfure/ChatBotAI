@echo off
chcp 65001 >nul
title Cloudflare HTTPS Tunnel - Chatbot AI Sieu Thi DT (Port 8000)
echo ============================================================================
echo   MO DUONG LINK HTTPS CONG KHAI CHO FANPAGE FACEBOOK MESSENGER (CONG 8000)
echo ============================================================================
echo   1. Giu cua so nay luon mo trong luc test Fanpage Facebook.
echo   2. Copy duong link https://....trycloudflare.com hien ra ben duoi:
echo      - Dan vao PUBLIC_BASE_URL=... trong file .env
echo      - Neu dung AhaChat (cho khach la): https://....trycloudflare.com/api/v1/webhooks/ahachat
echo      - Neu dung Meta Webhook truc tiep: https://....trycloudflare.com/api/v1/webhooks/facebook
echo ============================================================================
echo.
"%~dp0tools\cloudflared.exe" tunnel --no-autoupdate --url http://127.0.0.1:8000
pause
