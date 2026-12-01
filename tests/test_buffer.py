from __future__ import annotations

from pathlib import Path

from tracex.buffer import DEFAULT_MAX_OFFLINE_RECORDS, SQLiteBuffer


def test_sqlite_buffer_creates_schema_and_enforces_fifo_cap(tmp_path: Path) -> None:
    db_file = tmp_path / "crashes.sqlite3"
    buf = SQLiteBuffer(db_path=str(db_file), max_records=DEFAULT_MAX_OFFLINE_RECORDS)

    for idx in range(1, 106):
        buf.enqueue({"event_seq": idx, "error_message": f"error-{idx}"})

    assert buf.count() == 100
    records = buf.peek_batch(limit=100)
    assert len(records) == 100
    assert records[0].payload["event_seq"] == 6
    assert records[-1].payload["event_seq"] == 105

    deleted = buf.delete_ids([records[0].id, records[1].id])
    assert deleted == 2
    assert buf.count() == 98
    buf.close()


def test_sqlite_buffer_persists_across_reopen(tmp_path: Path) -> None:
    db_file = tmp_path / "persistent.sqlite3"
    buf1 = SQLiteBuffer(db_path=str(db_file), max_records=10)
    buf1.enqueue({"project_key": "proj_1", "exception_type": "ValueError"})
    buf1.enqueue({"project_key": "proj_1", "exception_type": "KeyError"})
    buf1.close()

    buf2 = SQLiteBuffer(db_path=str(db_file), max_records=10)
    assert buf2.count() == 2
    batch = buf2.peek_batch(limit=10)
    assert [r.payload["exception_type"] for r in batch] == ["ValueError", "KeyError"]
    buf2.clear()
    assert buf2.count() == 0
    buf2.close()