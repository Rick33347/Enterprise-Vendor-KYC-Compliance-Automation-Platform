from dataclasses import dataclass, field
import re
from typing import Optional

from rapidfuzz import fuzz

from app.schemas.extraction import (
    RuleFlag,
    resolve_organization_name,
    resolve_primary_tax_id,
)
from app.services.verification_service import (
    GSTIN_REGEX,
    LEGAL_SUFFIXES,
    PAN_REGEX,
    SUFFIXES,
    entity_type_from_pan,
    find_gstin_repair_candidates,
    gstin_checksum_valid,
    norm_name,
    pan_from_gstin,
)

# Invoices carry buyer+supplier IDs and cancelled cheques prominently show the bank name,
# so both are excluded from vendor-identity and name matching.
NON_IDENTITY_DOC_TYPES = {"INVOICE", "CANCELLED_CHEQUE"}


@dataclass
class CrossDocResult:
    flags: list[RuleFlag] = field(default_factory=list)
    penalty: int = 0
    repaired_tax_ids: dict[int, str] = field(default_factory=dict)


def normalize_doc_type(raw_doc_type: str | None) -> str:
    """Map free-text or enum document types into canonical categories with strict precedence."""
    d = (raw_doc_type or "").strip().lower()
    if "invoice" in d:
        return "INVOICE"
    if any(k in d for k in ("cheque", "check")):
        return "CANCELLED_CHEQUE"
    if "bank statement" in d:
        return "BANK_STATEMENT"
    if any(k in d for k in ("udyam", "msme")):
        return "UDYAM"
    if "partnership deed" in d:
        return "PARTNERSHIP_DEED"
    if "shop and establishment" in d or "shop & establishment" in d:
        return "SHOP_ESTABLISHMENT"
    if any(k in d for k in ("gst", "goods and services tax")):
        return "GST"
    if re.search(r"\bpan\b", d) or "permanent account number" in d:
        return "PAN"
    if any(k in d for k in ("incorporation", "cin", "coi")):
        return "INCORPORATION"
    if any(k in d for k in ("trade", "license", "licence")):
        return "TRADE_LICENSE"
    if "contract" in d:
        return "CONTRACT"
    return "OTHER"


def doc_satisfies_checklist(doc: dict) -> bool:
    """Require format-valid GSTIN/PAN before GST or PAN documents satisfy checklist credit."""
    doc_type = doc.get("doc_type")
    ext = doc.get("extracted") or {}
    if doc_type == "GST":
        tid = resolve_primary_tax_id(ext, doc_type)
        return bool(tid and GSTIN_REGEX.match(tid))
    if doc_type == "PAN":
        tid = resolve_primary_tax_id(ext, doc_type)
        return bool(tid and PAN_REGEX.match(tid))
    return True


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


def _constitution_family(name: str) -> Optional[str]:
    """Detect explicit LLP vs corporate constitution to catch 'Pvt Ltd' vs 'LLP' conflicts."""
    tokens = set(norm_name(name).split())
    if "LLP" in tokens:
        return "LLP"
    if tokens & {"PRIVATE", "LIMITED", "OPC"}:
        return "COMPANY"
    return None


def names_match(a: str, b: str, threshold: int = 88) -> tuple[bool, int]:
    core_a = _core_name(a)
    core_b = _core_name(b)
    if not core_a or not core_b:
        return False, 0
    sort_score = int(fuzz.token_sort_ratio(core_a, core_b))
    compact_score = int(fuzz.ratio(_compact_name(a), _compact_name(b)))
    score = max(sort_score, compact_score)
    return score >= threshold, score


def _char_diff(a: str, b: str) -> int:
    return sum(x != y for x, y in zip(a, b)) + abs(len(a) - len(b))


def _ocr_confidence_of(ev: Optional[dict]) -> Optional[float]:
    if not ev or not isinstance(ev, dict):
        return None
    if ev.get("source") == "pdf_text":
        return 1.0
    if ev.get("source") != "ocr":
        return None
    try:
        return float(ev["ocr_confidence"])
    except (KeyError, TypeError, ValueError):
        return 0.0


