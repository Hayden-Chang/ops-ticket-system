"""Validate the configured real model endpoint without printing credentials."""
import argparse
import json
import os
import shlex
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import httpx


def read_env(path):
    values = {}
    for number, line in enumerate(Path(path).read_text().splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:]
        key, separator, raw = line.partition("=")
        if not separator or not key.strip().replace("_", "a").isalnum():
            raise ValueError(f"Invalid environment assignment on line {number}")
        parts = shlex.split(raw, comments=True)
        if len(parts) > 1:
            raise ValueError(f"Quote environment values containing spaces on line {number}")
        values[key.strip()] = parts[0] if parts else ""
    return values


@dataclass(frozen=True)
class ModelSettings:
    api_key: str = field(repr=False)
    model: str = "deepseek-flash"
    base_url: str = "https://api.deepseek.com/anthropic"

    @classmethod
    def load(cls, env_file=None):
        values = {**os.environ, **(read_env(env_file) if env_file else {})}
        key = values.get("DEEPSEEK_API_KEY", "").strip()
        if not key:
            raise ValueError("DEEPSEEK_API_KEY is required")
        base = values.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com/anthropic").rstrip("/")
        url = httpx.URL(base)
        if url.scheme != "https" or not url.host or url.userinfo or url.query or url.fragment:
            raise ValueError("The real model endpoint must use HTTPS without URL credentials, query or fragment")
        model = values.get("OPS_AI_MODEL", "deepseek-flash").strip()
        if not model:
            raise ValueError("OPS_AI_MODEL is required")
        return cls(key, model, base)

    def harness_env(self):
        return {"DEEPSEEK_API_KEY": self.api_key, "DEEPSEEK_BASE_URL": self.base_url}


def verify(settings, client=None):
    own_client = client is None
    client = client or httpx.Client(timeout=45, follow_redirects=False)
    try:
        models = client.get(settings.base_url.removesuffix("/anthropic") + "/models",
                            headers={"Authorization": "Bearer " + settings.api_key})
        models.raise_for_status()
        available = [item["id"] for item in models.json().get("data", [])]
        if settings.model not in available:
            raise ValueError(f"Configured model is not listed by this endpoint: {settings.model}")
        response = client.post(settings.base_url + "/v1/messages",
                               headers={"x-api-key": settings.api_key, "anthropic-version": "2023-06-01"},
                               json={"model": settings.model, "max_tokens": 32, "thinking": {"type": "disabled"},
                                     "messages": [{"role": "user", "content": "Reply with READY only."}]})
        response.raise_for_status()
        body = response.json()
        text = "\n".join(item["text"] for item in body.get("content", []) if item.get("type") == "text")
        if not text.strip() or body.get("stop_reason") == "max_tokens":
            raise ValueError("Model did not return a complete generated response")
        return {"checked_at": datetime.now(timezone.utc).isoformat(), "endpoint": settings.base_url,
                "model": settings.model, "response_model": body.get("model"), "output": text,
                "usage": body.get("usage"), "available_models": available, "status": "verified"}
    finally:
        if own_client:
            client.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", default=".env.ops")
    parser.add_argument("--output", default="output/ops-live-model/model-check.json")
    args = parser.parse_args()
    result = verify(ModelSettings.load(args.env_file))
    target = Path(args.output)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(result, ensure_ascii=False))
