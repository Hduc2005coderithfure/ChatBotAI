# ==============================================================================
# TỔNG HỢP & TỐI ƯU HÓA KHO HÌNH ẢNH WEB CHO CHATBOT SIÊU THỊ DT (D&T GROUP)
# Nén chuẩn Web (tối đa 960px, JPEG 82%) từ cả 4 nguồn dữ liệu gốc:
#   1. D:\datachinh
#   2. D:\Quy trình sx Yến sào
#   3. D:\Cổng & khuôn viên nhà máy Yến
#   4. D:\Khách tham quan
# Sử dụng .NET System.Drawing tích hợp sẵn trên Windows 10.
# ==============================================================================

$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Drawing

$mediaRoot = "d:\ChatBotAI_Management\frontend\media"
if (Test-Path $mediaRoot) {
    Remove-Item -Recurse -Force $mediaRoot
}
New-Item -ItemType Directory -Force -Path $mediaRoot | Out-Null

# 1. Trích xuất ảnh chứng nhận và thumbnail từ PDF trước
& "d:\ChatBotAI_Management\.venv\Scripts\python.exe" "d:\ChatBotAI_Management\scripts\extract_pdf_jpegs.py"

$jpegCodec = [System.Drawing.Imaging.ImageCodecInfo]::GetImageEncoders() | Where-Object { $_.MimeType -eq "image/jpeg" }
$encParams = New-Object System.Drawing.Imaging.EncoderParameters(1)
$encParams.Param[0] = New-Object System.Drawing.Imaging.EncoderParameter([System.Drawing.Imaging.Encoder]::Quality, 82L)

function Convert-ToWebJpeg {
    param(
        [string]$SrcPath,
        [string]$DestPath,
        [int]$MaxDim = 960
    )
    $parent = Split-Path -Parent $DestPath
    if (-not (Test-Path $parent)) {
        New-Item -ItemType Directory -Force -Path $parent | Out-Null
    }
    $img = [System.Drawing.Image]::FromFile($SrcPath)
    try {
        # Xử lý xoay ảnh EXIF nếu có (PropertyId 274 = Orientation)
        if ($img.PropertyIdList -contains 274) {
            $orient = $img.GetPropertyItem(274).Value[0]
            switch ($orient) {
                3 { $img.RotateFlip([System.Drawing.RotateFlipType]::Rotate180FlipNone) }
                6 { $img.RotateFlip([System.Drawing.RotateFlipType]::Rotate90FlipNone) }
                8 { $img.RotateFlip([System.Drawing.RotateFlipType]::Rotate270FlipNone) }
            }
        }
        $w = $img.Width
        $h = $img.Height
        if ($w -gt $MaxDim -or $h -gt $MaxDim) {
            if ($w -ge $h) {
                $newW = $MaxDim
                $newH = [int][Math]::Round(($h * $MaxDim) / $w)
            } else {
                $newH = $MaxDim
                $newW = [int][Math]::Round(($w * $MaxDim) / $h)
            }
        } else {
            $newW = $w
            $newH = $h
        }

        $bmp = New-Object System.Drawing.Bitmap($newW, $newH)
        try {
            $g = [System.Drawing.Graphics]::FromImage($bmp)
            try {
                $g.Clear([System.Drawing.Color]::White)
                $g.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
                $g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::HighQuality
                $g.PixelOffsetMode = [System.Drawing.Drawing2D.PixelOffsetMode]::HighQuality
                $g.DrawImage($img, 0, 0, $newW, $newH)
            } finally {
                $g.Dispose()
            }
            $bmp.Save($DestPath, $jpegCodec, $encParams)
        } finally {
            $bmp.Dispose()
        }
    } finally {
        $img.Dispose()
    }
}

function Remove-VnAccents {
    param([string]$Text)
    if ([string]::IsNullOrWhiteSpace($Text)) { return "item" }
    $s = $Text.Replace("đ", "d").Replace("Đ", "D")
    $norm = $s.Normalize([System.Text.NormalizationForm]::FormD)
    $sb = New-Object System.Text.StringBuilder
    foreach ($ch in $norm.ToCharArray()) {
        $cat = [System.Globalization.CharUnicodeInfo]::GetUnicodeCategory($ch)
        if ($cat -ne [System.Globalization.UnicodeCategory]::NonSpacingMark) {
            [void]$sb.Append($ch)
        }
    }
    $clean = ($sb.ToString().ToLowerInvariant() -replace "[^a-z0-9]+", "_").Trim("_")
    return $clean
}

