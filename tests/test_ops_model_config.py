import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from ops.harness import HarnessRunner
from ops.model_check import ModelSettings, read_env, verify


class ModelConfigTests(unittest.TestCase):
    def test_configuration_uses_file_and_keeps_secret_out_of_repr(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {}, clear=True):
            path = Path(root) / ".env.ops"
            path.write_text("DEEPSEEK_API_KEY=private-test-key\nOPS_AI_MODEL=deepseek-flash\nOPS_API_TOKENS='{}'\nEMPTY=\n")
            config = ModelSettings.load(path)
            self.assertEqual(config.model, "deepseek-flash")
            self.assertNotIn("private-test-key", repr(config))
            self.assertEqual(read_env(path)["EMPTY"], "")
            self.assertEqual(HarnessRunner(None, root).model, config.model)

    def test_missing_key_and_unsafe_endpoint_are_rejected(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "DEEPSEEK_API_KEY"):
                ModelSettings.load()
        for url in ("http://localhost", "https://", "https://user:password@example.com", "https://example.com?key=x"):
            with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-only", "DEEPSEEK_BASE_URL": url}, clear=True):
                with self.assertRaises(ValueError):
                    ModelSettings.load()

    def test_probe_validates_listing_and_real_generation_response_shape(self):
        requests = []
        def transport(request):
            requests.append(request)
            if request.method == "GET":
                return httpx.Response(200, json={"data": [{"id": "deepseek-flash"}]})
            self.assertEqual(json.loads(request.content)["model"], "deepseek-flash")
            return httpx.Response(200, json={"model": "deepseek-flash", "stop_reason": "end_turn",
                                  "content": [{"type": "text", "text": "READY"}], "usage": {"output_tokens": 2}})
        with httpx.Client(transport=httpx.MockTransport(transport)) as client:
            result = verify(ModelSettings("secret-for-unit-test"), client)
            self.assertEqual(result["status"], "verified")
            self.assertEqual(len(requests), 2)
            self.assertNotIn("secret-for-unit-test", json.dumps(result))
            with self.assertRaisesRegex(ValueError, "not listed"):
                verify(ModelSettings("secret-for-unit-test", "retired-model"), client)

    def test_probe_rejects_auth_errors_empty_and_truncated_generation(self):
        for status, body in ((401, {}), (200, {"content": []}),
                             (200, {"content": [{"type": "text", "text": "REA"}], "stop_reason": "max_tokens"})):
            def transport(request):
                if request.method == "GET":
                    return httpx.Response(200, json={"data": [{"id": "deepseek-flash"}]})
                return httpx.Response(status, json=body)
            with self.subTest(status=status, body=body), httpx.Client(transport=httpx.MockTransport(transport)) as client:
                with self.assertRaises((ValueError, httpx.HTTPStatusError)):
                    verify(ModelSettings("secret-for-unit-test"), client)

    def test_ai_worker_validates_credentials_before_claiming_any_task(self):
        from services.ops_worker import main
        with patch.dict(os.environ, {}, clear=True), patch("sys.argv", ["ops_worker", "ai", "--once"]), \
                patch("services.ops_worker.signal.signal"), patch("services.ops_worker.logging.basicConfig"), \
                patch("ops.harness.WorkerAPI") as api:
            with self.assertRaisesRegex(ValueError, "DEEPSEEK_API_KEY"):
                main()
            api.assert_not_called()
