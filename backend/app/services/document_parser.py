from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np
import pypdfium2 as pdfium
from PIL import Image, ImageOps
from rapidocr_onnxruntime import RapidOCR

ocr_engine = RapidOCR()
MAX_PDF_PAGES = 20
PDF_RENDER_SCALE = 2  # ~144 DPI


class DocumentParseError(ValueError):
    """Raised when a document violates parsing guards (encrypted, too many pages, etc.)."""


@dataclass
class TextSpan:
    page: int
    text: str
    bbox: list[int]  # [x1, y1, x2, y2] in rendered page PNG pixels
    confidence: float  # 0.0-1.0 from RapidOCR; 1.0 for native digital PDF text
    source: str  # "ocr" or "pdf_text"


@dataclass
class PageArtifact:
    page_num: int
    width: int
    height: int
    source: str  # "ocr" or "pdf_text"
    image_filename: Optional[str]
    spans: list[TextSpan]


@dataclass
class ParsedDocument:
    raw_text: str
    pages: list[PageArtifact]
    spans: list[TextSpan]
    avg_ocr_confidence: Optional[float]
    min_ocr_confidence: Optional[float]

    def to_ocr_stats(self) -> dict:
        page_map = {p.page_num: p for p in self.pages}
        ocr_spans = [s for s in self.spans if s.source == "ocr"]
        lowest_span_dict = None

        if ocr_spans:
            worst = min(ocr_spans, key=lambda s: s.confidence)
            page = page_map[worst.page]
            lowest_span_dict = {
                "page": worst.page,
                "bbox": list(worst.bbox),
                "image_width": page.width,
                "image_height": page.height,
                "matched_text": worst.text,
                "match_score": 100.0,
                "ocr_confidence": worst.confidence,
                "source": worst.source,
            }

        return {
            "avg_confidence": self.avg_ocr_confidence,
            "min_confidence": self.min_ocr_confidence,
            "span_count": len(self.spans),
            "ocr_span_count": len(ocr_spans),
            "lowest_span": lowest_span_dict,
            "pages": [
                {
                    "page_num": p.page_num,
                    "width": p.width,
                    "height": p.height,
                    "source": p.source,
                    "image_filename": p.image_filename,
                }
                for p in self.pages
            ],
        }



def _clamp_bbox(x1: float, y1: float, x2: float, y2: float, width: int, height: int) -> list[int]:
    cx1 = max(0, min(width, int(round(min(x1, x2)))))
    cy1 = max(0, min(height, int(round(min(y1, y2)))))
    cx2 = max(0, min(width, int(round(max(x1, x2)))))
    cy2 = max(0, min(height, int(round(max(y1, y2)))))
    return [cx1, cy1, cx2, cy2]


def _poly_to_bbox(points, width: int, height: int) -> list[int]:
    xs = [float(p[0]) for p in points]
    ys = [float(p[1]) for p in points]
    return _clamp_bbox(min(xs), min(ys), max(xs), max(ys), width, height)


def _run_ocr_on_pil(pil_img: Image.Image, page_num: int) -> list[TextSpan]:
    """Run rapidocr-onnxruntime 1.x on an RGB PIL image and preserve boxes + scores."""
    width, height = pil_img.size
    result, _ = ocr_engine(np.array(pil_img))
    spans: list[TextSpan] = []

    for line in result or []:
        if not line or len(line) < 3:
            continue
        raw_points, text, raw_conf = line[0], str(line[1] or "").strip(), line[2]
        if not text:
            continue
        try:
            conf = max(0.0, min(1.0, float(raw_conf)))
        except (TypeError, ValueError):
            conf = 0.0
        bbox = _poly_to_bbox(raw_points, width, height)
        if bbox[2] <= bbox[0] or bbox[3] <= bbox[1]:
            continue
        spans.append(
            TextSpan(
                page=page_num,
                text=text,
                bbox=bbox,
                confidence=round(conf, 4),
                source="ocr",
            )
        )

    return spans


