import unittest

from ops.models import Settings
from ops.rules import classify


class ExplicitPriorityTests(unittest.TestCase):
    def alert(self, severity):
        return {"service": "api", "environment": "production", "severity": severity, "impact": "limited"}

    def test_all_explicit_priorities_survive_missing_alias_mapping(self):
        for priority in ("P0", "P1", "P2", "P3"):
            with self.subTest(priority=priority):
                self.assertEqual(classify(self.alert(priority), {}, Settings().document())[0], priority)

    def test_explicit_priority_is_a_floor_and_rules_can_escalate(self):
        settings = Settings(severity_map={"p0": "P3", "p3": "P1"}).document()
        self.assertEqual(classify(self.alert("P0"), {}, settings)[0], "P0")
        self.assertEqual(classify(self.alert("p3"), {}, settings)[0], "P1")
        catalog = {"policies": {"urgent": {"id": "urgent", "version": 1, "body": {
            "enabled": True, "kind": "priority", "priority": "P1", "conditions": {"all": []}}}}}
        self.assertEqual(classify(self.alert("P3"), catalog, Settings().document())[0], "P1")

    def test_named_and_unknown_severities_retain_the_existing_defaults(self):
        for severity, priority in (("warning", "P3"), ("error", "P2"), ("critical", "P1"), ("unknown", "P2")):
            self.assertEqual(classify(self.alert(severity), {}, Settings().document())[0], priority)
