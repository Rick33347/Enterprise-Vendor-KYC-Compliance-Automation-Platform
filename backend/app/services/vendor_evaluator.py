from dataclasses import dataclass, field
from datetime import date
from typing import Any, Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.schemas.extraction import (
    DocumentExtraction,
    VALID_DOCUMENT_TYPES,
    resolve_primary_tax_id,
)

from app.services.cross_doc_rules import evaluate_cross_document_case, normalize_doc_type
from app.services.rule_engine import (
    compute_policy_hash,
    compute_verdict,
    evaluate_compliance,
    load_policy,
)

# Values aligned with approved_document_types.whitelist in backend/app/config/policy.json
CANONICAL_TO_POLICY_LABEL = {
    "GST": "GST Certificate",
    "PAN": "PAN Card",
    "INCORPORATION": "Incorporation Certificate",
    "TRADE_LICENSE": "Trade License",
    "CANCELLED_CHEQUE": "Cancelled Cheque",
    "INVOICE": "Invoice",
    "CONTRACT": "Contract",
    "UDYAM": "Udyam Registration Certificate",
    "PARTNERSHIP_DEED": "Partnership Deed",
    "BANK_STATEMENT": "Bank Statement",
    "SHOP_ESTABLISHMENT": "Shop and Establishment Certificate",
}

def coerce_legacy_document_type(raw_doc_type: Optional[str]) -> str:
    """Coerce pre-4.2 free-text DB labels (e.g. 'Tax Form') to the closed enum."""
    raw = (raw_doc_type or "").strip()
    if raw in VALID_DOCUMENT_TYPES:
        return raw
    canonical = normalize_doc_type(raw)
    if canonical != "OTHER" and canonical in CANONICAL_TO_POLICY_LABEL:
        return CANONICAL_TO_POLICY_LABEL[canonical]
    return "Other"




def apply_canonical_label(
    extracted: DocumentExtraction,
    canonical_type: str,
) -> DocumentExtraction:
    """
    Use the manually assigned canonical label for rule evaluation only when the LLM
    returned an unmapped generic type, leaving stored raw extracted_json unchanged.
    """
    if (
        canonical_type in CANONICAL_TO_POLICY_LABEL
        and normalize_doc_type(extracted.document_type) == "OTHER"
    ):
        return extracted.model_copy(
            update={"document_type": CANONICAL_TO_POLICY_LABEL[canonical_type]}
        )
    return extracted


@dataclass
class CollectedFlag:
    document_id: Optional[int]
    rule_id: str
    severity: str
    message: str
    evidence: Optional[dict[str, Any]]
    penalty: int = 0


@dataclass
class VendorEvaluationResult:
    score: int
    verdict: str
    knockout_triggered: list[str]
    policy_version: str
    policy_hash: str
    policy_snapshot: dict
    evaluated_as_of: str
    canonical_tax_ids: dict[str, str] = field(default_factory=dict)
    flags: list[CollectedFlag] = field(default_factory=list)


def _dump_evidence(raw_ev: Any) -> Optional[dict[str, Any]]:
    if raw_ev is None:
        return None
    if hasattr(raw_ev, "model_dump"):
        return raw_ev.model_dump()
    if isinstance(raw_ev, dict):
        return raw_ev
    return None


