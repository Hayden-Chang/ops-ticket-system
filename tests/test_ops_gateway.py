import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from services.gateway import app


class OpsGatewayTests(unittest.TestCase):
    def test_unconfigured_ops_returns_service_unavailable(self):
        with patch.dict(os.environ, {}, clear=True), TestClient(app) as client:
            self.assertEqual(client.get("/api/ops/incidents").status_code, 503)

    def test_retired_apis_are_not_served_or_documented(self):
        with TestClient(app) as client:
            for path in ("/api/assignment/create_node", "/api/workflow/save_template",
                         "/api/workflow/list_templates", "/api/health", "/api/metrics"):
                with self.subTest(path=path):
                    self.assertEqual(client.get(path).status_code, 404)
            self.assertEqual(set(client.get("/openapi.json").json()["paths"]), {"/api/ops/{path}"})

    def test_service_imports_do_not_require_retired_dependencies(self):
        script = """
import importlib.abc
import sys

class RetiredDependencies(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {'common', 'grpc', 'boto3', 'botocore', 'redis'} or fullname.startswith('google.protobuf'):
            raise AssertionError('Retired dependency imported: ' + fullname)

sys.meta_path.insert(0, RetiredDependencies())
import services.gateway
import services.ops_api
import services.ops_worker
import ops.harness
"""
        result = subprocess.run([sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_static_assets_and_deep_links_do_not_mask_api_errors(self):
        with tempfile.TemporaryDirectory() as root:
            web = (Path(root) / "web").resolve()
            (web / "assets").mkdir(parents=True)
            (web / "index.html").write_text("<html>Operations workspace</html>")
            (web / "assets" / "app.js").write_text("console.log('operations')")
            (Path(root) / "private.txt").write_text("not-a-public-asset")
            with patch("services.gateway.WEB_ROOT", web), TestClient(app) as client:
                for path in ("/", "/ops/incident-1"):
                    self.assertIn("Operations workspace", client.get(path).text)
                self.assertEqual(client.get("/assets/app.js").status_code, 200)
                for path in ("/assets/missing.js", "/api", "/api/unknown"):
                    self.assertEqual(client.get(path).status_code, 404)
                response = client.get("/%2e%2e/private.txt")
                self.assertNotIn("not-a-public-asset", response.text)

    def test_ops_proxy_preserves_auth_query_status_and_stream_cursor(self):
        seen = []
        class Stream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b'id: 8\ndata: {"kind":"step/start"}\n\n'
        def upstream(request):
            seen.append(request)
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  stream=Stream())
        real_client = httpx.AsyncClient
        def client_factory(**kwargs):
            return real_client(transport=httpx.MockTransport(upstream), **kwargs)
        with patch.dict(os.environ, {"OPS_API_TARGET": "http://ops-api:8110"}), patch("ops.proxy.httpx.AsyncClient", client_factory), TestClient(app) as client:
            response = client.get("/api/ops/ai-tasks/task1/stream?after=7", headers={"Authorization": "Bearer allowed", "Last-Event-ID": "7"})
            self.assertEqual(response.status_code, 200)
            self.assertIn('id: 8', response.text)
        self.assertEqual(str(seen[0].url), "http://ops-api:8110/api/ops/ai-tasks/task1/stream?after=7")
        self.assertEqual(seen[0].headers["authorization"], "Bearer allowed")

    def test_ops_failure_returns_bounded_error(self):
        real_client = httpx.AsyncClient
        def upstream(request):
            raise httpx.ConnectError("down", request=request)
        with patch.dict(os.environ, {"OPS_API_TARGET": "http://ops-api:8110"}), patch("ops.proxy.httpx.AsyncClient", lambda **kw: real_client(transport=httpx.MockTransport(upstream), **kw)), TestClient(app) as client:
            self.assertEqual(client.get("/api/ops/health").status_code, 503)
