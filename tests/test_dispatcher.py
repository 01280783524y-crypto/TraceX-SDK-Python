from __future__ import annotations

import gzip
import json
from pathlib import Path
from typing import Any, Dict, List, Tuple

import tracex
from tracex.buffer import SQLiteBuffer
from tracex.client import Hub
from tracex.dispatcher import BackgroundDispatcher


def test_dispatcher_gzip_compression_threshold_and_auth_header(tmp_path: Path) -> None:
    captured_requests: List[Tuple[str, bytes, Dict[str, str]]] = []

    def mock_transport(url: str, body: bytes, headers: Dict[str, str], timeout: float) -> int:
        captured_requests.append((url, body, dict(headers)))
        return 202

    buf = SQLiteBuffer(db_path=str(tmp_path / "gzip.sqlite3"))
    dispatcher = BackgroundDispatcher(
        project_key="tracex_live_testkey123",
        endpoint="https://edge.example.com/api/v1/crashes",
        origin_endpoint="https://origin.example.com/api/v1/crashes",
        sqlite_buffer=buf,
        transport=mock_transport,
        auto_start=False,
    )

    small_payload = {"exception_type": "ValueError", "error_message": "short"}
    assert dispatcher.dispatch_now(small_payload) is True

    large_payload = {
        "exception_type": "RuntimeError",
        "error_message": "x" * 2048,
    }
    assert dispatcher.dispatch_now(large_payload) is True

    assert len(captured_requests) == 2

    # Small payload (< 1 KB) sent uncompressed
    _, small_body, small_headers = captured_requests[0]
    assert small_headers["X-TraceX-Key"] == "tracex_live_testkey123"
    assert "Content-Encoding" not in small_headers
    assert json.loads(small_body.decode("utf-8")) == small_payload

    # Large payload (> 1 KB) sent with Gzip
    _, large_body, large_headers = captured_requests[1]
    assert large_headers["X-TraceX-Key"] == "tracex_live_testkey123"
    assert large_headers["Content-Encoding"] == "gzip"
    decompressed = gzip.decompress(large_body).decode("utf-8")
    assert json.loads(decompressed) == large_payload

    dispatcher.close()
    buf.close()


def test_dispatcher_edge_to_origin_failover(tmp_path: Path) -> None:
    called_urls: List[str] = []

    def mock_transport(url: str, body: bytes, headers: Dict[str, str], timeout: float) -> int:
        called_urls.append(url)
        if "edge.example.com" in url:
            return 503
        return 200

    buf = SQLiteBuffer(db_path=str(tmp_path / "failover.sqlite3"))
    dispatcher = BackgroundDispatcher(
        project_key="proj_failover",
        endpoint="https://edge.example.com/api/v1/crashes",
        origin_endpoint="https://origin.example.com/api/v1/crashes",
        sqlite_buffer=buf,
        max_retries=0,
        transport=mock_transport,
        auto_start=False,
    )

    delivered = dispatcher.dispatch_now({"exception_type": "TimeoutError"})
    assert delivered is True
    assert called_urls == [
        "https://edge.example.com/api/v1/crashes",
        "https://origin.example.com/api/v1/crashes",
    ]
    assert buf.count() == 0

    dispatcher.close()
    buf.close()


def test_dispatcher_spools_offline_on_503_and_flushes_batch_on_reconnect(tmp_path: Path) -> None:
    network_online = {"state": False}
    batch_deliveries: List[Dict[str, Any]] = []

    def mock_transport(url: str, body: bytes, headers: Dict[str, str], timeout: float) -> int:
        if not network_online["state"]:
            return 503
        raw = gzip.decompress(body) if headers.get("Content-Encoding") == "gzip" else body
        parsed = json.loads(raw.decode("utf-8"))
        if url.endswith("/api/v1/crashes/batch"):
            batch_deliveries.append(parsed)
        return 202

    buf = SQLiteBuffer(db_path=str(tmp_path / "offline.sqlite3"))
    dispatcher = BackgroundDispatcher(
        project_key="proj_offline",
        endpoint="https://edge.example.com/api/v1/crashes",
        origin_endpoint="https://origin.example.com/api/v1/crashes",
        sqlite_buffer=buf,
        max_retries=0,
        transport=mock_transport,
        auto_start=False,
    )

    assert dispatcher.dispatch_now({"id": 1, "error_message": "offline-1"}) is False
    assert dispatcher.dispatch_now({"id": 2, "error_message": "offline-2"}) is False
    assert buf.count() == 2

    # Simulate network recovery on next event
    network_online["state"] = True
    assert dispatcher.dispatch_now({"id": 3, "error_message": "online-3"}) is True
    assert buf.count() == 0
    assert len(batch_deliveries) == 1
    assert [e["id"] for e in batch_deliveries[0]["events"]] == [1, 2]

    dispatcher.close()
    buf.close()


def test_async_client_capture_and_flush_non_blocking(tmp_path: Path) -> None:
    Hub.current().reset()
    received: List[Dict[str, Any]] = []

    def mock_transport(url: str, body: bytes, headers: Dict[str, str], timeout: float) -> int:
        raw = gzip.decompress(body) if headers.get("Content-Encoding") == "gzip" else body
        received.append(json.loads(raw.decode("utf-8")))
        return 202

    tracex.init(
        project_key="proj_async",
        install_hooks=False,
        sqlite_path=str(tmp_path / "client.sqlite3"),
        transport=mock_transport,
    )
    tracex.capture_exception(ZeroDivisionError("async background test"))
    tracex.flush(timeout=2.0)

    assert len(received) == 1
    assert received[0]["exception_type"] == "ZeroDivisionError"
    Hub.current().reset()