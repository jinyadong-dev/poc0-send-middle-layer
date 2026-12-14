"""fact_audit 防篡改校验工具（CLI + API）。

用法：
  python -m poc0.audit_verify verify --db <db>            # 校验哈希链完整性
  python -m poc0.audit_verify anchor  --db <db> --out <file>  # 写外部锚点(链尾哈希)
  python -m poc0.audit_verify status --db <db>            # 汇总审计概览

锚点是"外部不可变见证"：run.py 在每次运行末尾自动把链尾哈希写入 audit_anchor.txt
并 git 提交。此后任何人改库（即使是合法 DBA），只要重放链与锚点不一致即被检出。
"""
from __future__ import annotations
import argparse
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from . import audit


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def status(conn: sqlite3.Connection) -> dict:
    total = conn.execute("SELECT COUNT(*) c FROM fact_audit").fetchone()["c"]
    runs = conn.execute(
        "SELECT COUNT(DISTINCT run_id) c FROM fact_audit").fetchone()["c"]
    stages = {r["stage"]: r["n"] for r in conn.execute(
        "SELECT stage, COUNT(*) n FROM fact_audit GROUP BY stage")}
    actors = {r["actor"]: r["n"] for r in conn.execute(
        "SELECT actor, COUNT(*) n FROM fact_audit GROUP BY actor")}
    first = conn.execute("SELECT MIN(created_at) c FROM fact_audit").fetchone()["c"]
    last = conn.execute("SELECT MAX(created_at) c FROM fact_audit").fetchone()["c"]
    return {"total_rows": total, "runs": runs, "stages": stages,
            "actors": actors, "first_at": first, "last_at": last}


def write_anchor(conn: sqlite3.Connection, out_path: str) -> str:
    tail = audit.last_digest(conn)
    total = conn.execute("SELECT COUNT(*) c FROM fact_audit").fetchone()["c"]
    anchor = (f"# POC0 fact_audit hash-chain anchor\n"
              f"anchor_at: {_now()}\n"
              f"chain_tail_digest: {tail}\n"
              f"audit_rows: {total}\n")
    Path(out_path).write_text(anchor, encoding="utf-8")
    return tail


def check_anchor(conn: sqlite3.Connection, anchor_path: str) -> dict:
    """与锚点文件比对链尾，返回是否一致。"""
    p = Path(anchor_path)
    if not p.exists():
        return {"ok": False, "reason": "anchor file not found", "path": anchor_path}
    tail = None
    for line in p.read_text(encoding="utf-8").splitlines():
        if line.startswith("chain_tail_digest:"):
            tail = line.split(":", 1)[1].strip()
    if not tail:
        return {"ok": False, "reason": "anchor has no chain_tail_digest"}
    cur = audit.last_digest(conn)
    return {"ok": cur == tail, "expected": tail, "actual": cur}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="poc0-audit", description="fact_audit 防篡改校验")
    ap.add_argument("--db", default="output/send_middle_layer.db")
    sub = ap.add_subparsers(dest="cmd", required=True)
    pv = sub.add_parser("verify", help="校验哈希链完整性")
    pv.add_argument("--db", default=None, help="DB 路径（覆盖主参数）")
    pv.add_argument("--anchor", default=None, help="若给锚点文件，同时比对链尾")
    pa = sub.add_parser("anchor", help="写出外部锚点（链尾哈希）")
    pa.add_argument("--db", default=None, help="DB 路径（覆盖主参数）")
    pa.add_argument("--out", default="reports/audit_anchor.txt")
    ps = sub.add_parser("status", help="审计概览")
    ps.add_argument("--db", default=None, help="DB 路径（覆盖主参数）")
    args = ap.parse_args(argv)

    db = args.db or getattr(args, 'db', None) or "output/send_middle_layer.db"
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    if args.cmd == "verify":
        r = audit.verify_chain(conn)
        print(json_dump({"chain": r}))
        if args.anchor:
            a = check_anchor(conn, args.anchor)
            print(json_dump({"anchor": a}))
        return 0 if (r["ok"] and (not args.anchor or a["ok"])) else 1
    elif args.cmd == "anchor":
        tail = write_anchor(conn, args.out)
        print(f"anchor written: {args.out}\nchain_tail={tail}")
        return 0
    elif args.cmd == "status":
        print(json_dump(status(conn)))
        return 0


def json_dump(obj) -> str:
    import json
    return json.dumps(obj, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    raise SystemExit(main())
