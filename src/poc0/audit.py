"""审计链（ALCOA 只增不改）：每次动作写 fact_audit。"""
from __future__ import annotations
import hashlib
import json
import sqlite3
from datetime import datetime, timezone


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def sha256_of(obj) -> str:
    if isinstance(obj, bytes):
        return hashlib.sha256(obj).hexdigest()
    s = json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def log(conn: sqlite3.Connection, run_id: str, stage: str, action: str,
        object_type: str = "", object_ref: str = "", detail=None,
        digest: str = "", actor: str = "poc0-pipeline") -> None:
    conn.execute(
        """INSERT INTO fact_audit(run_id, stage, action, object_type, object_ref,
                                   detail, digest, actor, created_at)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        (run_id, stage, action, object_type, object_ref,
         json.dumps(detail, ensure_ascii=False, default=str) if detail is not None else "",
         digest, actor, now_iso()),
    )
