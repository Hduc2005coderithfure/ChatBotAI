"""
Trích xuất ảnh JPEG nhúng trực tiếp trong 2 tệp PDF của D:\datachinh:
1. Giấy tờ theo thực phẩm mới.pdf (5 trang giấy chứng nhận ATTP, ISO 9001, ISO 22000, HACCP, ĐKKD)
2. Bảng giá 10_26.pdf (ảnh đại diện 43 mã hàng bao gồm nhóm Baby Joy BJVD..BJVVQ)
Sử dụng thuần thư viện chuẩn Python (không cần cài thêm gói ngoài).
"""

from pathlib import Path
import re


def extract_jpegs_from_pdf(pdf_path: Path, out_dir: Path, prefix: str, min_bytes: int = 2500) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    data = pdf_path.read_bytes()
    saved: list[Path] = []
    # Tìm các stream DCTDecode (JPEG) trong PDF
    for idx, m in enumerate(re.finditer(rb"stream\r?\n", data)):
        start = m.end()
        end = data.find(b"endstream", start)
        if end == -1:
            continue
        chunk = data[start:end].strip(b"\r\n")
        if chunk.startswith(b"\xff\xd8\xff") and len(chunk) >= min_bytes:
            out_file = out_dir / f"{prefix}_{len(saved) + 1:02d}.jpg"
            out_file.write_bytes(chunk)
            saved.append(out_file)
    return saved


if __name__ == "__main__":
    media_root = Path(r"d:\ChatBotAI_Management\frontend\media")
    cert_pdf = Path(r"D:\datachinh\Chứng nhận ISO, HACCP, ATTP, Hữu cơ, Giấy ĐKKD\Giấy tờ theo thực phẩm mới.pdf")
    price_pdf = Path(r"D:\datachinh\Bảng giá\Bảng giá 10_26.pdf")

    certs = extract_jpegs_from_pdf(cert_pdf, media_root / "certificates_raw", "cert_doc", min_bytes=20000)
    thumbs = extract_jpegs_from_pdf(price_pdf, media_root / "pricelist_thumbs", "sku_row", min_bytes=1500)
    print(f"EXTRACTED_CERTS={len(certs)} EXTRACTED_PRICE_THUMBS={len(thumbs)}")
