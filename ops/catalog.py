from datetime import datetime

from ops.core import jb, operation, require, serial
from ops.models import CATALOG_MODELS, Policy, Settings
from ops.rules import classify, route, validate_rule


class CatalogMixin:
    def catalog(self, conn, tenant):
        result = {}
        for row in conn.execute("SELECT * FROM catalog WHERE tenant=%s ORDER BY kind,id", (tenant,)):
            result.setdefault(row["kind"], {})[row["id"]] = row
        return result

    def settings(self, conn, tenant):
        row = conn.execute("SELECT * FROM settings WHERE tenant=%s", (tenant,)).fetchone()
        return row or {"tenant": tenant, "version": 0, "body": Settings().document()}

    def list_catalog(self, tenant, kind, after="", limit=100):
        require(kind in CATALOG_MODELS, "NOT_FOUND", "Unknown catalog kind", 404)
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT * FROM catalog WHERE tenant=%s AND kind=%s AND id>%s ORDER BY id LIMIT %s",
                (tenant, kind, after, min(limit, 200) + 1),
            ).fetchall()
            return {"items": rows[:limit], "next": rows[limit-1]["id"] if len(rows) > limit else None}

    def save_catalog(self, tenant, kind, id, value, expected_version, actor, key):
        require(kind in CATALOG_MODELS, "NOT_FOUND", "Unknown catalog kind", 404)
        value = CATALOG_MODELS[kind].model_validate(value).document()
        if kind == "policies":
            validate_rule(value["conditions"])
        with self.db.transaction() as conn:
            def save():
                conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("ops-catalog:" + tenant,))
                current = conn.execute("SELECT version FROM catalog WHERE tenant=%s AND kind=%s AND id=%s",
                                       (tenant, kind, id)).fetchone()
                require((current["version"] if current else 0) == expected_version, "VERSION_CONFLICT", "Catalog changed")
                catalog = self.catalog(conn, tenant)

                def exists(target_kind, target):
                    require(target in catalog.get(target_kind, {}), "INVALID_REFERENCE", f"Unknown {target_kind} reference", 422)

                if kind in ("operators", "oncall"):
                    exists("teams", value["team_id"])
                if kind == "services" and value.get("owner_team_id"):
                    exists("teams", value["owner_team_id"])
                if kind == "policies" and value.get("team_id"):
                    exists("teams", value["team_id"])
                if kind == "oncall":
                    for person in (value["primary"], value.get("backup")):
                        if person:
                            exists("operators", person)
                            require(catalog["operators"][person]["body"]["team_id"] == value["team_id"],
                                    "INVALID_REFERENCE", "On-call operator must belong to the team", 422)
                    for old in catalog.get("oncall", {}).values():
                        body = old["body"]
                        if old["id"] != id and body["team_id"] == value["team_id"] and body["environment"] == value["environment"]:
                            require(not (datetime.fromisoformat(value["starts_at"]) < datetime.fromisoformat(body["ends_at"])
                                         and datetime.fromisoformat(body["starts_at"]) < datetime.fromisoformat(value["ends_at"])),
                                    "SCHEDULE_OVERLAP", "Overlapping on-call schedules")
                version = expected_version + 1
                conn.execute(
                    "INSERT INTO catalog(tenant,kind,id,version,body) VALUES (%s,%s,%s,%s,%s) "
                    "ON CONFLICT(tenant,kind,id) DO UPDATE SET version=EXCLUDED.version,body=EXCLUDED.body,updated_at=now()",
                    (tenant, kind, id, version, jb(value)),
                )
                conn.execute("INSERT INTO catalog_history(tenant,kind,id,version,body,actor) VALUES (%s,%s,%s,%s,%s,%s)",
                             (tenant, kind, id, version, jb(value), actor))
                return {"id": id, "kind": kind, "version": version, "body": value}
            return operation(conn, tenant, key, {"action": "catalog", "kind": kind, "id": id, "value": value, "version": expected_version}, save)

    def save_settings(self, tenant, value, expected_version, actor, key):
        value = Settings.model_validate(value).document()
        with self.db.transaction() as conn:
            def save():
                conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("ops-catalog:" + tenant,))
                current = self.settings(conn, tenant)
                require(current["version"] == expected_version, "VERSION_CONFLICT", "Settings changed")
                catalog = self.catalog(conn, tenant)
                if value["fallback_team_id"]:
                    require(value["fallback_team_id"] in catalog.get("teams", {}), "INVALID_REFERENCE", "Unknown fallback team", 422)
                require(all(id in catalog.get("operators", {}) for id in value["emergency_operator_ids"]),
                        "INVALID_REFERENCE", "Unknown emergency operator", 422)
                version = expected_version + 1
                conn.execute(
                    "INSERT INTO settings(tenant,version,body) VALUES (%s,%s,%s) "
                    "ON CONFLICT(tenant) DO UPDATE SET version=EXCLUDED.version,body=EXCLUDED.body",
                    (tenant, version, jb(value)),
                )
                conn.execute("INSERT INTO catalog_history(tenant,kind,id,version,body,actor) VALUES (%s,'settings','default',%s,%s,%s)",
                             (tenant, version, jb(value), actor))
                return {"version": version, "body": value}
            return operation(conn, tenant, key, {"action": "settings", "value": value, "version": expected_version}, save)

    def preview_policy(self, tenant, value, alerts, at):
        policy = Policy.model_validate(value).document()
        validate_rule(policy["conditions"])
        require(len(alerts) <= 100, "TOO_MANY_SAMPLES", "Preview accepts at most 100 alert snapshots", 422)
        with self.db.transaction() as conn:
            catalog = self.catalog(conn, tenant)
            settings = self.settings(conn, tenant)
            before_catalog = serial(catalog)
            catalog.setdefault("policies", {})["preview"] = {"id": "preview", "version": 0, "body": policy}
            results = []
            for alert in alerts:
                before_priority, _ = classify(alert, before_catalog, settings["body"])
                priority, basis = classify(alert, catalog, settings["body"])
                results.append({
                    "source_event_id": alert["source_event_id"], "priority": priority, "priority_basis": basis,
                    "before": route(alert, before_priority, before_catalog, settings["body"], at),
                    "after": route(alert, priority, catalog, settings["body"], at),
                })
            return {"at": at, "settings_version": settings["version"], "items": results, "saved": False}
