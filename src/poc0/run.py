"""POC0 流水线编排：采集 → 解析入库 → 质检 → 仲裁应用 → 导出 → 报告。"""
from __future__ import annotations
import argparse
import json
import sys
import uuid
from pathlib import Path

import yaml

from . import audit, db, issues, qc
from . import loaders
from .fetchers import FetchResult, fetch_bytes, fixture_from_csv
from .report import build as build_report

ROOT = Path(__file__).resolve().parents[2]


def load_config(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="poc0", description="POC0 数据治理流水线")
    ap.add_argument("--config", default=str(ROOT / "config" / "datasets.yaml"))
    ap.add_argument("--db", default=None, help="中间层 DB 路径（默认读 config）")
    ap.add_argument("--offline", action="store_true", help="强制使用离线 fixtures")
    ap.add_argument("--keep-db", action="store_true", help="不重建 DB（追加运行）")
    ap.add_argument("--arbitrations", default=str(ROOT / "arbitrations.yaml"))
    ap.add_argument("--outdir", default="reports")
    args = ap.parse_args(argv)

    cfg = load_config(Path(args.config))
    db_path = Path(args.db or cfg["middle_layer_db"])
    run_id = f"run-{uuid.uuid4().hex[:10]}"
    offline = args.offline

    print(f"[poc0] run_id={run_id} db={db_path} offline={offline}")
    conn = (db.connect(db_path) and db.init_schema(conn := db.connect(db_path))) if False else (
        db.connect(db_path) if args.keep_db else db.reset(db_path)
    )
    if args.keep_db:
        db.init_schema(conn)

    audit.log(conn, run_id, "fetch", "run_start", "run", run_id,
              detail={"config": str(args.config), "offline": offline})

    results = {}
    for src in cfg["sources"]:
        name = src["name"]
        print(f"[poc0] == source: {name}")
        fr: FetchResult | None = None
        if src.get("format") == "manual":
            manual_dir = ROOT / src.get("manual_dir", "data/manual/toxric")
            found = sorted(manual_dir.glob("*")) if manual_dir.exists() else []
            if found:
                print(f"[poc0]   manual drop dir has {len(found)} file(s)")
                audit.log(conn, run_id, "fetch", "manual_source_present", "dir",
                          str(manual_dir), detail={"files": [f.name for f in found]})
            else:
                issues.save(conn, issues.Issue(
                    run_id=run_id, issue_class="E", severity="info",
                    source_name=name, entity_type="study", entity_ref="manual-drop",
                    detail=f"{name} 为注册制数据库，未检测到投递文件（预留位）",
                    suggestion="从 toxric.org 注册并导出所需端点文件放入 data/manual/toxric/",
                    detector="manual_slot"))
                audit.log(conn, run_id, "fetch", "manual_source_empty", "dir",
                          str(manual_dir))
            results[name] = {"mode": "manual-slot"}
            continue
        url = src.get("endpoint") or _tdc_url(src)
        fixture = ROOT / src["fixture"] if src.get("fixture") else None
        if offline:
            if fixture and Path(fixture).exists():
                fr = fetch_bytes.__wrapped__ if False else fixture_from_csv(str(fixture))
                fr.source_name = name
                fr.detail["forced_offline"] = True
            else:
                issues.save(conn, issues.Issue(
                    run_id=run_id, issue_class="E", severity="error",
                    source_name=name, entity_type="study", entity_ref="fixture",
                    detail=f"离线模式下找不到 fixture：{fixture}",
                    suggestion="先在线跑一次生成 fixture，或手工放入", detector="fixture_missing"))
                results[name] = {"mode": "failed"}
                continue
        else:
            fr = fetch_bytes(url, name, str(fixture) if fixture else None)
        audit.log(conn, run_id, "fetch", "download", "dataset", name,
                  detail={"mode": fr.mode, "sha256": fr.sha256,
                          "fallback": fr.detail.get("fallback", False),
                          "error": fr.error})
        if fr.mode != "download":
            issues.save(conn, issues.Issue(
                run_id=run_id, issue_class="E", severity="warning",
                source_name=name, entity_type="study", entity_ref="fetch",
                detail=f"上游下载失败，回退离线 fixture（结果仅覆盖头部样本）：{fr.error[:80]}",
                suggestion="检查网络后重跑；确保 CI runner 能访问 fda.gov / dataverse.harvard.edu",
                detector="fetch_fallback"))
        try:
            if name == "dilirank":
                results[name] = loaders.load_dilirank(conn, run_id, fr, url)
            elif name == "ames":
                results[name] = loaders.load_ames(conn, run_id, fr, url)
            elif name == "herg":
                results[name] = loaders.load_herg(conn, run_id, fr, url)
            elif name == "ld50_zhu" or name == "ld50":
                results[name] = loaders.load_ld50(conn, run_id, fr, url)
            elif name == "dili":
                results[name] = loaders.load_dili(conn, run_id, fr, url)
            elif name == "tox21":
                results[name] = loaders.load_tox21(conn, run_id, fr, url)
            else:
                raise ValueError(f"no loader for {name}")
        except Exception as e:  # noqa: BLE001
            issues.save(conn, issues.Issue(
                run_id=run_id, issue_class="E", severity="error",
                source_name=name, entity_type="study", entity_ref="parse",
                detail=f"解析失败：{e}", suggestion="核对上游格式是否变化",
                detector="loader_crash"))
            results[name] = {"mode": "failed", "error": str(e)}
        print(f"[poc0]   -> {results[name]}")

    # 用户裁决接入
    arb = qc.apply_yaml_decisions(conn, run_id, args.arbitrations)
    print(f"[poc0] arbitrations applied: {arb}")

    # 质检
    stats = qc.detect(conn, run_id)
    print(f"[poc0] qc stats: {stats}")

    # 修正 pending 状态：凡进入仲裁表的冲突标签，标 pending 不进训练
    conn.execute("""UPDATE dim_compound_tox SET qc_status='pending'
                    WHERE endpoint='dilirank_concern'
                      AND standard_value='ambiguous_dili_concern'""")
    conn.commit()

    # 导出
    outdir = Path(args.outdir)
    export = qc.export_poc1(conn, outdir / "exports")
    metrics = qc.compute_metrics(conn)
    print(f"[poc0] export: {export}")
    print(f"[poc0] metrics: {metrics}")

    issue_count = conn.execute(
        "SELECT COUNT(*) c FROM fact_issue WHERE run_id=?", (run_id,)).fetchone()["c"]
    # 报告
    html_path = build_report(conn, run_id, outdir / "qc_dashboard.html",
                             {"metrics": metrics, "issue_count": issue_count})

    # 数据浏览页：逐条成功/失败明细 + 转换链路统计（新）
    from .dataset_view import build_browser
    browser_path = build_browser(
        conn, outdir / "data_browser.html",
        {"run_id": run_id, "issue_count": issue_count})

    # 防篡改：校验哈希链 + 写外部锚点（reports/audit_anchor.txt 随产物发布）
    from .audit import verify_chain, last_digest
    chain = verify_chain(conn)
    if not chain["ok"]:
        raise RuntimeError(f"审计链校验失败：{chain}")
    from .audit_verify import write_anchor
    anchor_path = write_anchor(conn, outdir / "audit_anchor.txt")
    print(f"[poc0] 审计链校验通过 ({chain['checked']} 行)，锚点={anchor_path}")
    # run manifest
    manifest = {
        "run_id": run_id, "results": results, "qc_stats": stats,
        "export": export, "metrics": metrics, "issue_count": issue_count,
        "arbitrations": arb,
    }
    (outdir / "run_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8")
    conn.commit()
    conn.close()
    print(f"[poc0] HTML 报告: {html_path}")
    gate = metrics.get("gate_completeness_pass") and metrics.get("gate_pending_pass")
    print(f"[poc0] 质量门禁 {'通过 ✅' if gate else '未过 ❌（见看板）'}")
    return 0


def _tdc_url(src: dict) -> str:
    if src.get("tdc_id"):
        return f"https://dataverse.harvard.edu/api/access/datafile/{src['tdc_id']}"
    raise ValueError("source missing endpoint/tdc_id")


if __name__ == "__main__":
    sys.exit(main())
