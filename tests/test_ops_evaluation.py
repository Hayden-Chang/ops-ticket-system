import copy
import unittest
from pathlib import Path

from ops.evaluation import evaluate, load


class EvaluationTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parents[1] / "data/ops-eval"
        self.inputs = load(root / "inputs.jsonl")
        self.labels = load(root / "labels.jsonl")
        self.predictions = load(root / "example-predictions.jsonl")

    def test_citations_are_not_semantic_proof_and_demo_cannot_enable_production(self):
        report = evaluate(self.inputs, self.labels, self.predictions, minimum_samples=1)
        self.assertEqual(report["citation_valid_rate"], 1)
        self.assertIsNone(report["semantic_supported_rate"])
        self.assertFalse(report["quality_gate_passed"])

    def test_false_p0_route_and_abstention_remain_in_denominators(self):
        self.predictions["ROUTE-01"]["action"] = "abstain"
        self.predictions["ROUTE-02"]["action"] = "auto_apply"
        report = evaluate(self.inputs, self.labels, self.predictions)
        self.assertEqual(report["counts"]["policy_violations"], 1)
        self.assertEqual(report["counts"]["false_routes"], 1)
        self.assertEqual(report["auto_route_coverage"], 0)

    def test_future_sources_and_cross_split_incidents_are_rejected(self):
        invalid = copy.deepcopy(self.inputs)
        invalid["ROUTE-01"]["retrieval_sources"][0]["available_at"] = "2026-12-11T00:00:00+00:00"
        with self.assertRaisesRegex(ValueError, "leaks"):
            evaluate(invalid, self.labels, self.predictions)
        invalid = copy.deepcopy(self.inputs)
        invalid["ROUTE-02"].update(scenario_group_id=invalid["ROUTE-01"]["scenario_group_id"], split="train")
        with self.assertRaisesRegex(ValueError, "splits"):
            evaluate(invalid, self.labels, self.predictions)

    def test_fake_evidence_and_missing_predictions_fail(self):
        self.predictions["RCA-01"]["hypotheses"][0]["evidence_ids"] = ["invented-line"]
        del self.predictions["RCA-02"]
        result = evaluate(self.inputs, self.labels, self.predictions)
        self.assertEqual(result["citation_valid_rate"], 0)
        self.assertEqual(result["counts"]["missing"], 1)
