import re
from datetime import datetime

from ops.core import require

MISSING = object()
PRIORITIES = ("P0", "P1", "P2", "P3")
FIELDS = re.compile(r"^(alert\.(service|environment|severity|impact|attributes(?:\.[a-zA-Z0-9_-]+)+)|service\.tier|incident\.priority)$")


def validate_rule(rule):
    count = 0

    def visit(node, depth):
        nonlocal count
        count += 1
        require(count <= 256 and depth <= 12 and isinstance(node, dict),
                "INVALID_RULE", "Rule exceeds structural limits", 422)
        if set(node) in ({"all"}, {"any"}):
            children = next(iter(node.values()))
            require(isinstance(children, list) and len(children) <= 100, "INVALID_RULE", "Invalid condition group", 422)
            for child in children:
                visit(child, depth + 1)
            return
        require(set(node) == {"field", "op", "value"}, "INVALID_RULE", "Condition needs field, op and value", 422)
        require(isinstance(node["field"], str) and FIELDS.fullmatch(node["field"]),
                "INVALID_RULE", "Unknown rule field", 422)
        require(node["op"] in ("eq", "ne", "in", "gt", "lt"), "INVALID_RULE", "Unknown comparison", 422)
        if node["op"] == "in":
            require(isinstance(node["value"], list) and len(node["value"]) <= 100,
                    "INVALID_RULE", "in requires a bounded list", 422)
    visit(rule, 0)


def match(rule, context):
    if "all" in rule:
        return all(match(child, context) for child in rule["all"])
    if "any" in rule:
        return any(match(child, context) for child in rule["any"])
    left = context
    for key in rule["field"].split("."):
        left = left.get(key, MISSING) if isinstance(left, dict) else MISSING
    if left is MISSING:
        return False
    right, op = rule["value"], rule["op"]

    def equal(a, b):
        return isinstance(a, bool) == isinstance(b, bool) and a == b

    if op == "eq":
        return equal(left, right)
    if op == "ne":
        return not equal(left, right)
    if op == "in":
        return any(equal(left, item) for item in right)
    comparable = (type(left) in (int, float) and type(right) in (int, float)) or (isinstance(left, str) and isinstance(right, str))
    return comparable and (left > right if op == "gt" else left < right)


def eligible(catalog, operator_id, team_id, alert):
    team = catalog.get("teams", {}).get(team_id, {}).get("body", {})
    person = catalog.get("operators", {}).get(operator_id, {}).get("body", {})
    return bool(
        team.get("active") and person.get("active") and person.get("available") and person.get("can_respond")
        and person.get("team_id") == team_id
        and ("*" in person["services"] or alert["service"] in person["services"])
        and ("*" in person["environments"] or alert["environment"] in person["environments"])
    )


def oncall_candidates(catalog, team_id, alert, now):
    result = []
    schedules = sorted(catalog.get("oncall", {}).values(), key=lambda row: row["id"])
    for row in schedules:
        schedule = row["body"]
        if (schedule["team_id"] == team_id and schedule["environment"] == alert["environment"]
                and datetime.fromisoformat(schedule["starts_at"]) <= now < datetime.fromisoformat(schedule["ends_at"])):
            for person in (schedule["primary"], schedule.get("backup")):
                if person and eligible(catalog, person, team_id, alert):
                    result.append(person)
    return list(dict.fromkeys(result))


def classify(alert, catalog, settings):
    service = catalog.get("services", {}).get(alert["service"], {}).get("body", {})
    context = {"alert": alert, "service": service}
    explicit = alert["severity"].upper()
    priority = settings["severity_map"].get(alert["severity"].lower(), explicit if explicit in PRIORITIES else "P2")
    basis = [{"source": "severity_map", "severity": alert["severity"], "priority": priority}]
    if explicit in PRIORITIES:
        priority = min(priority, explicit, key=PRIORITIES.index)
        basis.append({"source": "explicit_priority_floor", "priority": explicit})
    if alert["environment"] == "production" and service.get("tier") == "core" and alert["impact"] == "widespread":
        priority = "P0"
        basis.append({"source": "core_production_impact", "priority": "P0"})
    if alert["environment"] == "production" and alert["severity"].lower() == "critical" and alert["impact"] == "unknown":
        priority = "P0"
        basis.append({"source": "provisional_critical", "priority": "P0", "needs_verification": True})
    for rule in catalog.get("policies", {}).values():
        body = rule["body"]
        if body["enabled"] and body["kind"] == "priority" and match(body["conditions"], context):
            priority = min(priority, body["priority"], key=PRIORITIES.index)
            basis.append({"rule_id": rule["id"], "version": rule["version"], "priority": body["priority"]})
    return priority, basis


def route(alert, priority, catalog, settings, now):
    service = catalog.get("services", {}).get(alert["service"], {}).get("body", {})
    owner = service.get("owner_team_id") if service.get("active") else None
    context = {"alert": alert, "service": service, "incident": {"priority": priority}}
    matches = [
        row for row in catalog.get("policies", {}).values()
        if row["body"]["enabled"] and row["body"]["kind"] == "routing" and match(row["body"]["conditions"], context)
    ]
    teams, source = {owner} if owner else set(), "service_owner"
    if matches:
        best = min(row["body"]["precedence"] for row in matches)
        matches = [row for row in matches if row["body"]["precedence"] == best]
        teams, source = {row["body"]["team_id"] for row in matches}, "rule"
    basis = {"service_owner_team_id": owner, "candidate_teams": sorted(teams),
             "rules": [{"id": row["id"], "version": row["version"]} for row in matches]}
    if len(teams) == 1:
        team = next(iter(teams))
        candidates = oncall_candidates(catalog, team, alert, now)
        if candidates:
            return {**basis, "team_id": team, "operator_id": candidates[0], "source": source, "gap": None}
        gap = "no_eligible_operator"
    else:
        gap = "team_conflict" if teams else "missing_team"
    fallback = settings.get("fallback_team_id")
    if fallback:
        candidates = oncall_candidates(catalog, fallback, alert, now)
        if candidates:
            return {**basis, "team_id": fallback, "operator_id": candidates[0], "source": "fallback", "gap": gap}
    for person_id in settings["emergency_operator_ids"]:
        person = catalog.get("operators", {}).get(person_id, {}).get("body", {})
        team = person.get("team_id")
        if team and eligible(catalog, person_id, team, alert):
            return {**basis, "team_id": team, "operator_id": person_id, "source": "emergency", "gap": gap}
    return {**basis, "team_id": None, "operator_id": None, "source": "unassigned_critical", "gap": gap}
