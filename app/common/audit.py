"""Structured audit logging.

Cloud Run ships stdout to Cloud Logging, and a JSON line becomes `jsonPayload`.
Every audit record carries `audit: true` so a log sink can route them to BigQuery
(see infra/observability.tf).
"""

import json
import logging
import sys
import time

_logger = logging.getLogger("numbat.audit")
if not _logger.handlers:
    _handler = logging.StreamHandler(sys.stdout)
    _handler.setFormatter(logging.Formatter("%(message)s"))
    _logger.addHandler(_handler)
    _logger.setLevel(logging.INFO)
    _logger.propagate = False


def audit(service: str, event: str, *, severity: str = "INFO", **fields) -> None:
    record = {
        "severity": severity,
        "message": f"[{service}] {event}",
        "audit": True,
        "service": service,
        "event": event,
        "ts": time.time(),
        **fields,
    }
    _logger.info(json.dumps(record, default=str))
