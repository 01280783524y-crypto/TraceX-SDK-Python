from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from typing import Any, Dict, List

import tracex
from tracex.breadcrumbs import BreadcrumbBuffer
from tracex.client import Hub
from tracex.scrubber import PIIScrubber


def test_wire_contract_schema_compliance_and_iso8601_utc(tmp_path: Path) -> None:
    delivered_bodies: List[Dict[str, Any]] = []

    def capture_transport(url: str, body: bytes, headers: Dict[str, str], timeout: float) -> int:
        delivered_bodies.append(json.loads(body.decode("utf-8")))
        return 202

    tracex.init(
        project_key="tracex_live_contract_key",
        environment="staging",
        app_version="2.4.1",
        install_hooks=False,
        enable_gzip=False,
        sqlite_path=str(tmp_path / "contract.sqlite3"),
        transport=capture_transport,
    )

    tracex.add_breadcrumb(
        message="GET /api/orders",
        category="http",
        action="http.request",
        target="/api/orders",
        data={
            "Authorization": "Bearer supersecrettoken",
            "password": "secret-password",
            "order_id": "ORD-901",
        },
    )

    try:
        raise ValueError("Customer validation failed")
    except ValueError as exc:
        payload = tracex.capture_exception(exc, extra_context={"api_key": "sk_live_987654"})

    tracex.flush(timeout=2.0)

    assert payload is not None
    assert len(delivered_bodies) == 1
    wire = delivered_bodies[0]
    serialized_wire = json.dumps(wire)

    assert wire["project_key"] == "tracex_live_contract_key"
    assert wire["platform"] == "python"
    assert wire["language"] == "python"
    assert wire["exception_type"] == "ValueError"
    assert wire["error_message"] == "Customer validation failed"
    assert isinstance(wire["stack_trace"], str) and "ValueError" in wire["stack_trace"]
    assert "staging" in serialized_wire
    assert "2.4.1" in serialized_wire

    parsed_ts = datetime.fromisoformat(wire["occurred_at"])
    assert parsed_ts.tzinfo is not None
    assert parsed_ts.utcoffset() is not None
    assert parsed_ts.utcoffset().total_seconds() == 0

    crumbs = wire["breadcrumbs"]
    assert len(crumbs) == 1
    assert crumbs[0]["sequence_order"] == 1
    assert "[REDACTED]" in crumbs[0]["data"]["Authorization"]
    assert "supersecrettoken" not in serialized_wire
    assert crumbs[0]["data"]["password"] == "[REDACTED]"
    assert crumbs[0]["data"]["api_key"] == "[REDACTED]"
    assert "sk_live_987654" not in serialized_wire
    assert crumbs[0]["data"]["order_id"] == "ORD-901"

    Hub.current().reset()


def test_breadcrumb_fifo_eviction_and_scrubber_redaction() -> None:
    buf = BreadcrumbBuffer(maxlen=3)
    for idx in range(1, 6):
        buf.add(message=f"step-{idx}", category="navigation")

    snap = buf.snapshot()
    assert len(snap) == 3
    assert [item["action"] for item in snap] == ["step-3", "step-4", "step-5"]
    assert [item["sequence_order"] for item in snap] == [1, 2, 3]

    scrubber = PIIScrubber()
    scrubbed = scrubber.scrub_dict(
        {
            "authorization": "Bearer secret-token",
            "token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjMifQ.signature123",
            "password": "my-password-123",
            "api_key": "sk_live_123456",
            "safe_field": "healthy",
        }
    )
    assert scrubbed["authorization"] == "Bearer [REDACTED]"
    assert scrubbed["token"] == "[REDACTED]"
    assert scrubbed["password"] == "[REDACTED]"
    assert scrubbed["api_key"] == "[REDACTED]"
    assert scrubbed["safe_field"] == "healthy"