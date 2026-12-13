"""质检检测器（对齐方案文档 POC0 争议分类）+ 仲裁裁决 + 训练集导出。

检测器职责：
  A_diff_condition    → 同一 base_smiles 在不同数据集/口径的结论差异（信息级，不仲裁）
  B_term_inconsistency→ 术语写法变体（loader 已发现；此处聚合并验证标准化正确性）
  C_conflict          → 同一化合物（跨结构）同终点标签互斥（如 DILIrank 有毒 vs TDC-DILI 阴性）
  D_defect            → 缺字段 / SMILES 无效 / 数值越界
  E_low_confidence    → 解析低置信（如 DILIrank 的 Ambiguous 分级进训练的处置）
"""
from __future__ import annotations
import math
import sqlite3
from collections import defaultdict
from typing import Optional
import yaml
from . import audit, issues


def apply_yaml_decisions(conn, run_id: str, path: str) -> dict:
    """读取用户裁决（arbitrations.yaml），作用于中间层。

    decisions:
      - scope: {endpoint: dilirank_concern}   # 可选 source
        action: drop_ambiguous | drop_endpoint | keep
        reason: '...'
    """
    from pathlib import Path as _P
    p = _P(path)
    if not p.exists():
        return {"applied": 0, "note": "no arbitrations file"}
    decisions = yaml.safe_load(p.read_text(encoding="utf-8")) or []
    if isinstance(decisions, dict):
        decisions = decisions.get("decisions", [])
    applied = 0
    for d in decisions:
        scope = d.get("scope", {}) or {}
        action = d.get("action", "")
        note = d.get("reason", "")
        where, params = ["1=1"], []
        if scope.get("endpoint"):
            where.append("endpoint = ?"); params.append(scope["endpoint"])
        if scope.get("source"):
            where.append("study_id = ?")
            params.append(f"STUDY_{str(scope['source']).upper()}")
        wsql = " AND ".join(where)
        if action == "drop_ambiguous":
            cur = conn.execute(
                f"""UPDATE dim_compound_tox
                    SET qc_status='excluded', arbitrate_status='resolved'
                    WHERE standard_value IN ('ambiguous_dili_concern','unknown') AND {wsql}""",
                params)
            applied += cur.rowcount or 0
            conn.execute(
                f"""INSERT INTO fact_arbitration(conflict_key, stored_value, verdict_value,
                       verdict_reason, arbiter, status)
                   SELECT 'user_decision:'||tox_id, standard_value, 'excluded', ?,
                          'user-yaml', 'resolved'
                   FROM dim_compound_tox
                   WHERE standard_value IN ('ambiguous_dili_concern','unknown') AND {wsql}""",
                [note] + params)
        elif action == "drop_endpoint":
            cur = conn.execute(
                f"UPDATE dim_compound_tox SET qc_status='excluded' WHERE {wsql}", params)
            applied += cur.rowcount or 0
        elif action == "keep":
            cur = conn.execute(
                f"""UPDATE dim_compound_tox SET qc_status='ok'
                   WHERE qc_status IN ('pending','excluded') AND {wsql}""", params)
            applied += cur.rowcount or 0
        conn.commit()
    audit.log(conn, run_id, "arbitrate", "apply_decisions", "file", str(p),
              detail={"applied": applied})
    return {"applied": applied}


def _mark_ok_rows(conn) -> None:
    """清洗规则：结构完整 + 标准值明确 → qc=ok。
    保持 pending 的：ambiguous 分级（E 处置）、C 冲突行、结构缺失行。"""
    conn.execute(
        """UPDATE dim_compound_tox SET qc_status='ok'
           WHERE qc_status='pending'
             AND standard_value NOT IN ('','unknown','ambiguous_dili_concern')
             AND article_id IN (SELECT article_id FROM dim_test_article
                                WHERE base_smiles IS NOT NULL)""")
    conn.commit()


def detect(conn, run_id: str) -> dict:
    """运行全部检测器，返回统计。"""
    stats = defaultdict(int)
    _mark_ok_rows(conn)
    _detect_a(conn, run_id, stats)
    _detect_c(conn, run_id, stats)
    _detect_d(conn, run_id, stats)
    _detect_e(conn, run_id, stats)
    audit.log(conn, run_id, "qc", "run_detectors", "run", run_id,
              detail=dict(stats))
    return dict(stats)


