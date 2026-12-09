import hmac
import json
import os
from dataclasses import dataclass

from fastapi import Header

from ops.core import OpsError


@dataclass(frozen=True)
class Principal:
    tenant: str
    actor: str
    roles: frozenset[str]

    @property
    def dispatcher(self):
        return bool(self.roles & {"admin", "dispatcher"})

    def allow(self, *roles):
        if not self.roles & ({"admin"} | set(roles)):
            raise OpsError("FORBIDDEN", "Role is not allowed for this operation", 403)


class Auth:
    def __init__(self, tokens=None, worker_token=None):
        self.tokens = tokens if tokens is not None else json.loads(os.getenv("OPS_API_TOKENS", "{}"))
        self.worker_token = worker_token if worker_token is not None else os.getenv("OPS_WORKER_TOKEN", "")
        if not self.tokens:
            raise ValueError("OPS_API_TOKENS must map bearer tokens to tenant, actor and roles")
        if len(self.worker_token) < 16:
            raise ValueError("OPS_WORKER_TOKEN must be at least 16 characters")
        for key, user in self.tokens.items():
            if len(key) < 16 or not isinstance(user, dict) or not all(user.get(k) for k in ("tenant", "actor", "roles")):
                raise ValueError("Invalid API token configuration")

    def user(self, authorization: str = Header(default="")):
        supplied = authorization.removeprefix("Bearer ") if authorization.startswith("Bearer ") else ""
        for key, user in self.tokens.items():
            if hmac.compare_digest(supplied, key):
                return Principal(user["tenant"], user["actor"], frozenset(user["roles"]))
        raise OpsError("UNAUTHENTICATED", "Valid bearer token required", 401)

    def worker(self, authorization: str = Header(default="")):
        supplied = authorization.removeprefix("Bearer ") if authorization.startswith("Bearer ") else ""
        if not hmac.compare_digest(supplied, self.worker_token):
            raise OpsError("UNAUTHENTICATED", "Worker credential required", 401)


def request_key(idempotency_key: str = Header(default="", max_length=180)):
    if not idempotency_key:
        raise OpsError("INVALID_REQUEST_KEY", "Idempotency-Key header is required", 400)
    return idempotency_key
