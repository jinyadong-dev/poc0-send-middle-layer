"""审计链（ALCOA 只增不改 + 哈希链防篡改检测）。

防篡改设计：
- 只增不改：schema 里 BEFORE UPDATE/DELETE 触发器物理禁止改写审计表；
- 哈希链：每行 row_digest = SHA256(内容 + 前一行 row_digest)。改任何一行，
  该行 row_digest 失配 + 后续行 prev_digest 失配 → 校验工具精确定位被改行；
- 外部锚点：运行末尾把链尾哈希写入 audit_anchor.txt 并 git 提交为外部见证；
  与 Git 历史比对可暴露任何"库内改动"。

row_digest 刻意不含 audit_id（自增序号），以便一次 INSERT 完成、不触发
BEFORE UPDATE 触发器（审计表只允许 INSERT）。
"""
from __future__ import annotations
import hashlib
import json
import sqlite3
from datetime import datetime, timezone

_GENESIS = "GENESIS"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def sha256_of(obj) -> str:
    if isinstance(obj, (bytes, bytearray)):
        return hashlib.sha256(bytes(obj)).hexdigest()
    s = json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def _chain_fields(run_id, stage, action, object_type, object_ref,
                  detail_json, digest, actor, created_at, prev_digest):
    """链字段：row_digest = SHA256( 内容 | prev )。不含 audit_id。"""
    blob = "|".join([run_id, stage, action, str(object_type), str(object_ref),
                     str(detail_json), str(digest), str(actor), created_at,
                     prev_digest])
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def log(conn: sqlite3.Connection, run_id: str, stage: str, action: str,
        object_type: str = "", object_ref: str = "", detail=None,
        digest: str = "", actor: str = "poc0-pipeline") -> None:
    """追加一条审计（哈希链接续），单次 INSERT 完成。"""
    detail_json = json.dumps(detail, ensure_ascii=False, default=str) if detail is not None else ""
    created_at = now_iso()
    cur = conn.execute(
        "SELECT row_digest FROM fact_audit ORDER BY audit_id DESC LIMIT 1").fetchone()
    prev_digest = cur["row_digest"] if cur else _GENESIS
    row_digest = _chain_fields(run_id, stage, action, object_type, object_ref,
                               detail_json, digest, actor, created_at, prev_digest)
    conn.execute(
        """INSERT INTO fact_audit(run_id, stage, action, object_type, object_ref,
                                  detail, digest, prev_digest, row_digest,
                                  actor, created_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (run_id, stage, action, object_type, object_ref,
         detail_json, digest, prev_digest, row_digest, actor, created_at))
    conn.commit()


def last_digest(conn: sqlite3.Connection) -> str:
    cur = conn.execute(
        "SELECT row_digest FROM fact_audit ORDER BY audit_id DESC LIMIT 1").fetchone()
    return cur["row_digest"] if cur else _GENESIS


def verify_chain(conn: sqlite3.Connection) -> dict:
    """重放哈希链，返回 {ok, checked, first_broken_id, reason}。"""
    rows = conn.execute(
        """SELECT audit_id, run_id, stage, action, object_type, object_ref, detail,
                  digest, prev_digest, row_digest, actor, created_at
           FROM fact_audit ORDER BY audit_id""").fetchall()
    prev = _GENESIS
    checked = 0
    for r in rows:
        expect = _chain_fields(r["run_id"], r["stage"], r["action"],
                               r["object_type"], r["object_ref"], r["detail"],
                               r["digest"], r["actor"], r["created_at"], prev)
        if r["row_digest"] != expect:
            return {"ok": False, "checked": checked,
                    "first_broken_id": r["audit_id"], "reason": "content digest mismatch",
                    "run_id": r["run_id"], "stage": r["stage"], "action": r["action"]}
        if r["prev_digest"] != prev:
            return {"ok": False, "checked": checked,
                    "first_broken_id": r["audit_id"], "reason": "prev_digest mismatch",
                    "run_id": r["run_id"], "stage": r["stage"], "action": r["action"]}
        prev = r["row_digest"]
        checked += 1
    return {"ok": True, "checked": checked}