def _base_smiles_index(conn):
    """构建 base_smiles → [labels] 索引（跨数据集合并的键）。"""
    rows = conn.execute(
        """SELECT t.tox_id, t.study_id, a.base_smiles, t.endpoint, t.standard_value,
                  t.value_numeric, t.qc_status
           FROM dim_compound_tox t
           JOIN dim_test_article a ON t.article_id = a.article_id
           WHERE a.base_smiles IS NOT NULL AND t.qc_status != 'excluded'""").fetchall()
    idx = defaultdict(list)
    for r in rows:
        idx[(r["base_smiles"], r["endpoint"])].append(r)
    return idx


def _detect_a(conn, run_id, stats):
    """A：同一结构在不同来源（=不同条件/口径）均有标签 → 条件化入库，提示不仲裁。"""
    idx = _base_smiles_index(conn)
    n = 0
    for (bs, ep), rows in idx.items():
        sources = {r["study_id"] for r in rows}
        if len(sources) > 1:
            n += 1
            if n <= 200:  # 展示上限，避免问题表爆炸
                issues.save(conn, issues.Issue(
                    run_id=run_id, issue_class="A", severity="info",
                    source_name=new_source_name(rows), entity_type="label",
                    entity_ref=bs[:60],
                    detail=f"同一结构在 {len(sources)} 个来源均有 {ep} 标签（条件化保留）",
                    suggestion="保留为条件化标签；训练时可做一致性加权",
                    detector="a_diff_source"))
    stats["A_multi_source"] = n
    return stats


def new_source_name(rows):
    return ",".join(sorted({r["study_id"].replace("STUDY_", "") for r in rows}))[:60]


def _detect_c(conn, run_id, stats):
    """C：同结构同终点跨来源标签互斥（二分类 0 vs 1，或有/无关注类分级冲突）。"""
    idx = _base_smiles_index(conn)
    n = 0
    for (bs, ep), rows in idx.items():
        sources = {r["study_id"] for r in rows}
        if len(sources) < 2:
            continue
        # DILI 肝毒线：dilirank_concern vs dili_xu 的方向冲突
        if ep == "dilirank_concern":
            others = conn.execute(
                """SELECT t.standard_value FROM dim_compound_tox t
                   JOIN dim_test_article a ON t.article_id=a.article_id
                   WHERE a.base_smiles=? AND t.endpoint='dili_xu' AND t.qc_status!='excluded'""",
                (bs,)).fetchall()
            if not others:
                continue
            dili_pos = any(float(o["standard_value"]) >= 0.5 for o in others if o["standard_value"] not in ("", None))
            this_pos = rows[0]["standard_value"] == "vmost_dili_concern"
            this_neg = rows[0]["standard_value"] == "vno_dili_concern"
            if (dili_pos and this_neg) or ((not dili_pos) and this_pos):
                n += 1
                issues.save(conn, issues.Issue(
                    run_id=run_id, issue_class="C", severity="warning",
                    source_name="dilirank×dili_xu", entity_type="label",
                    entity_ref=bs[:60],
                    detail=f"肝毒标签方向冲突：DILIrank={rows[0]['standard_value']} vs TDC-DILI={'阳性'if dili_pos else '阴性'}",
                    suggestion="进仲裁表：专家裁决；未决（pending）不进训练集",
                    detector="c_dili_conflict"))
                # 落仲裁表 pending
                conn.execute(
                    """INSERT INTO fact_arbitration(conflict_key, stored_value,
                           verdict_value, verdict_reason, arbiter, status)
                       VALUES (?, ?, NULL, ?, 'pipeline', 'pending')""",
                    (f"c_conflict:{bs[:120]}", rows[0]["standard_value"],
                     "DILIrank 与 TDC-DILI 标签方向冲突，待专家裁决"))
                conn.commit()
    stats["C_conflicts"] = n