def evaluate_vendor_case(
    vendor_legal_name: str,
    vendor_entity_type: str,
    documents: list[dict],
    policy: Optional[dict] = None,
    as_of: Optional[date] = None,
) -> VendorEvaluationResult:
    """
    Single pure evaluation entry point for a vendor dossier (used by API and tests).
    Each item in `documents` is {"id": int, "doc_type": str, "extracted": dict}.
    """
    active_policy = policy if policy is not None else load_policy()
    effective_as_of = as_of or date.today()
    base_score = int(active_policy.get("base_score", 100))
    cap_per_rule = bool(
        active_policy.get("rules", {})
        .get("cross_document_rules", {})
        .get("cap_hygiene_penalties_per_vendor", True)
    )

    cross_result = evaluate_cross_document_case(
        vendor_legal_name=vendor_legal_name,
        vendor_entity_type=vendor_entity_type,
        documents=documents,
        policy=active_policy,
    )

    collected_flags: list[CollectedFlag] = []
    penalized_rules: set[str] = set()
    total_penalty = 0

    def _record_flag(document_id: Optional[int], flag) -> None:
        nonlocal total_penalty
        p = int(getattr(flag, "penalty", 0) or 0)
        if p > 0:
            if cap_per_rule and flag.rule_id in penalized_rules:
                applied = 0
            else:
                applied = p
                penalized_rules.add(flag.rule_id)
                total_penalty += applied
        else:
            applied = 0

        collected_flags.append(
            CollectedFlag(
                document_id=document_id,
                rule_id=flag.rule_id,
                severity=flag.severity,
                message=flag.message,
                evidence=_dump_evidence(flag.evidence),
                penalty=applied,
            )
        )

    for doc in documents:
        doc_id = doc.get("id")
        raw_json = doc.get("extracted") or {}
        evidence_map = raw_json.get("_evidence")
        ocr_stats = raw_json.get("_ocr_stats")
        clean_fields = {k: v for k, v in raw_json.items() if not k.startswith("_")}
        clean_fields["document_type"] = coerce_legacy_document_type(
            clean_fields.get("document_type")
        )
        for list_key in ("important_dates", "typed_dates", "ids"):
            if list_key in clean_fields and clean_fields[list_key] is None:
                clean_fields[list_key] = []

        extracted = DocumentExtraction(**clean_fields)
        eval_extracted = apply_canonical_label(extracted, doc["doc_type"])

        # Substitute Tier 1 auto-repaired GSTIN in both tax_id and ids before layer checks.
        if doc_id is not None and doc_id in cross_result.repaired_tax_ids:
            repaired = cross_result.repaired_tax_ids[doc_id]
            old_primary = resolve_primary_tax_id(clean_fields, doc["doc_type"])
            updated_ids = [
                entry.model_copy(update={"value": repaired})
                if old_primary and entry.value.strip().upper().replace(" ", "") == old_primary
                else entry
                for entry in eval_extracted.ids
            ]
            eval_extracted = eval_extracted.model_copy(
                update={"tax_id": repaired, "ids": updated_ids}
            )


        doc_report = evaluate_compliance(
            eval_extracted,
            evidence=evidence_map,
            ocr_stats=ocr_stats,
            policy=active_policy,
            as_of=effective_as_of,
        )
        for flag in doc_report.flags:
            _record_flag(doc_id, flag)

    for flag in cross_result.flags:
        _record_flag(None, flag)

    score = max(0, min(100, base_score - total_penalty))
    verdict, knockout_triggered = compute_verdict(
        score,
        (f.rule_id for f in collected_flags),
        active_policy,
    )

    return VendorEvaluationResult(
        score=score,
        verdict=verdict,
        knockout_triggered=knockout_triggered,
        policy_version=str(active_policy.get("policy_version", "unknown")),
        policy_hash=compute_policy_hash(active_policy),
        policy_snapshot=active_policy,
        evaluated_as_of=effective_as_of.isoformat(),
        canonical_tax_ids={str(k): v for k, v in cross_result.repaired_tax_ids.items()},
        flags=collected_flags,
    )


def ensure_evaluation_columns(db: Session) -> None:
    """Idempotently add Step 3 reproducibility columns to an existing SQLite DB."""
    bind = db.get_bind()
    if bind is None or bind.dialect.name != "sqlite":
        return

    cols = {
        row[1]
        for row in db.execute(text("PRAGMA table_info(vendor_evaluations)")).fetchall()
    }
    if not cols:
        return

    alterations = [
        ("policy_hash", "VARCHAR(64)"),
        ("policy_snapshot", "JSON"),
        ("evaluated_as_of", "VARCHAR(10)"),
        ("canonical_tax_ids", "JSON"),
    ]
    changed = False
    for col_name, col_type in alterations:
        if col_name not in cols:
            db.execute(
                text(f"ALTER TABLE vendor_evaluations ADD COLUMN {col_name} {col_type}")
            )
            changed = True

    if changed:
        db.commit()
