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


def _normalise(fields: dict) -> dict:
    """Keep every field's type stable across services.

    The BigQuery sink fixes each column's type from the first row it sees, so a field that is a string in
    one record and a list in another (or a list of numbers then a list of strings) makes the sink reject
    rows with errors like "table_invalid_schema: Repeated value added outside of an array, field: scope".
    """
    out = {}
    for key, value in fields.items():
        if isinstance(value, set | frozenset | tuple):
            value = sorted(value) if isinstance(value, set | frozenset) else list(value)
        if key == "scope" and isinstance(value, list):
            value = " ".join(str(v) for v in value)  # OAuth style: always one space-separated string
        elif isinstance(value, list):
            value = [v if isinstance(v, str) else json.dumps(v, default=str) for v in value]
        out[key] = value
    return out


def audit(service: str, event: str, *, severity: str = "INFO", **fields) -> None:
    fields = _normalise(fields)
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
