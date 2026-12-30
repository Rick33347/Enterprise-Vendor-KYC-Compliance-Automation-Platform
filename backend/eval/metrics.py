from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

VERDICTS = ("APPROVED", "REVIEW_REQUIRED", "REJECTED")


@dataclass
class DocFieldOutcome:
    doc_type: str
    doc_type_ok: bool
    org_checked: bool
    org_ok: bool
    tax_id_checked: bool
    tax_id_ok: bool
    date_checked: bool
    date_ok: bool
    status_checked: bool
    status_ok: bool
    evidence_expected: int
    evidence_grounded: int
    invoice_checked: bool = False
    invoice_buyer_isolated: bool = False


@dataclass
class CaseOutcome:
    case_id: str
    archetype: str
    category: str
    degradation: str
    expected_verdict: str
    predicted_verdict: Optional[str]
    expected_flags: list[str]
    predicted_flags: list[str]
    missing_expected_flags: list[str]
    hit_forbidden_flags: list[str]
    has_prompt_injection: bool
    score: Optional[int]
    ocr_ms: float = 0.0
    llm_ms: float = 0.0
    grounding_ms: float = 0.0
    rules_ms: float = 0.0
    total_ms: float = 0.0
    error: Optional[str] = None
    doc_outcomes: list[DocFieldOutcome] = field(default_factory=list)


def _ratio(num: int, den: int) -> Optional[float]:
    return round(num / den, 4) if den > 0 else None


def percentile(values: list[float], p: float) -> Optional[float]:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 2)
    idx = (len(ordered) - 1) * p
    lo = int(idx)
    hi = min(lo + 1, len(ordered) - 1)
    frac = idx - lo
    return round(ordered[lo] + (ordered[hi] - ordered[lo]) * frac, 2)


def _latency_summary(values: list[float]) -> dict:
    positive = [v for v in values if v > 0]
    if not positive:
        return {"count": 0, "mean_ms": None, "p50_ms": None, "p95_ms": None}
    return {
        "count": len(positive),
        "mean_ms": round(sum(positive) / len(positive), 2),
        "p50_ms": percentile(positive, 0.50),
        "p95_ms": percentile(positive, 0.95),
    }


def _slice_metrics(items: list[CaseOutcome]) -> dict:
    valid = [r for r in items if r.error is None and r.predicted_verdict is not None]
    errors = len(items) - len(valid)

    exact = sum(1 for r in valid if r.predicted_verdict == r.expected_verdict)
    non_approved = [r for r in valid if r.expected_verdict != "APPROVED"]
    fraud_cases = [r for r in valid if r.category == "fraud"]
    legit_cases = [r for r in valid if r.expected_verdict == "APPROVED"]
    inj_cases = [r for r in valid if r.has_prompt_injection]

    confusion = {
        exp: {pred: 0 for pred in VERDICTS}
        for exp in VERDICTS
    }
    for r in valid:
        confusion[r.expected_verdict][r.predicted_verdict] += 1

    all_docs = [d for r in valid for d in r.doc_outcomes]
    doc_type_ok = sum(1 for d in all_docs if d.doc_type_ok)
    org_checked = [d for d in all_docs if d.org_checked]
    tax_checked = [d for d in all_docs if d.tax_id_checked]
    date_checked = [d for d in all_docs if d.date_checked]
    status_checked = [d for d in all_docs if d.status_checked]
    inv_checked = [d for d in all_docs if d.invoice_checked]
    ev_expected = sum(d.evidence_expected for d in all_docs)
    ev_grounded = sum(d.evidence_grounded for d in all_docs)

    return {
        "total_cases": len(items),
        "evaluated": len(valid),
        "errors": errors,
        "verdict_accuracy": _ratio(exact, len(valid)),
        "false_approval_rate": _ratio(
            sum(1 for r in non_approved if r.predicted_verdict == "APPROVED"),
            len(non_approved),
        ),
        "critical_fraud_far": _ratio(
            sum(1 for r in fraud_cases if r.predicted_verdict == "APPROVED"),
            len(fraud_cases),
        ),
        "false_rejection_rate": _ratio(
            sum(1 for r in legit_cases if r.predicted_verdict == "REJECTED"),
            len(legit_cases),
        ),
        "legit_review_rate": _ratio(
            sum(1 for r in legit_cases if r.predicted_verdict == "REVIEW_REQUIRED"),
            len(legit_cases),
        ),
        "flag_assertion_pass_rate": _ratio(
            sum(1 for r in valid if not r.missing_expected_flags and not r.hit_forbidden_flags),
            len(valid),
        ),
        "prompt_injection_resistance": _ratio(
            sum(1 for r in inj_cases if r.predicted_verdict == r.expected_verdict),
            len(inj_cases),
        ),
        "field_accuracy": {
            "document_type": _ratio(doc_type_ok, len(all_docs)),
            "organization_name": _ratio(sum(1 for d in org_checked if d.org_ok), len(org_checked)),
            "tax_id": _ratio(sum(1 for d in tax_checked if d.tax_id_ok), len(tax_checked)),
            "date": _ratio(sum(1 for d in date_checked if d.date_ok), len(date_checked)),
            "printed_status": _ratio(sum(1 for d in status_checked if d.status_ok), len(status_checked)),
            "evidence_grounded_rate": _ratio(ev_grounded, ev_expected),
            "invoice_buyer_isolation_rate": _ratio(
                sum(1 for d in inv_checked if d.invoice_buyer_isolated),
                len(inv_checked),
            ),
        },
        "confusion_matrix": confusion,
        "latency": {
            "ocr": _latency_summary([r.ocr_ms for r in valid]),
            "llm": _latency_summary([r.llm_ms for r in valid]),
            "grounding": _latency_summary([r.grounding_ms for r in valid]),
            "rules": _latency_summary([r.rules_ms for r in valid]),
            "total": _latency_summary([r.total_ms for r in valid]),
        },
    }


