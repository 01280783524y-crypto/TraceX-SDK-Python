from __future__ import annotations

import gzip
import json
import queue
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib import error as urllib_error
from urllib import request as urllib_request

from tracex.buffer import SQLiteBuffer

DEFAULT_EDGE_ENDPOINT = "https://tracex-edge-ingest.kareemadel10110.workers.dev/api/v1/crashes"
DEFAULT_ORIGIN_ENDPOINT = "https://tracex-api.kareemadel10110.workers.dev/api/v1/crashes"
DEFAULT_QUEUE_MAXSIZE = 500
GZIP_THRESHOLD_BYTES = 1024

TransportCallable = Callable[[str, bytes, Dict[str, str], float], int]


def _default_http_transport(
    url: str,
    body: bytes,
    headers: Dict[str, str],
    timeout: float,
) -> int:
    req = urllib_request.Request(url=url, data=body, headers=headers, method="POST")
    try:
        with urllib_request.urlopen(req, timeout=timeout) as resp:
            return int(getattr(resp, "status", 200))
    except urllib_error.HTTPError as exc:
        return int(exc.code)
    except Exception:
        return 0


def derive_batch_endpoint(single_endpoint: str) -> str:
    clean = single_endpoint.rstrip("/")
    if clean.endswith("/api/v1/crashes"):
        return f"{clean}/batch"
    if clean.endswith("/batch"):
        return clean
    return f"{clean}/batch"


class BackgroundDispatcher:
    """Non-blocking daemon worker with Gzip compression, Edge-to-Origin failover, and SQLite offline spool."""

    def __init__(
        self,
        project_key: str,
        endpoint: str = DEFAULT_EDGE_ENDPOINT,
        origin_endpoint: Optional[str] = DEFAULT_ORIGIN_ENDPOINT,
        sqlite_buffer: Optional[SQLiteBuffer] = None,
        queue_maxsize: int = DEFAULT_QUEUE_MAXSIZE,
        max_retries: int = 2,
        base_backoff_seconds: float = 0.05,
        timeout_seconds: float = 5.0,
        transport: Optional[TransportCallable] = None,
        auto_start: bool = True,
    ) -> None:
        if queue_maxsize <= 0:
            raise ValueError("queue_maxsize must be positive")
        self.project_key = project_key
        self.endpoint = endpoint or DEFAULT_EDGE_ENDPOINT
        self.origin_endpoint = (
            origin_endpoint if origin_endpoint is not None else DEFAULT_ORIGIN_ENDPOINT
        )
        self.buffer = sqlite_buffer if sqlite_buffer is not None else SQLiteBuffer()
        self._owns_buffer = sqlite_buffer is None
        self.max_retries = max(0, max_retries)
        self.base_backoff_seconds = max(0.0, base_backoff_seconds)
        self.timeout_seconds = timeout_seconds
        self._transport: TransportCallable = (
            transport if transport is not None else _default_http_transport
        )

        self._queue: queue.Queue[Optional[Dict[str, Any]]] = queue.Queue(maxsize=queue_maxsize)
        self._stop_event = threading.Event()
        self._flush_lock = threading.RLock()
        self._worker: Optional[threading.Thread] = None

        if auto_start:
            self.start()

    @property
    def queue_size(self) -> int:
        return self._queue.qsize()

    def start(self) -> None:
        if self._worker is not None and self._worker.is_alive():
            return
        self._stop_event.clear()
        self._worker = threading.Thread(
            target=self._worker_loop,
            name="tracex-telemetry-dispatcher",
            daemon=True,
        )
        self._worker.start()

    def enqueue(self, payload: Dict[str, Any]) -> bool:
        if self._stop_event.is_set():
            self.buffer.enqueue(payload)
            return False
        try:
            self._queue.put_nowait(payload)
            return True
        except queue.Full:
            self.buffer.enqueue(payload)
            return False

    def prepare_wire_payload(self, data_obj: Any) -> Tuple[bytes, Dict[str, str]]:
        raw_bytes = json.dumps(data_obj, separators=(",", ":"), default=str).encode("utf-8")
        headers: Dict[str, str] = {
            "Content-Type": "application/json",
            "X-TraceX-Key": self.project_key,
        }
        if len(raw_bytes) > GZIP_THRESHOLD_BYTES:
            compressed = gzip.compress(raw_bytes)
            headers["Content-Encoding"] = "gzip"
            return compressed, headers
        return raw_bytes, headers

    def _candidate_endpoints(self, is_batch: bool = False) -> List[str]:
        endpoints: List[str] = []
        primary = derive_batch_endpoint(self.endpoint) if is_batch else self.endpoint
        endpoints.append(primary)
        if self.origin_endpoint and self.origin_endpoint != self.endpoint:
            secondary = (
                derive_batch_endpoint(self.origin_endpoint)
                if is_batch
                else self.origin_endpoint
            )
            if secondary not in endpoints:
                endpoints.append(secondary)
        return endpoints

    def _send_with_failover_and_retry(self, data_obj: Any, is_batch: bool = False) -> bool:
        body, headers = self.prepare_wire_payload(data_obj)
        endpoints = self._candidate_endpoints(is_batch=is_batch)

        for attempt in range(self.max_retries + 1):
            for url in endpoints:
                status = self._transport(url, body, headers, self.timeout_seconds)
                if 200 <= status < 300:
                    return True
                # 4xx client errors (except 408/429) should not retry endlessly
                if 400 <= status < 500 and status not in (408, 429):
                    return False
            if attempt < self.max_retries and self.base_backoff_seconds > 0:
                time.sleep(self.base_backoff_seconds * (2**attempt))
        return False

    def dispatch_now(self, payload: Dict[str, Any]) -> bool:
        delivered = self._send_with_failover_and_retry(payload, is_batch=False)
        if delivered:
            self.flush_offline_buffer()
            return True
        self.buffer.enqueue(payload)
        return False

    def flush_offline_buffer(self, batch_size: int = 50) -> int:
        with self._flush_lock:
            total_flushed = 0
            while True:
                records = self.buffer.peek_batch(limit=batch_size)
                if not records:
                    break
                batch_payload = {"events": [rec.payload for rec in records]}
                if self._send_with_failover_and_retry(batch_payload, is_batch=True):
                    deleted = self.buffer.delete_ids([rec.id for rec in records])
                    total_flushed += deleted
                else:
                    break
            return total_flushed

    def _worker_loop(self) -> None:
        while not self._stop_event.is_set() or not self._queue.empty():
            try:
                item = self._queue.get(timeout=0.05)
            except queue.Empty:
                continue

            try:
                if item is None:
                    break
                self.dispatch_now(item)
            finally:
                self._queue.task_done()

    def flush(self, timeout: float = 2.0) -> None:
        deadline = time.monotonic() + max(0.0, timeout)
        while not self._queue.empty() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.flush_offline_buffer()

    def close(self, timeout: float = 2.0) -> None:
        if self._stop_event.is_set():
            return
        self._stop_event.set()
        try:
            self._queue.put_nowait(None)
        except queue.Full:
            pass
        if self._worker is not None and self._worker.is_alive():
            self._worker.join(timeout=timeout)
        if self._owns_buffer:
            self.buffer.close()