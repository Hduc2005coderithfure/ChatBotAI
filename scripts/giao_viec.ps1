<#
.SYNOPSIS
  Giao một việc cho agent Codex hoặc Gemini, chạy trên nhánh + thư mục (git worktree) riêng.

.EXAMPLE
  .\scripts\giao_viec.ps1 -Agent gemini -Ten ra-soat-cau-dai -Viec "Doc app/curated_answers.py, liet ke cac cau tra loi dai hon 60 tu. Khong sua file."
  .\scripts\giao_viec.ps1 -Agent codex  -Ten sua-loi-x -Viec "Sua loi X trong app/catalog_lookup.py, chay python -m pytest -q"

  Ket qua nam o thu muc ..\agent_worktrees\<agent>-<ten>, nhanh agent/<agent>-<ten>.
  Script KHONG push va KHONG tao PR; nguoi quan ly (Claude) review truoc.
#>
param(
  [Parameter(Mandatory = $true)][ValidateSet('codex', 'gemini')][string]$Agent,
  [Parameter(Mandatory = $true)][string]$Ten,
  [Parameter(Mandatory = $true)][string]$Viec
)

$ErrorActionPreference = 'Stop'
$repo = (git rev-parse --show-toplevel).Trim()
$nhanh = "agent/$Agent-$Ten"
$thuMuc = Join-Path (Split-Path $repo -Parent) "agent_worktrees\$Agent-$Ten"

if (-not (Get-Command $Agent -ErrorAction SilentlyContinue)) {
  throw "Chua cai '$Agent'. Xem huong dan cai dat (npm i -g ...)."
}

git -C $repo fetch origin main | Out-Null
if (-not (Test-Path $thuMuc)) {
  git -C $repo worktree add -b $nhanh $thuMuc origin/main | Out-Null
}
Write-Host "Agent: $Agent | Nhanh: $nhanh | Thu muc: $thuMuc"

# PowerShell 5.1 lam vo dau ngoac kep khi truyen cho chuong trinh ngoai: doi sang ngoac don.
$Viec = $Viec -replace '"', "'"

$loiNhac = "Doc AGENTS.md truoc. $Viec`nKhi xong: chay python -m pytest -q, tom tat ngan bang tieng Viet: file da doi, ket qua test. Khong push, khong sua .env."

Push-Location $thuMuc
try {
  if ($Agent -eq 'codex') {
    # Codex 0.178 bo co --full-auto; dung sandbox ghi trong thu muc lam viec.
    codex exec --sandbox workspace-write $loiNhac
  } else {
    gemini --approval-mode auto_edit -p $loiNhac
  }
} finally {
  Pop-Location
}

Write-Host "`nXong. Xem thay doi:  git -C `"$thuMuc`" status ; git -C `"$thuMuc`" diff"
Write-Host "Don dep khi xong:    git worktree remove `"$thuMuc`""
