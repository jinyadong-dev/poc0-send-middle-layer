"""数据源采集器：官方下载 + 优雅降级到离线 fixture。

原则（方案文档 4.1）：
- 上游失败不阻塞流水线：记录审计 + B/E 类问题，回退 fixture；
- 原始字节先算 SHA-256 再解析（溯源与去重）。
"""
from __future__ import annotations
import hashlib
import io
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

import pandas as pd

FETCH_TIMEOUT = 120
RETRIES = 2

@dataclass
class FetchResult:
    ok: bool
    source_name: str
    mode: str = ""                 # download | fixture | failed
    data: Optional[bytes] = None
    sha256: str = ""
    error: str = ""
    detail: dict = field(default_factory=dict)


def _http_get(url: str, timeout: int = FETCH_TIMEOUT) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "poc0-pipeline/0.1 (research; contact: poc0)"})
    last = None
    for attempt in range(RETRIES + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"download failed after {RETRIES+1} attempts: {last}")


def fetch_bytes(url: str, source_name: str, fixture: Optional[str] = None,
                fixture_rows: int = 50) -> FetchResult:
    """下载原始字节；失败时回退 fixture（并标记 mode=fixture）。"""
    try:
        raw = _http_get(url)
        return FetchResult(ok=True, source_name=source_name, mode="download",
                           data=raw, sha256=hashlib.sha256(raw).hexdigest())
    except Exception as e:  # noqa: BLE001
        if fixture and Path(fixture).exists():
            raw = Path(fixture).read_bytes()
            return FetchResult(ok=True, source_name=source_name, mode="fixture",
                               data=raw, sha256=hashlib.sha256(raw).hexdigest(),
                               error=str(e),
                               detail={"fallback": True, "fixture": fixture})
        return FetchResult(ok=False, source_name=source_name, mode="failed", error=str(e))


# ---------- 各数据集解析 ----------

def parse_dilirank(xlsx_bytes: bytes, sheet: str = "version 2") -> pd.DataFrame:
    """FDA DILIrank 2.0 Excel：sheet 'version 2'，第 0 行是表标题，第 1 行是列名。"""
    df = pd.read_excel(io.BytesIO(xlsx_bytes), sheet_name=sheet, header=1)
    df.columns = [str(c).strip() for c in df.columns]
    df = df.dropna(subset=["LTKBID"])
    df = df.loc[:, ~df.columns.str.startswith("Unnamed")]
    df = df.dropna(axis=1, how="all")
    return df


def parse_tdc_tsv(tsv_bytes: bytes) -> pd.DataFrame:
    """TDC dataverse 原生 TSV（制表符，含引号包装）。"""
    df = pd.read_csv(io.BytesIO(tsv_bytes), sep="\t", dtype=str, keep_default_na=False)
    for c in df.columns:
        df[c] = df[c].str.strip().str.strip('"')
    return df


def fixture_from_csv(path: str) -> FetchResult:
    p = Path(path)
    raw = p.read_bytes()
    return FetchResult(ok=True, source_name=p.stem, mode="fixture",
                       data=raw, sha256=hashlib.sha256(raw).hexdigest())
