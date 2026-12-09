"""Generate the plugin's model-visible tool contract from backend validation models."""
import json
from pathlib import Path

from ops.models import AnalysisReport, RoutingProposal
from ops.tools import PARAMETERS

DESCRIPTIONS = {
    "get_incident": "Read immutable task input, incident and current assignment state.",
    "get_operation_status": "Read whether this task already submitted a durable result.",
    "get_service_ownership": "Read registered ownership of the incident service with basis references.",
    "get_oncall": "Read currently eligible on-call operators for a retrieved team.",
    "search_responsibilities": "Search team and operator responsibility descriptions by literal substring (not semantic search). Use a short keyword; return auditable basis_ids.",
    "search_incident_cases": "Search confirmed historical incidents available at this task's cutoff by literal substring. Use a short keyword; empty query lists cases.",
    "get_trace": "Read one observed trace across services, with span IDs and parent relationships.",
    "search_logs": "Search bounded incident logs; returns immutable snapshots and actual evidence line IDs.",
    "read_log_context": "Read before/after log RECORDS in the error's same service, instance and stream, including all levels and other traces.",
    "read_evidence_snapshot": "Page a previously captured immutable evidence snapshot from a 1-based line number (default 1). Search/context results already contain stable evidence IDs; rereading is only needed for missing pages or recovery.",
    "get_recent_changes": "Read deployment/change events in the incident time window and observed service scope.",
    "submit_analysis_report": "Publish this task's immutable report once. Every hypothesis needs actual evidence_ids from this task.",
    "submit_routing_proposal": "Publish a routing suggestion once; backend validates candidates and controls any assignment change.",
}


def expanded(model):
    schema = model.model_json_schema()
    definitions = schema.pop("$defs", {})

    def walk(value):
        if isinstance(value, dict):
            if "$ref" in value:
                return walk(definitions[value["$ref"].split("/")[-1]])
            return {key: walk(item) for key, item in value.items() if key not in ("title", "default")}
        return [walk(item) for item in value] if isinstance(value, list) else value
    return walk(schema)


def schemas():
    result = {}
    required = {"get_oncall": ["team_id"], "get_trace": ["trace_id"], "read_log_context": ["evidence_id"],
                "read_evidence_snapshot": ["snapshot_id"]}
    for name, params in PARAMETERS.items():
        properties = {}
        for param in sorted(params):
            if param == "limit":
                properties[param] = {"type": "integer", "minimum": 1, "maximum": 100 if name == "get_trace" else 50}
            elif param in {"offset", "before", "after"}:
                properties[param] = {"type": "integer", "minimum": 0, "maximum": 10000 if param == "offset" else 50}
            elif param == "line":
                properties[param] = {"type": "integer", "minimum": 1}
            else:
                properties[param] = {"type": "string"}
            if param == "query":
                properties[param]["maxLength"] = 500
            elif param == "level":
                properties[param]["enum"] = ["DEBUG", "INFO", "WARN", "ERROR", "FATAL"]
        result[name] = {"description": DESCRIPTIONS[name], "parameters": {"type": "object", "properties": properties,
                         "required": required.get(name, []), "additionalProperties": False}}
    for name, model in (("submit_analysis_report", AnalysisReport), ("submit_routing_proposal", RoutingProposal)):
        result[name] = {"description": DESCRIPTIONS[name], "parameters": expanded(model)}
    return result


if __name__ == "__main__":
    path = Path(__file__).resolve().parents[1] / "plugins/dsh-ops-assistant/tool-schemas.json"
    path.write_text(json.dumps(schemas(), ensure_ascii=False, indent=2) + "\n")