def _merge_line_rects(items: list[tuple[list[int], str]], page_num: int) -> list[TextSpan]:
    """Group PDFium text rects sharing a horizontal baseline into logical line spans."""
    if not items:
        return []

    def y_center(b: list[int]) -> float:
        return (b[1] + b[3]) / 2.0

    # Cluster chunks that sit on the same vertical band
    sorted_items = sorted(items, key=lambda pair: (y_center(pair[0]), pair[0][0]))
    clusters: list[list[tuple[list[int], str]]] = []

    for bbox, text in sorted_items:
        cy = y_center(bbox)
        h = max(1, bbox[3] - bbox[1])
        placed = False
        for cluster in clusters:
            ref_bbox = cluster[0][0]
            ref_cy = y_center(ref_bbox)
            ref_h = max(1, ref_bbox[3] - ref_bbox[1])
            tolerance = max(6.0, 0.55 * min(h, ref_h))
            if abs(cy - ref_cy) <= tolerance:
                cluster.append((bbox, text))
                placed = True
                break
        if not placed:
            clusters.append([(bbox, text)])

    merged: list[TextSpan] = []
    for cluster in clusters:
        cluster.sort(key=lambda pair: pair[0][0])
        parts = [txt for _, txt in cluster if txt]
        if not parts:
            continue
        union_bbox = [
            min(b[0] for b, _ in cluster),
            min(b[1] for b, _ in cluster),
            max(b[2] for b, _ in cluster),
            max(b[3] for b, _ in cluster),
        ]
        line_text = " ".join(" ".join(parts).split())
        merged.append(
            TextSpan(
                page=page_num,
                text=line_text,
                bbox=union_bbox,
                confidence=1.0,
                source="pdf_text",
            )
        )

    merged.sort(key=lambda s: (s.bbox[1], s.bbox[0]))
    return merged


def _extract_pdf_text_spans(
    page,
    textpage,
    page_num: int,
    img_w: int,
    img_h: int,
) -> list[TextSpan]:
    """Extract bounding-boxed lines from a native digital PDF page via pypdfium2."""
    page_w, page_h = page.get_size()
    try:
        origin_x, origin_y, right_b, top_b = page.get_bbox()
        box_w = right_b - origin_x
        box_h = top_b - origin_y
        if box_w <= 0 or box_h <= 0:
            origin_x, origin_y, box_w, box_h = 0.0, 0.0, page_w, page_h
    except Exception:
        origin_x, origin_y, box_w, box_h = 0.0, 0.0, page_w, page_h

    if box_w <= 0 or box_h <= 0:
        return []

    sx = img_w / box_w
    sy = img_h / box_h

    raw_items: list[tuple[list[int], str]] = []
    rect_count = textpage.count_rects()
    for i in range(rect_count):
        left, bottom, right, top = textpage.get_rect(i)
        snippet = textpage.get_text_bounded(left, bottom, right, top) or ""
        cleaned = " ".join(snippet.split())
        if not cleaned:
            continue
        x1 = (left - origin_x) * sx
        y1 = (box_h - (top - origin_y)) * sy
        x2 = (right - origin_x) * sx
        y2 = (box_h - (bottom - origin_y)) * sy
        bbox = _clamp_bbox(x1, y1, x2, y2, img_w, img_h)
        if bbox[2] <= bbox[0] or bbox[3] <= bbox[1]:
            continue
        raw_items.append((bbox, cleaned))

    return _merge_line_rects(raw_items, page_num)


def _save_page_image(pil_img: Image.Image, render_dir: Optional[Path], page_num: int) -> Optional[str]:
    if render_dir is None:
        return None
    render_dir.mkdir(parents=True, exist_ok=True)
    filename = f"page_{page_num}.png"
    pil_img.save(render_dir / filename, format="PNG")
    return filename


def _build_parsed_document(pages: list[PageArtifact], page_texts: list[str]) -> ParsedDocument:
    all_spans = [span for page in pages for span in page.spans]
    ocr_confs = [span.confidence for span in all_spans if span.source == "ocr"]

    if ocr_confs:
        avg_conf = round(sum(ocr_confs) / len(ocr_confs), 4)
        min_conf = round(min(ocr_confs), 4)
    elif all_spans:
        avg_conf = 1.0
        min_conf = 1.0
    else:
        avg_conf = None
        min_conf = None

    raw_text = "\n\n".join(t for t in page_texts if t).strip()
    return ParsedDocument(
        raw_text=raw_text,
        pages=pages,
        spans=all_spans,
        avg_ocr_confidence=avg_conf,
        min_ocr_confidence=min_conf,
    )