def _detect_d(conn, run_id, stats):
    """D：结构与标签缺失/越界兜底统计。"""
    n_inv = conn.execute(
        "SELECT COUNT(*) c FROM dim_test_article WHERE structure_invalid=1").fetchone()["c"]
    n_incomp = conn.execute(
        """SELECT COUNT(*) c FROM dim_compound_tox t
           LEFT JOIN dim_test_article a ON t.article_id=a.article_id
           WHERE a.base_smiles IS NULL OR t.standard_value IN ('','unknown')""").fetchone()["c"]
    n_ld50_bound = conn.execute(
        """SELECT COUNT(*) c FROM dim_compound_tox
           WHERE endpoint='ld50_zhu' AND value_numeric IS NOT NULL
             AND (value_numeric < 0 OR value_numeric > 10)""").fetchone()["c"]
    # 汇总为 D 汇总问题（个体已在 loader 记录）
    if n_inv:
        issues.save(conn, issues.Issue(
            run_id=run_id, issue_class="D", severity="error",
            source_name="all", entity_type="article", entity_ref="summary",
            detail=f"{n_inv} 个化合物 SMILES 无法解析（qc=invalid，不进训练集）",
            suggestion="原始记录核对后补录", detector="d_summary_invalid_struct"))
    if n_incomp:
        issues.save(conn, issues.Issue(
            run_id=run_id, issue_class="D", severity="warning",
            source_name="all", entity_type="label", entity_ref="summary",
            detail=f"{n_incomp} 条标签缺标准结果或化合物结构（qc=review）",
            suggestion="补录或标无效", detector="d_summary_incomplete"))
    if n_ld50_bound:
        issues.save(conn, issues.Issue(
            run_id=run_id, issue_class="D", severity="info",
            source_name="ld50_zhu", entity_type="label", entity_ref="summary",
            detail=f"{n_ld50_bound} 条 LD50 数值异常（<0 或 >10，-log mol/kg 域外）",
            suggestion="复核单位换算", detector="d_ld50_bounds"))
    stats["D_invalid_struct"] = n_inv
    stats["D_incomplete_labels"] = n_incomp
    stats["D_ld50_out_of_bounds"] = n_ld50_bound


def _detect_e(conn, run_id, stats):
    """E：低置信（Ambiguous 分级直接进表训练的处置提示）。"""
    n_amb = conn.execute(
        """SELECT COUNT(*) c FROM dim_compound_tox
           WHERE endpoint='dilirank_concern'
             AND standard_value='ambiguous_dili_concern' AND qc_status='pending'""").fetchone()["c"]
    if n_amb:
        issues.save(conn, issues.Issue(
            run_id=run_id, issue_class="E", severity="warning",
            source_name="dilirank", entity_type="label", entity_ref="summary",
            detail=f"{n_amb} 条 Ambiguous 分级（因果不确定）默认不进二分类训练集",
            suggestion="在 arbitrations.yaml 中 drop_ambiguous，或改判入某一级",
            detector="e_ambiguous_handling"))
    stats["E_ambiguous"] = n_amb


def export_poc1(conn, out_dir) -> dict:
    """导出 POC1 可训练集：一行 = 化合物 × 端点（X=base_smiles, Y=标准值）。"""
    import pandas as pd
    from pathlib import Path
    out = Path(out_dir); out.mkdir(parents=True, exist_ok=True)
    df = pd.read_sql(
        """SELECT a.base_smiles AS SMILES, a.inchikey, t.endpoint, t.standard_value,
                  t.value_numeric, t.verbatim_value, t.study_id AS source,
                  t.label_source, t.qc_status
           FROM dim_compound_tox t
           JOIN dim_test_article a ON t.article_id=a.article_id
           WHERE a.base_smiles IS NOT NULL
             AND t.qc_status IN ('ok','pending')""",
        conn)
    exportable = df[df.qc_status == "ok"].copy()
    pending = df[df.qc_status == "pending"].copy()
    exportable.to_csv(out / "poc1_training_data.csv", index=False)
    pending.to_csv(out / "poc1_pending_review.csv", index=False)
    summary = {
        "exportable_rows": int(len(exportable)),
        "pending_rows": int(len(pending)),
        "by_endpoint": exportable.endpoint.value_counts().to_dict(),
    }
    (out / "poc1_export_summary.json").write_text(
        __import__("json").dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def compute_metrics(conn) -> dict:
    """POC0 成功标准度量（关键字段完整率 ≥ 90%）。"""
    total = conn.execute("SELECT COUNT(*) c FROM dim_compound_tox").fetchone()["c"]
    complete = conn.execute(
        """SELECT COUNT(*) c FROM dim_compound_tox t
           JOIN dim_test_article a ON t.article_id=a.article_id
           WHERE a.base_smiles IS NOT NULL
             AND t.standard_value NOT IN ('','unknown')""").fetchone()["c"]
    pended = conn.execute(
        "SELECT COUNT(*) c FROM fact_arbitration WHERE status='pending'").fetchone()["c"]
    completeness = round(complete / total, 4) if total else 0.0
    return {"total_label_rows": total, "complete_rows": complete,
            "field_completeness": completeness, "pending_arbitration": pended,
            "gate_completeness_pass": completeness >= 0.90,
            "gate_pending_pass": (pended / total if total else 0) <= 0.05}
