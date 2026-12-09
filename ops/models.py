from datetime import datetime
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

ID = Annotated[str, Field(min_length=1, max_length=120, pattern=r"^[a-zA-Z0-9_.:@/-]+$")]
Scope = Annotated[str, Field(min_length=1, max_length=120, pattern=r"^(\*|[a-zA-Z0-9_.:@/-]+)$")]
Text = Annotated[str, Field(min_length=1, max_length=12000)]
Priority = Literal["P0", "P1", "P2", "P3"]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)

    def document(self):
        return self.model_dump(mode="json")


class Team(Model):
    name: Annotated[str, Field(min_length=1, max_length=200)]
    description: str = Field(default="", max_length=12000)
    active: bool = True


class Operator(Team):
    team_id: ID
    available: bool = True
    environments: list[Scope] = Field(default_factory=lambda: ["*"], max_length=100)
    services: list[Scope] = Field(default_factory=lambda: ["*"], max_length=100)
    can_respond: bool = True


class Service(Team):
    owner_team_id: ID | None = None
    tier: Literal["core", "important", "standard"] = "standard"


class Oncall(Model):
    team_id: ID
    environment: ID
    starts_at: AwareDatetime
    ends_at: AwareDatetime
    primary: ID
    backup: ID | None = None

    @model_validator(mode="after")
    def valid_window(self):
        if self.starts_at >= self.ends_at:
            raise ValueError("ends_at must be after starts_at")
        if self.primary == self.backup:
            raise ValueError("primary and backup must differ")
        return self


class Policy(Model):
    kind: Literal["priority", "routing"]
    name: Annotated[str, Field(min_length=1, max_length=200)]
    enabled: bool = True
    precedence: int = Field(default=100, ge=0, le=100000)
    conditions: dict
    priority: Priority | None = None
    team_id: ID | None = None

    @model_validator(mode="after")
    def action(self):
        if self.kind == "priority" and (not self.priority or self.team_id):
            raise ValueError("priority policy requires only a priority action")
        if self.kind == "routing" and (not self.team_id or self.priority):
            raise ValueError("routing policy requires only a team action")
        return self


class Settings(Model):
    fallback_team_id: ID | None = None
    emergency_operator_ids: list[ID] = Field(default_factory=list, max_length=20)
    severity_map: dict[str, Priority] = Field(default_factory=lambda: {
        "critical": "P1", "error": "P2", "warning": "P3", "info": "P3",
    })
    ack_seconds: dict[Priority, int] = Field(default_factory=lambda: {"P0": 120, "P1": 300, "P2": 1800, "P3": 14400})
    escalation_seconds: int = Field(default=180, ge=1, le=86400)
    max_escalations: int = Field(default=5, ge=1, le=30)
    correlation_seconds: int = Field(default=900, ge=0, le=86400)
    analysis_window_seconds: int = Field(default=600, ge=30, le=3600)
    auto_route_enabled: bool = False
    auto_route_evaluation_id: str | None = Field(default=None, max_length=200)
    ai_max_seconds: int = Field(default=180, ge=1, le=1800)
    ai_max_steps: int = Field(default=16, ge=1, le=100)
    # Cumulative input + output across model steps, including repeated context.
    ai_max_tokens: int = Field(default=131072, ge=128, le=200000)
    ai_max_queries: int = Field(default=30, ge=1, le=200)
    notification_max_attempts: int = Field(default=5, ge=1, le=30)

    @model_validator(mode="after")
    def limits(self):
        if set(self.ack_seconds) != {"P0", "P1", "P2", "P3"}:
            raise ValueError("All four acknowledgement deadlines are required")
        if any(type(v) is not int or not 1 <= v <= 604800 for v in self.ack_seconds.values()):
            raise ValueError("Invalid acknowledgement deadline")
        if self.auto_route_enabled and not self.auto_route_evaluation_id:
            raise ValueError("Automatic AI routing requires a recorded evaluation gate")
        return self


class CatalogWrite(Model):
    expected_version: int = Field(default=0, ge=0)
    value: dict


class Alert(Model):
    source: ID
    source_event_id: ID
    fingerprint: ID
    service: ID
    environment: ID
    severity: Annotated[str, Field(min_length=1, max_length=80)]
    summary: Annotated[str, Field(min_length=1, max_length=2000)]
    occurred_at: AwareDatetime
    state: Literal["firing", "resolved"] = "firing"
    impact: Literal["widespread", "limited", "unknown"] = "unknown"
    trace_ids: list[ID] = Field(default_factory=list, max_length=20)
    attributes: dict = Field(default_factory=dict)


class InjectionRequest(Model):
    priority: Priority
    service: ID
    environment: ID


class AssignmentAction(Model):
    expected_version: int = Field(ge=1)
    reason: Text
    team_id: ID
    operator_id: ID


