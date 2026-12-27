from typing import Any, Optional
from pydantic import BaseModel, Field


class DocumentExtraction(BaseModel):
    """
    Exact structure enforced on the LLM response.
    Keep OCR coordinates and confidence stats out of this model so the LLM
    never attempts to fabricate bounding boxes.
    """

    organization_name: str = Field(
        ...,
        description="The legal name of the company, vendor, or entity on the document.",
    )
    document_type: str = Field(
        ...,
        description=(
            "Exact closest label from: 'GST Certificate', 'PAN Card', "
            "'Incorporation Certificate', 'Trade License', 'Cancelled Cheque', "
            "'Invoice', 'Contract', or 'Other'. Do not invent generic labels like 'Tax Form'."
        ),
    )
    important_dates: Optional[list[str]] = Field(
        default_factory=list,
        description=(
            "Any critical dates mentioned in the document, such as issue, "
            "registration, incorporation, or expiry dates."
        ),
    )
    tax_id: Optional[str] = Field(
        default=None,
        description=(
            "Any GSTIN (15 chars), PAN (10 chars), CIN (21 chars), or Tax "
            "Registration ID found on the document, or null if none."
        ),
    )
    confidence_score: int = Field(
        ...,
        description="Your confidence score from 1 to 100 that this extraction is accurate.",
    )


class FieldEvidence(BaseModel):
    """Pixel-level grounding metadata linking an extracted field or flag back to a page."""

    page: int
    bbox: list[int]  # [x1, y1, x2, y2] in rendered page image pixels
    image_width: int
    image_height: int
    matched_text: str
    match_score: float  # RapidFuzz similarity score (0-100)
    ocr_confidence: float  # 0.0-1.0 from RapidOCR (1.0 for native digital PDF text)
    source: str  # "ocr" or "pdf_text"


class DocumentPageInfo(BaseModel):
    """Dimensions and provenance for a rendered document page."""

    page_num: int
    width: int
    height: int
    source: str  # "ocr" or "pdf_text"
    image_filename: Optional[str] = None


class RuleFlag(BaseModel):
    rule_id: str
    severity: str
    message: str
    evidence: Optional[FieldEvidence | dict[str, Any]] = None
    penalty: int = 0


class ComplianceReport(BaseModel):
    status: str
    compliance_score: int
    knockout_triggered: list[str] = Field(default_factory=list)
    flags: list[RuleFlag] = Field(default_factory=list)
    extracted_data: DocumentExtraction
