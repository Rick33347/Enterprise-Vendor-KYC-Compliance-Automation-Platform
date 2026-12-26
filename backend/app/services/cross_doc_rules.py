import re
from rapidfuzz import fuzz

from app.schemas.extraction import RuleFlag
from app.services.verification_service import (
    GSTIN_REGEX,
    PAN_REGEX,
    entity_type_from_pan,
    find_gstin_repair_candidates,
    gstin_checksum_valid,
    pan_from_gstin,
)

SUFFIXES = {
    "PVT": "PRIVATE",
    "LTD": "LIMITED",
    "CO": "COMPANY",
    "&": "AND",
    "M/S": "",
}

LEGAL_SUFFIXES = {
    "PRIVATE",
    "LIMITED",
    "LLP",
    "COMPANY",
    "OPC",
    "INC",
    "INCORPORATED",
    "CORP",
    "CORPORATION",
    "LLC",
    "PLC",
}


def normalize_doc_type(raw_doc_type: str | None) -> str:
    """Map free-text LLM document types into canonical checklist categories."""
    d = (raw_doc_type or "").strip().lower()
    if any(k in d for k in ("gst", "goods and services tax")):
        return "GST"
    if re.search(r"\bpan\b", d) or "permanent account number" in d:
        return "PAN"
    if any(k in d for k in ("incorporation", "cin", "coi")):
        return "INCORPORATION"
    if any(k in d for k in ("cheque", "check")):
        return "CANCELLED_CHEQUE"
    if any(k in d for k in ("trade", "license", "licence")):
        return "TRADE_LICENSE"
    if "invoice" in d:
        return "INVOICE"
    if "contract" in d:
        return "CONTRACT"
    return "OTHER"


def norm_name(name: str) -> str:
    tokens = re.sub(r"[^A-Z0-9& ]", " ", (name or "").upper()).split()
    cleaned = [SUFFIXES.get(t, t) for t in tokens]
    return " ".join(t for t in cleaned if t)


def _core_name(name: str) -> str:
    """Normalized name with legal-form suffixes stripped to prevent match inflation."""
    tokens = [t for t in norm_name(name).split() if t not in LEGAL_SUFFIXES]
    return " ".join(tokens) if tokens else norm_name(name)


def _compact_name(name: str) -> str:
    """Space-stripped fallback for OCR output that drops word boundaries."""
    s = re.sub(r"[^A-Z0-9]", "", norm_name(name))
    s = re.sub(r"(PVTLTD|PRIVATELTD|PVTLIMITED|PRIVATELIMITED)$", "", s)
    s = re.sub(r"(LLP|LTD|LIMITED|OPC|INC|CORP|CORPORATION|LLC|PLC|COMPANY)$", "", s)
    return s or re.sub(r"[^A-Z0-9]", "", norm_name(name))


def names_match(a: str, b: str, threshold: int = 88) -> tuple[bool, int]:
    core_a = _core_name(a)
    core_b = _core_name(b)
    if not core_a or not core_b:
        return False, 0
    sort_score = int(fuzz.token_sort_ratio(core_a, core_b))
    compact_score = int(fuzz.ratio(_compact_name(a), _compact_name(b)))
    score = max(sort_score, compact_score)
    return score >= threshold, score