class VersionAction(Model):
    expected_version: int = Field(ge=1)


class EscalationClaim(VersionAction):
    notification_id: ID


class Transition(VersionAction):
    status: Literal["in_progress", "resolved", "closed", "cancelled", "open"]
    note: Text


class PriorityAction(VersionAction):
    priority: Priority
    reason: Text


class Collaborators(VersionAction):
    operator_ids: list[ID] = Field(max_length=20)


class TaskRequest(Model):
    kind: Literal["routing", "rca"]
    revision: int = Field(default=1, ge=1)


class Claim(Model):
    worker_id: ID
    kind: Literal["routing", "rca"] | None = None


class RunIdentity(Model):
    worker_id: ID
    run_epoch: int = Field(ge=1)


class RunUpdate(RunIdentity):
    state: Literal["running", "failed", "delivery_unknown"]
    message_id: str | None = None
    error: str | None = Field(default=None, max_length=2000)


class TaskEvent(RunIdentity):
    seq: int = Field(ge=0)
    kind: Annotated[str, Field(min_length=1, max_length=100)]
    data: dict


class LogRecord(Model):
    source: ID
    record_id: ID
    service: ID
    environment: ID
    instance: ID
    stream: ID
    position: int = Field(ge=0)
    occurred_at: AwareDatetime
    level: Literal["DEBUG", "INFO", "WARN", "ERROR", "FATAL"]
    text: Annotated[str, Field(min_length=1, max_length=16000)]
    trace_id: ID | None = None
    span_id: ID | None = None


class Span(Model):
    trace_id: ID
    span_id: ID
    parent_span_id: ID | None = None
    service: ID
    environment: ID
    name: Annotated[str, Field(min_length=1, max_length=500)]
    started_at: AwareDatetime
    ended_at: AwareDatetime
    status: Literal["OK", "ERROR", "UNSET"]
    links: list[dict] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def interval(self):
        if self.ended_at < self.started_at:
            raise ValueError("Invalid span interval")
        return self


class Change(Model):
    id: ID
    service: ID
    environment: ID
    occurred_at: AwareDatetime
    description: Text


class Case(Model):
    title: Annotated[str, Field(min_length=1, max_length=500)]
    service: ID
    environment: ID
    occurred_at: AwareDatetime
    confirmed_at: AwareDatetime
    initial_team_id: ID | None = None
    resolved_team_id: ID
    resolved_operator_id: ID | None = None
    root_cause: Text
    handling: Text
    confirmed: bool = False


class Hypothesis(Model):
    statement: Text
    evidence_ids: list[ID] = Field(min_length=1, max_length=30)
    explanation: Text
    alternatives: list[str] = Field(default_factory=list, max_length=20)


class AnalysisReport(Model):
    outcome: Literal["supported_hypotheses", "insufficient_evidence"]
    summary: Text
    hypotheses: list[Hypothesis] = Field(default_factory=list, max_length=10)
    handling: Text
    gaps: list[Text] = Field(default_factory=list, max_length=30)

    @model_validator(mode="after")
    def consistency(self):
        if self.outcome == "supported_hypotheses" and not self.hypotheses:
            raise ValueError("Root cause hypotheses require current log evidence")
        if self.outcome == "insufficient_evidence" and (self.hypotheses or not self.gaps):
            raise ValueError("Insufficient evidence must identify gaps without claiming a root cause")
        return self


class RoutingProposal(Model):
    decision: Literal["recommend", "abstain"]
    team_id: ID | None = None
    operator_id: ID | None = None
    basis_ids: list[ID] = Field(default_factory=list, max_length=30)
    explanation: Text

    @model_validator(mode="after")
    def candidate(self):
        if self.decision == "recommend" and not (self.team_id and self.operator_id and self.basis_ids):
            raise ValueError("Recommendation requires a team, operator and retrieved basis")
        return self


class Review(Model):
    report_version: int = Field(ge=1)
    expected_conclusion_version: int = Field(ge=0)
    decision: Literal["accepted", "rejected"]
    reason: str = Field(default="", max_length=2000)
    root_cause: Text | None = None
    handling: Text | None = None

    @model_validator(mode="after")
    def rewrite(self):
        if bool(self.root_cause) != bool(self.handling):
            raise ValueError("Manual root cause and handling must be provided together")
        if self.decision == "accepted" and self.root_cause:
            raise ValueError("Use a manual conclusion to rewrite an accepted report")
        return self


class Conclusion(Model):
    expected_conclusion_version: int = Field(ge=0)
    root_cause: Text
    handling: Text
    reason: str = Field(default="", max_length=2000)


CATALOG_MODELS = {"teams": Team, "operators": Operator, "services": Service, "oncall": Oncall, "policies": Policy, "cases": Case}