def _parse_pdf(
    pdf_path: str,
    render_dir: Optional[Path] = None,
    min_chars: int = 50,
) -> ParsedDocument:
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

        pages: list[PageArtifact] = []
        page_texts: list[str] = []

        for page_idx in range(len(pdf)):
            page_num = page_idx + 1
            page = pdf[page_idx]
            textpage = None
            try:
                textpage = page.get_textpage()
                native_text = (textpage.get_text_range() or "").strip()

                try:
                    rotation = page.get_rotation()
                except Exception:
                    rotation = 0

                pil_img = page.render(scale=PDF_RENDER_SCALE).to_pil().convert("RGB")
                img_w, img_h = pil_img.size
                image_filename = _save_page_image(pil_img, render_dir, page_num)

                # Use native PDF boxes when text is selectable and page isn't rotated;
                # otherwise fall back to OCR so coordinates stay aligned with the rendered PNG.
                if len(native_text) >= min_chars and rotation == 0:
                    spans = _extract_pdf_text_spans(page, textpage, page_num, img_w, img_h)
                    if spans:
                        source = "pdf_text"
                        text_out = native_text
                    else:
                        spans = _run_ocr_on_pil(pil_img, page_num)
                        source = "ocr"
                        text_out = "\n".join(s.text for s in spans).strip()
                else:
                    spans = _run_ocr_on_pil(pil_img, page_num)
                    source = "ocr"
                    text_out = "\n".join(s.text for s in spans).strip()

                pages.append(
                    PageArtifact(
                        page_num=page_num,
                        width=img_w,
                        height=img_h,
                        source=source,
                        image_filename=image_filename,
                        spans=spans,
                    )
                )
                page_texts.append(text_out)
            finally:
                if textpage is not None:
                    textpage.close()
                page.close()

        return _build_parsed_document(pages, page_texts)
    finally:
        pdf.close()


def _parse_image(image_path: str, render_dir: Optional[Path] = None) -> ParsedDocument:
    try:
        with Image.open(image_path) as img:
            pil_img = ImageOps.exif_transpose(img).convert("RGB")
    except Exception as e:
        raise DocumentParseError(f"Could not open image: {str(e)}")

    img_w, img_h = pil_img.size
    image_filename = _save_page_image(pil_img, render_dir, page_num=1)
    spans = _run_ocr_on_pil(pil_img, page_num=1)
    text_out = "\n".join(s.text for s in spans).strip()

    page = PageArtifact(
        page_num=1,
        width=img_w,
        height=img_h,
        source="ocr",
        image_filename=image_filename,
        spans=spans,
    )
    return _build_parsed_document([page], [text_out])


def parse_document(
    file_path: str,
    render_dir: Optional[str | Path] = None,
    min_chars: int = 50,
) -> ParsedDocument:
    """Parse PDF/image into raw text, bounding-boxed spans, confidence stats, and optional page PNGs."""
    ext = Path(file_path).suffix.lower()
    target_dir = Path(render_dir) if render_dir is not None else None
    if ext == ".pdf":
        return _parse_pdf(file_path, render_dir=target_dir, min_chars=min_chars)
    if ext in {".jpg", ".jpeg", ".png"}:
        return _parse_image(file_path, render_dir=target_dir)
    raise DocumentParseError(f"Unsupported file format: {ext}")


# ---------------------------------------------------------------------------
# Backwards-compatible text-only helpers for legacy single-doc routes
# ---------------------------------------------------------------------------

def extract_text_from_pdf(pdf_path: str, min_chars: int = 50) -> str:
    return _parse_pdf(pdf_path, render_dir=None, min_chars=min_chars).raw_text


def extract_text_from_image(image_path: str) -> str:
    return _parse_image(image_path, render_dir=None).raw_text


def extract_text_from_file(file_path: str) -> str:
    return parse_document(file_path, render_dir=None).raw_text