$manifest = New-Object System.Collections.Generic.List[object]
$validExts = @(".jpg", ".jpeg", ".png", ".jfif")

function Process-SourceFolder {
    param(
        [string]$RootDir,
        [string]$GroupSlug,
        [string]$GroupLabel
    )
    $files = Get-ChildItem -LiteralPath $RootDir -Recurse -File | Where-Object {
        $validExts -contains $_.Extension.ToLowerInvariant()
    } | Sort-Object FullName

    $counters = @{}
    foreach ($f in $files) {
        $relDir = $f.DirectoryName.Substring($RootDir.Length).TrimStart("\")
        $subSlug = if ($relDir) { Remove-VnAccents $relDir } else { "main" }
        $key = "$GroupSlug/$subSlug"
        if (-not $counters.ContainsKey($key)) { $counters[$key] = 0 }
        $counters[$key]++
        $idx = $counters[$key]

        $outRel = "$GroupSlug/$subSlug/${subSlug}_$('{0:D2}' -f $idx).jpg"
        $outFull = Join-Path $mediaRoot ($outRel -replace "/", "\")
        Convert-ToWebJpeg -SrcPath $f.FullName -DestPath $outFull -MaxDim 960

        $manifest.Add([PSCustomObject]@{
            group = $GroupSlug
            group_label = $GroupLabel
            subfolder = $relDir
            subfolder_slug = $subSlug
            url = "/static/media/$outRel"
            source_name = $f.Name
        })
    }
}

# 2. Xử lý toàn bộ 4 thư mục nguồn
Process-SourceFolder -RootDir "D:\datachinh" -GroupSlug "datachinh" -GroupLabel "Sản phẩm & Chứng nhận chính thức (datachinh)"
Process-SourceFolder -RootDir "D:\Quy trình sx Yến sào" -GroupSlug "quy_trinh" -GroupLabel "Quy trình sản xuất Yến sào 5 công đoạn"
Process-SourceFolder -RootDir "D:\Cổng & khuôn viên nhà máy Yến" -GroupSlug "khuon_vien" -GroupLabel "Cổng & Khuôn viên Nhà máy Yến D&T Group"
Process-SourceFolder -RootDir "D:\Khách tham quan" -GroupSlug "khach_tham_quan" -GroupLabel "Khách tham quan Nhà máy & Showroom Siêu thị DT"

# 3. Nén chuẩn Web cho 5 trang chứng nhận PDF đã trích xuất
if (Test-Path "$mediaRoot\certificates_raw") {
    $certRawFiles = Get-ChildItem "$mediaRoot\certificates_raw\*.jpg" | Sort-Object Name
    $certNames = @(
        "cert_01_attp_dtfood.jpg",
        "cert_02_iso_9001_2015.jpg",
        "cert_03_iso_22000_2018.jpg",
        "cert_04_haccp_codex.jpg",
        "cert_05_dkkd_dtfood.jpg"
    )
    for ($i = 0; $i -lt $certRawFiles.Count; $i++) {
        $cName = if ($i -lt $certNames.Count) { $certNames[$i] } else { "cert_extra_$i.jpg" }
        $dest = Join-Path "$mediaRoot\certificates_pdf" $cName
        Convert-ToWebJpeg -SrcPath $certRawFiles[$i].FullName -DestPath $dest -MaxDim 1100
        $manifest.Add([PSCustomObject]@{
            group = "certificates_pdf"
            group_label = "Hồ sơ Pháp lý & Chứng nhận ISO/HACCP/ATTP"
            subfolder = "Giấy tờ theo thực phẩm mới.pdf"
            subfolder_slug = "certificates_pdf"
            url = "/static/media/certificates_pdf/$cName"
            source_name = $certRawFiles[$i].Name
        })
    }
    Remove-Item -Recurse -Force "$mediaRoot\certificates_raw"
}

$jsonPath = Join-Path $mediaRoot "media_manifest.json"
$manifest | ConvertTo-Json -Depth 5 | Set-Content -Path $jsonPath -Encoding UTF8
Write-Output "TOTAL_WEB_IMAGES=$($manifest.Count)"
