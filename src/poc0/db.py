"""SQLite 中间层连接与初始化。"""
from __future__ import annotations
import sqlite3
from pathlib import Path
from typing import Optional

SCHEMA_PATH = Path(__file__).resolve().parents[2] / "config" / "schema.sql"


def connect(db_path: str | Path) -> sqlite3.Connection:
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_schema(conn: sqlite3.Connection, schema_path: Optional[Path] = None) -> None:
    schema = (schema_path or SCHEMA_PATH).read_text(encoding="utf-8")
    conn.executescript(schema)
    conn.commit()


def reset(db_path: str | Path, schema_path: Optional[Path] = None) -> sqlite3.Connection:
    """全新建库（POC0 每次运行重建，保证可再现性）。"""
    db_path = Path(db_path)
    if db_path.exists():
        db_path.unlink()
    conn = connect(db_path)
    init_schema(conn, schema_path)
    return conn