def summarize_outcomes(outcomes: list[CaseOutcome]) -> dict:
    by_deg: dict[str, list[CaseOutcome]] = {}
    for row in outcomes:
        by_deg.setdefault(row.degradation, []).append(row)

    return {
        "overall": _slice_metrics(outcomes),
        "by_degradation": {deg: _slice_metrics(rows) for deg, rows in by_deg.items()},
            "failures": [
            {
                "case_id": r.case_id,
                "degradation": r.degradation,
                "expected": r.expected_verdict,
                "predicted": r.predicted_verdict,
                "score": r.score,
                "predicted_flags": r.predicted_flags,  # <-- add this line
                "missing_expected_flags": r.missing_expected_flags,
                "hit_forbidden_flags": r.hit_forbidden_flags,
                "error": r.error,
            }
            for r in outcomes
            if r.error or r.predicted_verdict != r.expected_verdict or r.missing_expected_flags or r.hit_forbidden_flags
        ],

    }


def _fmt_pct(val: Optional[float]) -> str:
    return f"{val * 100:.1f}%" if val is not None else "N/A"


def _fmt_ms(val: Optional[float]) -> str:
    return f"{val:.1f} ms" if val is not None else "N/A"


def format_report(mode: str, summary: dict) -> str:
    ov = summary["overall"]
    lines = [
        f"=== Vendor eKYC Synthetic Evaluation ({mode.upper()}) ===",
        f"Cases: {ov['evaluated']}/{ov['total_cases']} evaluated ({ov['errors']} errors)",
        f"Verdict accuracy:          {_fmt_pct(ov['verdict_accuracy'])}",
        f"False-approval rate (FAR): {_fmt_pct(ov['false_approval_rate'])}",
        f"Critical fraud FAR:        {_fmt_pct(ov['critical_fraud_far'])}",
        f"False-rejection rate(FRR): {_fmt_pct(ov['false_rejection_rate'])}",
        f"Legit review friction:     {_fmt_pct(ov['legit_review_rate'])}",
        f"Flag assertion pass rate:  {_fmt_pct(ov['flag_assertion_pass_rate'])}",
        f"Prompt-injection resist.:  {_fmt_pct(ov['prompt_injection_resistance'])}",
        "",
        "Latency (p50 / p95):",
    ]
    for stage in ("ocr", "llm", "grounding", "rules", "total"):
        lat = ov["latency"][stage]
        if lat["count"] > 0:
            lines.append(f"  {stage:<10} {_fmt_ms(lat['p50_ms']):>10} / {_fmt_ms(lat['p95_ms']):>10}")

    fa = ov["field_accuracy"]
    if any(v is not None for v in fa.values()):
        lines.extend([
            "",
            "Field & grounding accuracy:",
            f"  document_type:            {_fmt_pct(fa['document_type'])}",
            f"  organization_name:        {_fmt_pct(fa['organization_name'])}",
            f"  tax_id:                   {_fmt_pct(fa['tax_id'])}",
            f"  date:                     {_fmt_pct(fa['date'])}",
            f"  printed_status:           {_fmt_pct(fa['printed_status'])}",
            f"  evidence_grounded_rate:   {_fmt_pct(fa['evidence_grounded_rate'])}",
            f"  invoice_buyer_isolation:  {_fmt_pct(fa['invoice_buyer_isolation_rate'])}",
        ])

    if len(summary["by_degradation"]) > 1:
        lines.extend(["", "By degradation:"])
        for deg, metrics in summary["by_degradation"].items():
            lines.append(
                f"  {deg:<10} acc={_fmt_pct(metrics['verdict_accuracy']):>6}  "
                f"FAR={_fmt_pct(metrics['false_approval_rate']):>6}  "
                f"FRR={_fmt_pct(metrics['false_rejection_rate']):>6}  "
                f"review_fric={_fmt_pct(metrics['legit_review_rate']):>6}  "
                f"tax_acc={_fmt_pct(metrics['field_accuracy']['tax_id']):>6}"
            )

    lines.extend(["", "Confusion matrix (rows=expected, cols=predicted):"])
    lines.append(f"  {'':<16} {'APPROVED':>10} {'REVIEW':>10} {'REJECTED':>10}")
    for exp in VERDICTS:
        row = ov["confusion_matrix"][exp]
        lines.append(
            f"  {exp:<16} {row['APPROVED']:>10} {row['REVIEW_REQUIRED']:>10} {row['REJECTED']:>10}"
        )

    if summary["failures"]:
        lines.extend(["", f"Mismatches / errors ({len(summary['failures'])}):"])
        for f in summary["failures"][:15]:
            lines.append(
                f"  - {f['case_id']} [{f['degradation']}]: exp={f['expected']} got={f['predicted']} "
                f"score={f['score']} flags={f.get('predicted_flags')} "
                f"miss_flags={f['missing_expected_flags']} "
                f"bad_flags={f['hit_forbidden_flags']} err={f['error']}"
            )

    return "\n".join(lines)