def evaluate_cross_document_rules(
    vendor_legal_name: str,
    vendor_entity_type: str,
    documents: list[dict],
    policy: dict,
) -> tuple[list[RuleFlag], int]:
    """
    Runs cross-document consistency checks across all documents belonging to a vendor.
    Each item in `documents` is a dict: {"id": int, "doc_type": str, "extracted": dict}
    Returns (flags, total_penalty).
    """
    x_rules = policy.get("rules", {}).get("cross_document_rules", {})
    if not x_rules.get("enabled", True):
        return [], 0

    flags: list[RuleFlag] = []
    penalty = 0
    threshold = x_rules.get("name_match_threshold", 88)

    # 1. Checklist completeness (X_MISSING_REQUIRED_DOC)
    required_map = policy.get("required_documents", {})
    required_docs = required_map.get(vendor_entity_type.upper(), [])
    received_types = {doc["doc_type"] for doc in documents}

    missing_docs = [req for req in required_docs if req not in received_types]
    if missing_docs:
        penalty += x_rules.get("missing_required_doc_penalty", 15) * len(missing_docs)
        flags.append(
            RuleFlag(
                rule_id="X_MISSING_REQUIRED_DOC",
                severity="MEDIUM",
                message=(
                    f"Missing required document(s) for {vendor_entity_type}: "
                    f"{', '.join(missing_docs)}."
                ),
            )
        )

    # Collect extracted identifiers across all documents
    pans: list[str] = []
    gstins: list[str] = []
    doc_names: list[tuple[str, str]] = []

    for doc in documents:
        ext = doc["extracted"]
        org_name = (ext.get("organization_name") or "").strip()
        if org_name:
            doc_names.append((doc["doc_type"], org_name))

        tax_id = (ext.get("tax_id") or "").strip().upper().replace(" ", "")
        if PAN_REGEX.match(tax_id):
            pans.append(tax_id)
        elif GSTIN_REGEX.match(tax_id):
            gstins.append(tax_id)

    primary_pan = pans[0] if pans else None

    # 2. Tier 1 GSTIN Auto-Repair + PAN-GSTIN Cross-Match (X_PAN_GSTIN_MISMATCH)
    for gstin in gstins:
        effective_gstin = gstin
        if not gstin_checksum_valid(gstin) and primary_pan:
            candidates = find_gstin_repair_candidates(gstin)
            pan_matched = [c for c in candidates if pan_from_gstin(c) == primary_pan]
            if len(pan_matched) == 1:
                effective_gstin = pan_matched[0]
                flags.append(
                    RuleFlag(
                        rule_id="L2_GSTIN_AUTOCORRECTED",
                        severity="LOW",
                        message=(
                            f"GSTIN '{gstin}' failed checksum but was auto-repaired to "
                            f"'{effective_gstin}' (single OCR-swap match with vendor PAN '{primary_pan}')."
                        ),
                    )
                )

        if primary_pan:
            embedded_pan = pan_from_gstin(effective_gstin)
            if embedded_pan and embedded_pan != primary_pan:
                penalty += x_rules.get("pan_gstin_mismatch_penalty", 50)
                flags.append(
                    RuleFlag(
                        rule_id="X_PAN_GSTIN_MISMATCH",
                        severity="HIGH",
                        message=(
                            f"PAN embedded in GSTIN '{effective_gstin}' ({embedded_pan}) "
                            f"does not match the vendor's PAN ({primary_pan})."
                        ),
                    )
                )

    # 3. Entity Type Consistency (X_ENTITY_MISMATCH)
    if primary_pan:
        pan_entity = entity_type_from_pan(primary_pan)
        if pan_entity and pan_entity != vendor_entity_type.upper():
            penalty += x_rules.get("entity_mismatch_penalty", 20)
            flags.append(
                RuleFlag(
                    rule_id="X_ENTITY_MISMATCH",
                    severity="MEDIUM",
                    message=(
                        f"PAN '{primary_pan}' indicates entity type '{pan_entity}', "
                        f"which conflicts with declared vendor type '{vendor_entity_type}'."
                    ),
                )
            )

    # 4. Cross-Document Name Consistency (X_NAME_MISMATCH)
    mismatched_docs = []
    for doc_type, extracted_name in doc_names:
        matched, score = names_match(vendor_legal_name, extracted_name, threshold=threshold)
        if not matched:
            mismatched_docs.append(f"{doc_type}: '{extracted_name}' ({score}% match)")

    if mismatched_docs:
        unique_mismatches = list(dict.fromkeys(mismatched_docs))
        penalty += x_rules.get("name_mismatch_penalty", 25)
        flags.append(
            RuleFlag(
                rule_id="X_NAME_MISMATCH",
                severity="HIGH",
                message=(
                    f"Name mismatch against declared vendor '{vendor_legal_name}': "
                    f"{'; '.join(unique_mismatches)}."
                ),
            )
        )

    return flags, penalty
