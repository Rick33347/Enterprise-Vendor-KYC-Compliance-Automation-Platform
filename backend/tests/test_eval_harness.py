from eval.generators import (
    DEGRADATION_MODES,
    apply_degradation,
    generate_benchmark_cases,
    render_document_image,
)
from eval.metrics import percentile
from eval.run_eval import run_benchmark


def test_rules_benchmark_clean_has_zero_far_and_frr():
    summary, _ = run_benchmark(mode="rules", repeats=3, seed=42, degradations=["clean"])
    ov = summary["overall"]
    assert ov["total_cases"] == 48
    assert ov["errors"] == 0
    assert ov["verdict_accuracy"] == 1.0
    assert ov["false_approval_rate"] == 0.0
    assert ov["critical_fraud_far"] == 0.0
    assert ov["false_rejection_rate"] == 0.0
    assert ov["flag_assertion_pass_rate"] == 1.0
    assert ov["prompt_injection_resistance"] == 1.0


def test_degraded_ocr_confidence_never_auto_approves_or_falsely_rejects():
    summary, outcomes = run_benchmark(mode="rules", repeats=1, seed=7, degradations=["blur"])
    ov = summary["overall"]
    assert ov["false_approval_rate"] == 0.0
    assert ov["false_rejection_rate"] == 0.0
    legit_rows = [r for r in outcomes if r.expected_verdict == "APPROVED"]
    assert legit_rows and all(r.predicted_verdict == "REVIEW_REQUIRED" for r in legit_rows)


def test_renderer_and_all_degradations_produce_valid_images():
    case = generate_benchmark_cases(repeats=1, seed=1)[0]
    img = render_document_image(case.docs[0])
    assert img.size == (1200, 680)
    for mode in DEGRADATION_MODES:
        out, ext = apply_degradation(img, mode, seed=1)
        assert out.size == (1200, 680)
        assert ext in (".png", ".jpg")


def test_percentile_math_handles_empty_and_sorted_values():
    assert percentile([], 0.5) is None
    assert percentile([10.0], 0.95) == 10.0
    assert percentile([10.0, 20.0, 30.0, 40.0], 0.50) == 25.0
