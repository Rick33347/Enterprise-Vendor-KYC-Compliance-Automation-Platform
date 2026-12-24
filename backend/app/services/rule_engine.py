import json
import re
from datetime import datetime
from pathlib import Path

from app.schemas.extraction import ComplianceReport, DocumentExtraction, RuleFlag
from app.services.verification_service import screen_sanctions, verify_tax_registry

POLICY_PATH = Path(__file__).resolve().parent.parent / "config" / "policy.json"


def load_policy() -> dict:
    """Load compliance rules dynamically from policy.json."""
    with open(POLICY_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def evaluate_compliance(extracted: DocumentExtraction) -> ComplianceReport:
    policy = load_policy()
    rules = policy["rules"]

    score = policy.get("base_score", 100)
    flags: list[RuleFlag] = []

    # ---------------------------------------------------------
    # LAYER 1: Document Hygiene & Triage
    # ---------------------------------------------------------

    # 1. AI Extraction Confidence Rule
    conf_rule = rules.get("confidence", {})
    if conf_rule.get("enabled", True):
        conf = extracted.confidence_score
        if conf < conf_rule["critical_low"]:
            score -= conf_rule["high_penalty"]
            flags.append(
                RuleFlag(
                    rule_id="LOW_AI_CONFIDENCE",
                    severity="HIGH",
                    message=(
                        f"AI extraction confidence ({conf}%) is below the critical "
                        f"threshold of {conf_rule['critical_low']}%. Manual verification required."
                    ),
                )
            )
        elif conf < conf_rule["min_acceptable"]:
            score -= conf_rule["medium_penalty"]
            flags.append(
                RuleFlag(
                    rule_id="MODERATE_AI_CONFIDENCE",
                    severity="MEDIUM",
                    message=(
                        f"AI extraction confidence ({conf}%) is below the policy "
                        f"target of {conf_rule['min_acceptable']}%."
                    ),
                )
            )

    # 2. Organization / Entity Presence Rule
    org_rule = rules.get("organization_presence", {})
    if org_rule.get("enabled", True):
        if not extracted.organization_name or not extracted.organization_name.strip():
            score -= org_rule["penalty"]
            flags.append(
                RuleFlag(
                    rule_id="MISSING_ORGANIZATION",
                    severity="HIGH",
                    message="No vendor or organization name could be identified in the document.",
                )
            )

    # 3. Approved KYC Document Type Whitelist Rule
    doc_rule = rules.get("approved_document_types", {})
    if doc_rule.get("enabled", True):
        doc_type = (extracted.document_type or "").strip().lower()
        whitelist = [item.lower() for item in doc_rule.get("whitelist", [])]
        is_approved_type = any(allowed in doc_type for allowed in whitelist)

        if not is_approved_type:
            score -= doc_rule["penalty"]
            flags.append(
                RuleFlag(
                    rule_id="UNAPPROVED_DOC_TYPE",
                    severity="HIGH",
                    message=(
                        f"Document type '{extracted.document_type}' is not in the "
                        f"approved KYC policy whitelist."
                    ),
                )
            )

    # 4. Document Date Freshness Rule
    date_rule = rules.get("date_freshness", {})
    if date_rule.get("enabled", True):
        current_year = datetime.now().year
        max_age = date_rule["max_age_years"]
        years_found = []

        for date_str in extracted.important_dates or []:
            matches = re.findall(r"\b(19\d{2}|20\d{2})\b", str(date_str))
            years_found.extend(int(y) for y in matches)

        if not years_found:
            score -= date_rule["missing_date_penalty"]
            flags.append(
                RuleFlag(
                    rule_id="MISSING_DATES",
                    severity="LOW",
                    message="No verifiable dates were found to confirm document freshness.",
                )
            )
        else:
            most_recent_year = max(years_found)
            if current_year - most_recent_year > max_age:
                score -= date_rule["stale_penalty"]
                flags.append(
                    RuleFlag(
                        rule_id="STALE_DOCUMENT",
                        severity="MEDIUM",
                        message=(
                            f"Most recent document year ({most_recent_year}) exceeds "
                            f"the maximum policy age of {max_age} years."
                        ),
                    )
                )

    # ---------------------------------------------------------
    # LAYER 2: External Tax / Corporate Registry Verification
    # ---------------------------------------------------------
    reg_rule = rules.get("tax_registry_verification", {})
    if reg_rule.get("enabled", True):
        reg_result = verify_tax_registry(extracted.tax_id, extracted.document_type)
        reg_status = reg_result["status"]

        if reg_status == "MISSING":
            score -= reg_rule["missing_penalty"]
            flags.append(
                RuleFlag(
                    rule_id="L2_MISSING_REGISTRY_ID",
                    severity="LOW",
                    message=reg_result["detail"],
                )
            )
        elif reg_status == "CHECKSUM_FAIL":
            score -= reg_rule.get("checksum_fail_penalty", 25)
            flags.append(
                RuleFlag(
                    rule_id="L2_GSTIN_CHECKSUM_FAIL",
                    severity="HIGH",
                    message=reg_result["detail"],
                )
            )
        elif reg_status == "INVALID_FORMAT":
            score -= reg_rule["invalid_format_penalty"]
            flags.append(
                RuleFlag(
                    rule_id="L2_INVALID_REGISTRY_ID",
                    severity="MEDIUM",
                    message=reg_result["detail"],
                )
            )
        elif reg_status == "CANCELLED":
            score -= reg_rule["cancelled_penalty"]
            flags.append(
                RuleFlag(
                    rule_id="L2_CANCELLED_REGISTRY_ID",
                    severity="HIGH",
                    message=reg_result["detail"],
                )
            )

    # ---------------------------------------------------------
    # LAYER 3: Risk & Sanctions Screening
    # ---------------------------------------------------------
    sanctions_rule = rules.get("sanctions_screening", {})
    if sanctions_rule.get("enabled", True):
        screen_result = screen_sanctions(extracted.organization_name)
        if screen_result["hit"]:
            score -= sanctions_rule["hit_penalty"]
            flags.append(
                RuleFlag(
                    rule_id="L3_SANCTIONS_MATCH",
                    severity="HIGH",
                    message=(
                        f"Organization '{extracted.organization_name}' matched a "
                        f"sanctions/defaulter watchlist entry ('{screen_result['matched_term']}')."
                    ),
                )
            )

    # Clamp score between 0 and 100
    score = max(0, min(100, score))

    # Knockout (hard-stop) & forced-review rules override score
    knockout_set = set(policy.get("knockout_rules", []))
    review_set = set(policy.get("review_required_rules", []))

    knockout_triggered = [f.rule_id for f in flags if f.rule_id in knockout_set]
    review_triggered = [f.rule_id for f in flags if f.rule_id in review_set]

    if knockout_triggered:
        status = "REJECTED"
    else:
        thresholds = policy["verdict_thresholds"]
        if score >= thresholds["approved_min_score"]:
            status = "REVIEW_REQUIRED" if review_triggered else "APPROVED"
        elif score >= thresholds["review_min_score"]:
            status = "REVIEW_REQUIRED"
        else:
            status = "REJECTED"

    return ComplianceReport(
        status=status,
        compliance_score=score,
        knockout_triggered=knockout_triggered,
        flags=flags,
        extracted_data=extracted,
    )