def evaluate_cross_document_case(
    vendor_legal_name: str,
    vendor_entity_type: str,
    documents: list[dict],
    policy: dict,
) -> CrossDocResult:
    """
    Runs cross-document consistency checks and returns structured flags plus any
    auto-repaired GSTINs keyed by document_id (no message-text parsing).
    """
    x_rules = policy.get("rules", {}).get("cross_document_rules", {})
    if not x_rules.get("enabled", True):
        return CrossDocResult()

    flags: list[RuleFlag] = []
    penalty = 0
    repaired_tax_ids: dict[int, str] = {}
    threshold = x_rules.get("name_match_threshold", 88)
    max_unconfirmed_pan_diff = int(x_rules.get("max_unconfirmed_pan_diff", 1))
    knockout_min_ocr_conf = float(x_rules.get("knockout_min_ocr_confidence", 0.85))

    # 1. Checklist completeness (X_MISSING_REQUIRED_DOC) — requires valid GSTIN/PAN
    required_map = policy.get("required_documents", {})
    required_docs = required_map.get(vendor_entity_type.upper(), [])
    received_types = {
        doc["doc_type"] for doc in documents if doc_satisfies_checklist(doc)
    }

    missing_docs = [req for req in required_docs if req not in received_types]
    if missing_docs:
        p = int(x_rules.get("missing_required_doc_penalty", 15)) * len(missing_docs)
        penalty += p
        flags.append(
            RuleFlag(
                rule_id="X_MISSING_REQUIRED_DOC",
                severity="MEDIUM",
                message=(
                    f"Missing required document(s) for {vendor_entity_type}: "
                    f"{', '.join(missing_docs)}."
                ),
                penalty=p,
            )
        )

    # Collect extracted identifiers & names across identity documents
    pan_entries: list[tuple[Optional[int], str, Optional[dict]]] = []
    gst_entries: list[tuple[Optional[int], str, Optional[dict]]] = []
    doc_names: list[tuple[Optional[int], str, str]] = []

    for doc in documents:
        doc_id = doc.get("id")
        doc_type = doc["doc_type"]
        ext = doc["extracted"] or {}
        ev_map = ext.get("_evidence") or {}
        tax_ev = ev_map.get("tax_id")

        if doc_type in NON_IDENTITY_DOC_TYPES:
            continue

        org_name = resolve_organization_name(ext)
        if org_name:
            doc_names.append((doc_id, doc_type, org_name))

        tax_id = resolve_primary_tax_id(ext, doc_type) or ""
        if PAN_REGEX.match(tax_id):
            pan_entries.append((doc_id, tax_id, tax_ev))
        elif GSTIN_REGEX.match(tax_id):
            gst_entries.append((doc_id, tax_id, tax_ev))

    primary_pan_id, primary_pan, primary_pan_ev = (
        pan_entries[0] if pan_entries else (None, None, None)
    )

    # 2. Tier 1 GSTIN Auto-Repair + Corroborated PAN-GSTIN Cross-Match
    for gst_doc_id, gstin, gst_ev in gst_entries:
        effective_gstin = gstin
        if not gstin_checksum_valid(gstin) and primary_pan:
            candidates = find_gstin_repair_candidates(gstin)
            pan_matched = [c for c in candidates if pan_from_gstin(c) == primary_pan]
            if len(pan_matched) == 1:
                effective_gstin = pan_matched[0]
                if gst_doc_id is not None:
                    repaired_tax_ids[gst_doc_id] = effective_gstin
                flags.append(
                    RuleFlag(
                        rule_id="L2_GSTIN_AUTOCORRECTED",
                        severity="LOW",
                        message=(
                            f"GSTIN '{gstin}' failed checksum but was auto-repaired to "
                            f"'{effective_gstin}' (single OCR-swap match with vendor PAN '{primary_pan}')."
                        ),
                        evidence={
                            "document_id": gst_doc_id,
                            "repaired_from": gstin,
                            "repaired_to": effective_gstin,
                            "confirmed_by_pan": primary_pan,
                            "gst_evidence": gst_ev,
                            "pan_evidence": primary_pan_ev,
                        },
                        penalty=0,
                    )
                )

        if primary_pan:
            embedded_pan = pan_from_gstin(effective_gstin)
            if embedded_pan and embedded_pan != primary_pan:
                diff = _char_diff(embedded_pan, primary_pan)
                gst_conf = _ocr_confidence_of(gst_ev)
                pan_conf = _ocr_confidence_of(primary_pan_ev)

                low_ocr = (
                    (gst_conf is not None and gst_conf < knockout_min_ocr_conf)
                    or (pan_conf is not None and pan_conf < knockout_min_ocr_conf)
                )
                is_corroborated = (diff > max_unconfirmed_pan_diff) and (not low_ocr)

                p = int(x_rules.get("pan_gstin_mismatch_penalty", 50))
                penalty += p
                evidence_payload = {
                    "gst_document_id": gst_doc_id,
                    "pan_document_id": primary_pan_id,
                    "gstin": effective_gstin,
                    "embedded_pan": embedded_pan,
                    "pan": primary_pan,
                    "char_diff": diff,
                    "gst_ocr_confidence": gst_conf,
                    "pan_ocr_confidence": pan_conf,
                    "corroborated": is_corroborated,
                    "gst_evidence": gst_ev,
                    "pan_evidence": primary_pan_ev,
                }

                if is_corroborated:
                    flags.append(
                        RuleFlag(
                            rule_id="X_PAN_GSTIN_MISMATCH",
                            severity="HIGH",
                            message=(
                                f"PAN embedded in GSTIN '{effective_gstin}' ({embedded_pan}) "
                                f"does not match the vendor's PAN ({primary_pan})."
                            ),
                            evidence=evidence_payload,
                            penalty=p,
                        )
                    )
                else:
                    reason = (
                        f"only {diff} character difference (plausible PAN OCR misread)"
                        if diff <= max_unconfirmed_pan_diff
                        else f"OCR confidence below {knockout_min_ocr_conf * 100:.0f}% on source ID"
                    )
                    flags.append(
                        RuleFlag(
                            rule_id="X_PAN_GSTIN_UNCONFIRMED_MISMATCH",
                            severity="HIGH",
                            message=(
                                f"PAN embedded in GSTIN '{effective_gstin}' ({embedded_pan}) "
                                f"differs from vendor PAN ({primary_pan}), routed to manual review "
                                f"because {reason}."
                            ),
                            evidence=evidence_payload,
                            penalty=p,
                        )
                    )

    # 3. Entity Type Consistency (PAN 4th char + explicit LLP vs Company legal-form check)
    if primary_pan:
        pan_entity = entity_type_from_pan(primary_pan)
        if pan_entity and pan_entity != vendor_entity_type.upper():
            p = int(x_rules.get("entity_mismatch_penalty", 20))
            penalty += p
            flags.append(
                RuleFlag(
                    rule_id="X_ENTITY_MISMATCH",
                    severity="MEDIUM",
                    message=(
                        f"PAN '{primary_pan}' indicates entity type '{pan_entity}', "
                        f"which conflicts with declared vendor type '{vendor_entity_type}'."
                    ),
                    evidence={
                        "pan_document_id": primary_pan_id,
                        "pan": primary_pan,
                        "pan_evidence": primary_pan_ev,
                    },
                    penalty=p,
                )
            )

    vendor_form = _constitution_family(vendor_legal_name)
    mismatched_docs: list[str] = []
    constitution_conflicts: list[str] = []
    matched_vendor_count = 0

    for _, doc_type, extracted_name in doc_names:
        matched, score = names_match(vendor_legal_name, extracted_name, threshold=threshold)
        if matched:
            matched_vendor_count += 1
            doc_form = _constitution_family(extracted_name)
            if vendor_form and doc_form and vendor_form != doc_form:
                constitution_conflicts.append(
                    f"{doc_type}: '{extracted_name}' ({doc_form} vs declared {vendor_form})"
                )
        else:
            mismatched_docs.append(f"{doc_type}: '{extracted_name}' ({score}% match)")

    if constitution_conflicts:
        unique_conflicts = list(dict.fromkeys(constitution_conflicts))
        p = int(x_rules.get("entity_mismatch_penalty", 20))
        penalty += p
        flags.append(
            RuleFlag(
                rule_id="X_ENTITY_MISMATCH",
                severity="MEDIUM",
                message=(
                    f"Legal constitution mismatch against declared vendor '{vendor_legal_name}': "
                    f"{'; '.join(unique_conflicts)}."
                ),
                penalty=p,
            )
        )

    # 4. Cross-Document Name Consistency (X_NAME_MISMATCH + X_IDENTITY_SWAP_SUSPECTED)
    if mismatched_docs:
        unique_mismatches = list(dict.fromkeys(mismatched_docs))
        p = int(x_rules.get("name_mismatch_penalty", 25))
        penalty += p
        flags.append(
            RuleFlag(
                rule_id="X_NAME_MISMATCH",
                severity="HIGH",
                message=(
                    f"Name mismatch against declared vendor '{vendor_legal_name}': "
                    f"{'; '.join(unique_mismatches)}."
                ),
                penalty=p,
            )
        )

    if len(doc_names) >= 2 and matched_vendor_count == 0:
        first_name = doc_names[0][2]
        docs_agree = all(
            names_match(first_name, other_name, threshold=threshold)[0]
            for _, _, other_name in doc_names[1:]
        )
        if docs_agree:
            swap_penalty = int(x_rules.get("identity_swap_penalty", 25))
            penalty += swap_penalty
            flags.append(
                RuleFlag(
                    rule_id="X_IDENTITY_SWAP_SUSPECTED",
                    severity="HIGH",
                    message=(
                        f"Possible identity swap: none of the {len(doc_names)} identity documents "
                        f"match declared vendor '{vendor_legal_name}', but they agree on "
                        f"'{first_name}'."
                    ),
                    evidence={
                        "declared_vendor": vendor_legal_name,
                        "consensus_name": first_name,
                        "document_ids": [d_id for d_id, _, _ in doc_names if d_id is not None],
                        "document_count": len(doc_names),
                    },
                    penalty=swap_penalty,
                )
            )

    return CrossDocResult(
        flags=flags,
        penalty=penalty,
        repaired_tax_ids=repaired_tax_ids,
    )


def evaluate_cross_document_rules(
    vendor_legal_name: str,
    vendor_entity_type: str,
    documents: list[dict],
    policy: dict,
) -> tuple[list[RuleFlag], int]:
    """Backward-compatible wrapper returning (flags, total_penalty)."""
    result = evaluate_cross_document_case(
        vendor_legal_name=vendor_legal_name,
        vendor_entity_type=vendor_entity_type,
        documents=documents,
        policy=policy,
    )
    return result.flags, result.penalty
