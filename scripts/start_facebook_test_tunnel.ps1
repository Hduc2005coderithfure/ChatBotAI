# ==============================================================================
# KỊCH BẢN MỞ ĐƯỜNG HẦM HTTPS CÔNG KHAI MIỄN PHÍ CHO N8N TEST FANPAGE FACEBOOK
# Chạy trong PowerShell tại thư mục d:\ChatBotAI_Management:
#     powershell -ExecutionPolicy Bypass -File .\scripts\start_facebook_test_tunnel.ps1
# ==============================================================================

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

Write-Host "==================================================================" -ForegroundColor Cyan
Write-Host "  KHỞI TẠO ĐƯỜNG HẦM HTTPS TEST CHATBOT FANPAGE FACEBOOK (N8N)" -ForegroundColor Cyan
Write-Host "==================================================================" -ForegroundColor Cyan

# 1. Đồng bộ 44 sản phẩm & 13 chính sách mới nhất từ CSV vào PostgreSQL
if (Test-Path ".\.venv\Scripts\python.exe") {
    Write-Host "[1/3] Đồng bộ dữ liệu sản phẩm & chính sách vào PostgreSQL..." -ForegroundColor Yellow
    .\.venv\Scripts\python.exe .\scripts\seed_postgres_catalog.py
}

# 2. Kiểm tra công cụ tạo đường hầm HTTPS miễn phí (Cloudflare Quick Tunnel - không cần tạo tài khoản)
$cfCmd = Get-Command cloudflared -ErrorAction SilentlyContinue
$localCf = Join-Path $PSScriptRoot "..\data\bin\cloudflared.exe"

if (-not $cfCmd -and -not (Test-Path $localCf)) {
    Write-Host "[2/3] Chưa thấy cloudflared trên máy. Đang tải bản cloudflared chính thức (miễn phí, không cần đăng ký tài khoản)..." -ForegroundColor Yellow
    $binDir = Split-Path -Parent $localCf
    New-Item -ItemType Directory -Force -Path $binDir | Out-Null
    $downloadUrl = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"
    Invoke-WebRequest -UseBasicParsing -Uri $downloadUrl -OutFile $localCf
    Write-Host "      -> Đã tải xong cloudflared tại: $localCf" -ForegroundColor Green
}

$cfExe = if ($cfCmd) { $cfCmd.Source } else { (Resolve-Path $localCf).Path }

Write-Host ""
Write-Host "[3/3] Đang mở cổng HTTPS công khai nối tới n8n (http://127.0.0.1:5678)..." -ForegroundColor Yellow
Write-Host "------------------------------------------------------------------" -ForegroundColor Green
Write-Host "Khi dòng chữ màu trắng hiện ra đường link có dạng:" -ForegroundColor Green
Write-Host "   https://<ten-ngau-nhien>.trycloudflare.com" -ForegroundColor White
Write-Host ""
Write-Host "Hãy copy đường link đó và ghép thêm đuôi '/webhook/facebook-messenger':" -ForegroundColor Green
Write-Host "   Callback URL : https://<ten-ngau-nhien>.trycloudflare.com/webhook/facebook-messenger" -ForegroundColor Cyan
Write-Host "   Verify Token : sieu_thi_dt_fb_verify_2026" -ForegroundColor Cyan
Write-Host "------------------------------------------------------------------" -ForegroundColor Green
Write-Host "(Giữ nguyên cửa sổ này mở trong suốt lúc nhắn tin test trên Fanpage Facebook. Bấm Ctrl+C để tắt)" -ForegroundColor DarkGray
Write-Host ""

& $cfExe tunnel --url http://127.0.0.1:5678
