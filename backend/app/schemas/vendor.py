from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.extraction import RuleFlag

EntityType = Literal["COMPANY", "INDIVIDUAL", "FIRM_LLP"]


class VendorCreate(BaseModel):
    legal_name: str = Field(..., min_length=2, max_length=200)
    entity_type: EntityType
    created_by: str = Field(default="system", max_length=100)

    @field_validator("entity_type", mode="before")
    @classmethod
    def normalize_entity_type(cls, value: str) -> str:
        if isinstance(value, str):
            return value.strip().upper()
        return value


class FlagOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    document_id: Optional[int] = None
    rule_id: str
    severity: str
    message: str
    evidence: Optional[dict | str] = None



class VendorDocumentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    vendor_id: int
    filename: str
    doc_type: str
    file_ref: Optional[str] = None
    extracted_json: dict
    created_at: datetime


class VendorDocumentUploadOut(VendorDocumentOut):
    """Returned on upload: includes per-document preview flags, with no vendor verdict yet."""

    preview_flags: list[RuleFlag] = Field(default_factory=list)


class VendorEvaluationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    vendor_id: int
    score: int
    verdict: str
    knockout_triggered: list[str] = Field(default_factory=list)
    policy_version: str
    policy_hash: Optional[str] = None
    evaluated_as_of: Optional[str] = None
    canonical_tax_ids: Optional[dict[str, str]] = None
    evaluated_by: str
    created_at: datetime
    flags: list[FlagOut] = Field(default_factory=list)



class VendorChecklistOut(BaseModel):
    vendor_id: int
    entity_type: str
    required: list[str]
    received: list[str]
    missing: list[str]
    extra: list[str]
    completion_pct: int


class VendorSummaryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    legal_name: str
    entity_type: str
    status: str
    created_by: str
    created_at: datetime
    updated_at: datetime
    document_count: int = 0
    latest_score: Optional[int] = None
    latest_verdict: Optional[str] = None


class VendorDetailOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    legal_name: str
    entity_type: str
    status: str
    created_by: str
    created_at: datetime
    updated_at: datetime
    documents: list[VendorDocumentOut] = Field(default_factory=list)
    evaluations: list[VendorEvaluationOut] = Field(default_factory=list)
    checklist: VendorChecklistOut
