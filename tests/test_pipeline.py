"""POC0 流水线单元测试：纯函数层 + 离线端到端。运行：python -m pytest tests/ -q"""
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from poc0 import db, issues  # noqa: E402
from poc0.chem import standardize  # noqa: E402
from poc0.name_struct import lookup, strip_salt_suffix  # noqa: E402


# ---------- chem ----------
def test_standardize_plain():
    m = standardize("CCO")
    assert m.ok and m.base_smiles == "CCO" and len(m.inchikey) == 27


def test_standardize_salt():
    m = standardize("CCCCCCCCCCCCCCCCCC[N+](C)(C)C.[Br-]")
    assert m.ok and m.is_salt and m.salt_form == "[Br-]"
    assert m.base_smiles == "CCCCCCCCCCCCCCCCCC[N+](C)(C)C"


def test_standardize_invalid():
    assert standardize("not_smiles!!").ok is False
    assert standardize("").ok is False


# ---------- name → structure ----------
def test_strip_salt_suffix():
    assert strip_salt_suffix("Acyclovir sodium") == "acyclovir"
    assert strip_salt_suffix("Abacavir sulfate") == "abacavir"
    assert strip_salt_suffix("Acetaminophen") == "acetaminophen"


def test_lookup_dictionary():
    smi, method = lookup("Acetaminophen")
    assert smi and method == "dictionary"


def test_lookup_asset():
    smi, method = lookup("Abacavir sulfate")
    assert smi and method == "asset"


def test_lookup_miss_biologic():
    smi, method = lookup("Adalimumab")
    assert smi == "" and method == "none"


# ---------- issues / db ----------
def test_issue_roundtrip(tmp_path):
    conn = db.reset(tmp_path / "t.db")
    issues.save(conn, issues.Issue(
        run_id="r1", issue_class="C", severity="warning", source_name="x",
        entity_type="label", entity_ref="LT1", detail="conflict", detector="t"))
    n = conn.execute("SELECT COUNT(*) FROM fact_issue").fetchone()[0]
    assert n == 1
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


# ---------- 离线端到端 ----------
def test_offline_e2e(tmp_path):
    from poc0 import qc
    from poc0.run import load_config
    from poc0.fetchers import fixture_from_csv
    from poc0 import loaders

    cfg_file = ROOT / "config" / "datasets.yaml"
    import yaml
    cfg = yaml.safe_load(cfg_file.read_text(encoding="utf-8"))
    conn = db.reset(tmp_path / "e2e.db")
    run_id = "test-run"

    # 仅 dilirank（离线 fixture）
    src = next(s for s in cfg["sources"] if s["name"] == "dilirank")
    fr = fixture_from_csv(str(ROOT / src["fixture"]))
    fr.source_name = "dilirank"
    stats = loaders.load_dilirank(conn, run_id, fr, "test")
    assert stats["rows"] == 1336
    assert stats["term_variants"] >= 3  # 官方数据真实存在 3 条大小写异常

    qc_stats = qc.detect(conn, run_id)
    metrics = qc.compute_metrics(conn)
    # 词典+资产命中 ≥ 1200/1336
    assert metrics["complete_rows"] >= 1200
    assert metrics["field_completeness"] > 0.90
