from typing import Any, Literal, Optional, get_args
from pydantic import BaseModel, Field, field_validator

DocumentTypeLabel = Literal[
    "GST Certificate",
    "PAN Card",
    "Incorporation Certificate",
    "Trade License",
    "Cancelled Cheque",
    "Udyam Registration Certificate",
    "MSME Certificate",
    "Partnership Deed",
    "Bank Statement",
    "Shop and Establishment Certificate",
    "Invoice",
    "Contract",
    "Other",
]
VALID_DOCUMENT_TYPES: frozenset[str] = frozenset(get_args(DocumentTypeLabel))

IdType = Literal["GSTIN", "PAN", "CIN", "UDYAM", "IFSC", "BANK_ACCOUNT", "OTHER"]
IdRole = Literal["supplier", "buyer", "entity", "bank", "unknown"]
DateType = Literal["issue", "registration", "incorporation", "expiry", "invoice", "other"]
PrintedStatus = Literal["ACTIVE", "CANCELLED", "SUSPENDED", "PROVISIONAL", "UNKNOWN"]



class ExtractedId(BaseModel):
    """Identifier with its party role so invoices never confuse buyer and supplier IDs."""

    id_type: IdType = Field(
        ...,
        description=(
            "EXACTLY one of: 'GSTIN', 'PAN', 'CIN', 'UDYAM', 'IFSC', 'BANK_ACCOUNT', 'OTHER'. "
            "Map labels like 'Udyam Reg No' to 'UDYAM' and 'Account No' to 'BANK_ACCOUNT'."
        ),
    )
    value: str
    role: IdRole = Field(
        default="entity",
        description="EXACTLY one of: 'supplier', 'buyer', 'entity', 'bank', 'unknown'.",
    )



class TypedDate(BaseModel):
    """Date labeled by meaning so freshness checks use expiry dates instead of issue dates."""

    date_type: DateType
    value: str


class DocumentExtraction(BaseModel):
    """
    Exact structure enforced on the LLM response.
    OCR bounding boxes stay outside this model so the LLM never invents coordinates.
    """

    organization_name: str = Field(
        ...,
        description=(
            "Primary entity name on the document (prefer legal name; fall back to trade name "
            "or printed bank/entity name if legal name is absent)."
        ),
    )
    legal_name: Optional[str] = Field(
        default=None,
        description="Registered legal name of the entity/vendor if explicitly printed, else null.",
    )
    trade_name: Optional[str] = Field(
        default=None,
        description="Trade/DBA name if explicitly printed separately from legal name, else null.",
    )
    document_type: DocumentTypeLabel = Field(
        ...,
        description="Exact label from the allowed closed enum; use 'Other' only if none fit.",
    )
    important_dates: Optional[list[str]] = Field(
        default_factory=list,
        description="All critical date strings appearing on the document (legacy summary list).",
    )
    typed_dates: Optional[list[TypedDate]] = Field(
        default_factory=list,
        description="Dates labeled as issue, registration, incorporation, expiry, invoice, or other (use [] if none).",
    )
    tax_id: Optional[str] = Field(
        default=None,
        description=(
            "Primary entity/supplier GSTIN (15 chars), PAN (10 chars), CIN (21 chars), or Udyam ID. "
            "On invoices, use ONLY the supplier/seller ID, never the buyer ID."
        ),
    )
    ids: Optional[list[ExtractedId]] = Field(
        default_factory=list,
        description="All tax, corporate, or bank identifiers on the document with their party role (use [] if none).",
    )
    address: Optional[str] = Field(
        default=None,
        description="Registered or business address of the entity/supplier if printed, else null.",
    )
    state: Optional[str] = Field(
        default=None,
        description="Indian state or UT name from the entity/supplier address if printed, else null.",
    )
    printed_status: Optional[PrintedStatus] = Field(
        default=None,
        description=(
            "Registration status explicitly printed on the certificate "
            "(ACTIVE, CANCELLED, SUSPENDED, PROVISIONAL, or UNKNOWN), else null."
        ),
    )
    bank_account: Optional[str] = Field(
        default=None,
        description="Bank account number if printed (e.g., on a cancelled cheque or bank statement).",
    )
    ifsc: Optional[str] = Field(
        default=None,
        description="11-character Indian IFSC code if printed, else null.",
    )
    confidence_score: Optional[int] = Field(
        default=None,
        description=(
            "Deprecated legacy field retained for backward compatibility. "
            "Scoring ignores LLM self-reported confidence."
        ),
    )
    @field_validator("important_dates", "typed_dates", "ids", mode="before")
    @classmethod
    def _coerce_null_lists(cls, value: Any) -> Any:
        return [] if value is None else value



def _get_attr(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _clean_id(raw: Optional[str]) -> str:
    return (raw or "").strip().upper().replace(" ", "")


def resolve_organization_name(extracted: Any) -> str:
    """Prefer explicit legal_name, then organization_name, then trade_name."""
    for key in ("legal_name", "organization_name", "trade_name"):
        val = (_get_attr(extracted, key) or "").strip()
        if val:
            return val
    return ""


def resolve_primary_tax_id(extracted: Any, canonical_doc_type: Optional[str] = None) -> Optional[str]:
    """
    Resolve the vendor/supplier's primary registry ID without mutating raw extraction JSON.
    Uses role-tagged `ids` first (explicitly ignoring `buyer` and `bank` roles), then falls
    back to legacy `tax_id` unless it equals a buyer-tagged ID.
    """
    doc = (canonical_doc_type or "").strip().upper()
    raw_ids = _get_attr(extracted, "ids") or []
    preferred_types = {
        "GST": ("GSTIN", "PAN", "CIN"),
        "PAN": ("PAN", "GSTIN", "CIN"),
        "INCORPORATION": ("CIN", "PAN", "GSTIN"),
        "INVOICE": ("GSTIN", "PAN", "CIN"),
    }.get(doc, ("GSTIN", "PAN", "CIN"))

    buyer_values: set[str] = set()
    eligible: list[tuple[str, str, str]] = []  # (id_type, cleaned_value, role)

    for entry in raw_ids:
        id_type = str(_get_attr(entry, "id_type") or "").upper()
        role = str(_get_attr(entry, "role") or "unknown").lower()
        val = _clean_id(_get_attr(entry, "value"))
        if not val:
            continue
        if role == "buyer":
            buyer_values.add(val)
            continue
        if role == "bank" or id_type in {"UDYAM", "BANK_ACCOUNT", "IFSC", "OTHER"}:
            continue
        if doc == "INVOICE" and role != "supplier":
            continue
        eligible.append((id_type, val, role))

    for wanted_type in preferred_types:
        for role_priority in ("supplier", "entity", "unknown"):
            for id_type, val, role in eligible:
                if id_type == wanted_type and role == role_priority:
                    return val

    legacy = _clean_id(_get_attr(extracted, "tax_id"))
    if legacy and legacy not in buyer_values:
        return legacy
    return None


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
    derived_confidence: Optional[int] = None
