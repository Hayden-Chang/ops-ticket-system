"""Independent process roles: escalation, notification delivery, or Harness execution."""
import argparse
import logging
import os
import signal
import threading
from uuid import uuid4

from ops.db import Database
from ops.notifications import WebhookTransport
from ops.service import OpsService


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("role", choices=["migrate", "escalate", "notify", "ai"])
    parser.add_argument("--lane", choices=["p0", "standard"], default="p0")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    stopping = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stopping.set())
    worker = os.getenv("OPS_WORKER_ID", "worker-" + uuid4().hex)
    if args.role == "ai":
        from ops.harness import HarnessRunner, WorkerAPI
        from ops.model_check import ModelSettings
        model_settings = ModelSettings.load()
        api = WorkerAPI(os.environ["OPS_API_URL"], os.environ["OPS_WORKER_TOKEN"])
        runner = HarnessRunner(api, os.getenv("OPS_HARNESS_ROOT", "output/ops-harness"),
                               model=model_settings.model, extra_env=model_settings.harness_env())
        action = lambda: runner.run_once(worker)
    else:
        service = OpsService(Database(connections=3))
        if args.role == "migrate":
            service.db.initialize()
            return
        transport = WebhookTransport() if args.role == "notify" else None
        action = (lambda: service.deliver_next(args.lane, transport, worker)) if transport else (lambda: service.escalate_due(args.lane))
    try:
        while not stopping.is_set():
            try:
                result = action()
            except Exception:
                logging.exception("Operations %s worker failed; durable work retained", args.role)
                if args.once:
                    raise
                result = None
            if args.once:
                break
            if not result:
                stopping.wait(0.5 if args.lane == "p0" else 1)
    finally:
        if args.role == "ai":
            api.close()


if __name__ == "__main__":
    main()
