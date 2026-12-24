from pathlib import Path
import numpy as np
import pypdfium2 as pdfium
from rapidocr_onnxruntime import RapidOCR

ocr_engine = RapidOCR()
MAX_PDF_PAGES = 20


class DocumentParseError(ValueError):
    """Raised when a document violates parsing guards (encrypted, too many pages, etc.)."""


def extract_text_from_pdf(pdf_path: str, min_chars: int = 50) -> str:
    """Extract text from digital PDFs, falling back to RapidOCR on scanned pages."""
    try:
        pdf = pdfium.PdfDocument(pdf_path)
    except pdfium.PdfiumError as e:
        if "password" in str(e).lower() or "encrypt" in str(e).lower():
            raise DocumentParseError("Encrypted or password-protected PDFs are not supported.")
        raise DocumentParseError(f"Could not open PDF: {str(e)}")

    try:
        if len(pdf) > MAX_PDF_PAGES:
            raise DocumentParseError(
                f"PDF has {len(pdf)} pages, exceeding the maximum limit of {MAX_PDF_PAGES} pages."
            )

        pages_text: list[str] = []
        for page in pdf:
            text = page.get_textpage().get_text_range().strip()
            if len(text) < min_chars:
                pil_img = page.render(scale=2).to_pil()
                result, _ = ocr_engine(np.array(pil_img))
                text = "\n".join(line[1] for line in (result or [])).strip()
            pages_text.append(text)

        return "\n\n".join(pages_text).strip()
    finally:
        pdf.close()


def extract_text_from_image(image_path: str) -> str:
    """Extract text from JPG/PNG images using RapidOCR."""
    result, _ = ocr_engine(image_path)
    if not result:
        return ""
    return "\n".join(line[1] for line in result).strip()


def extract_text_from_file(file_path: str) -> str:
    """Route PDF or image files to the appropriate text extractor."""
    ext = Path(file_path).suffix.lower()
    if ext == ".pdf":
        return extract_text_from_pdf(file_path)
    if ext in {".jpg", ".jpeg", ".png"}:
        return extract_text_from_image(file_path)
    raise DocumentParseError(f"Unsupported file format: {ext}")
