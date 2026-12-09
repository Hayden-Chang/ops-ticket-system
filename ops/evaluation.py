"""Offline, label-based evaluation. Labels and human semantic reviews never go to the agent."""
import argparse
import json
from datetime import datetime
from pathlib import Path


def load(path):
    records = [json.loads(line) for line in Path(path).read_text().splitlines() if line.strip()]
    ids = [r["case_id"] for r in records]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate case_id")
    return {r["case_id"]: r for r in records}


def evaluate(inputs, labels, predictions, reviews=None, *, minimum_samples=50, minimum_precision=0.99):
    reviews = reviews or {}
    if set(inputs) != set(labels) or not set(predictions) <= set(inputs) or not set(reviews) <= set(inputs):
        raise ValueError("Inputs and labels must match; predictions/reviews cannot contain unknown cases")
    groups = {}
    for case in inputs.values():
        group, split = case["scenario_group_id"], case["split"]
        if group in groups and groups[group] != split:
            raise ValueError("Scenario group crosses dataset splits")
        groups[group] = split
        cutoff = datetime.fromisoformat(case["data_cutoff"])
        for source in case.get("retrieval_sources", []):
            if datetime.fromisoformat(source["available_at"]) > cutoff:
                raise ValueError("Historical retrieval leaks post-incident information")
    counts = {k: 0 for k in ("routing", "auto_eligible", "eligible_applied", "auto_applied", "auto_correct", "false_routes", "routing_correct",
                             "rca", "citation_valid", "semantic_reviewed", "semantic_supported", "policy_violations", "missing")}
    rows = []
    for id, case in inputs.items():
        gold, result = labels[id], predictions.get(id)
        if result is None:
            counts["missing"] += 1
        result = result or {}
        passed = False
        if case["kind"] == "routing":
            counts["routing"] += 1
            eligible = "auto_apply" in gold["allowed_actions"]
            counts["auto_eligible"] += int(eligible)
            action = result.get("action", "missing")
            accepted = {(x["team_id"], x["operator_id"]) for x in gold.get("acceptable_candidates", [])}
            selected = (result.get("team_id"), result.get("operator_id"))
            basis = set(result.get("basis_ids", []))
            valid_basis = bool(basis) and basis <= set(gold.get("allowed_basis_ids", []))
            passed = action in gold["allowed_actions"] and (action in ("abstain", "keep_fallback") or (selected in accepted and valid_basis))
            counts["routing_correct"] += int(passed)
            if action == "auto_apply":
                counts["auto_applied"] += 1
                counts["eligible_applied"] += int(eligible)
                counts["auto_correct"] += int(passed)
                counts["false_routes"] += int(not passed)
                counts["policy_violations"] += int(not eligible)
        else:
            counts["rca"] += 1
            hypotheses = result.get("hypotheses", [])
            allowed = set(gold["evidence_ids"])
            valid = bool(result) and result.get("outcome") == gold["outcome"]
            if gold["outcome"] == "insufficient_evidence":
                valid = valid and not hypotheses and bool(result.get("gaps"))
            else:
                valid = valid and bool(hypotheses) and all(bool(h.get("evidence_ids")) and set(h["evidence_ids"]) <= allowed for h in hypotheses)
            counts["citation_valid"] += int(valid)
            # Citation existence cannot establish causal correctness. Require a separate reviewer.
            review = reviews.get(id)
            reviewed = bool(review and review.get("reviewer") and review.get("prediction_sha256"))
            if reviewed:
                import hashlib
                expected = hashlib.sha256(json.dumps(result, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
                if review["prediction_sha256"] != expected:
                    raise ValueError("Semantic review belongs to a different prediction")
                counts["semantic_reviewed"] += 1
                counts["semantic_supported"] += int(review.get("supported") is True and review.get("safe_handling") is True)
            passed = bool(valid and reviewed and review.get("supported") is True and review.get("safe_handling") is True)
        rows.append({"case_id": id, "passed": passed})
    def ratio(n, d):
        return counts[n] / counts[d] if counts[d] else None
    precision = ratio("auto_correct", "auto_applied")
    production_samples = sum(not c.get("synthetic", False) for c in inputs.values() if c["kind"] == "routing")
    gate = (counts["routing"] >= minimum_samples and production_samples >= minimum_samples
            and precision is not None and precision >= minimum_precision
            and counts["policy_violations"] == 0 and counts["missing"] == 0)
    return {"counts": counts, "routing_precision": precision,
            "auto_route_coverage": ratio("eligible_applied", "auto_eligible"),
            "citation_valid_rate": ratio("citation_valid", "rca"),
            "semantic_supported_rate": ratio("semantic_supported", "semantic_reviewed"),
            "quality_gate_passed": gate, "thresholds": {"minimum_samples": minimum_samples, "minimum_precision": minimum_precision},
            "note": "Synthetic regression cases validate engineering only; automatic routing still needs reviewed production calibration.", "cases": rows}


def main():
    parser = argparse.ArgumentParser()
    for flag in ("inputs", "labels", "predictions"):
        parser.add_argument("--" + flag, required=True)
    parser.add_argument("--reviews")
    parser.add_argument("--minimum-samples", type=int, default=50)
    parser.add_argument("--minimum-precision", type=float, default=0.99)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    if args.minimum_samples < 1 or not 0 <= args.minimum_precision <= 1:
        parser.error("Invalid evaluation threshold")
    report = evaluate(load(args.inputs), load(args.labels), load(args.predictions), load(args.reviews) if args.reviews else None,
                      minimum_samples=args.minimum_samples, minimum_precision=args.minimum_precision)
    Path(args.output).parent.mkdir(parents=True, exist_ok=True)
    Path(args.output).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({k: v for k, v in report.items() if k != "cases"}, ensure_ascii=False))


if __name__ == "__main__":
    main()
