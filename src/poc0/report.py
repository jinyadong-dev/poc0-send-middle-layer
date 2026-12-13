"""HTML 质检看板：中间层数据质量报告（自包含单文件，可直接浏览器打开）。

设计要点（POC0 验收面向"用户接入"）：
- 看板即数据 + 看板即裁决入口：内置 arbitrations.yaml 生成器（复制粘贴回工作流）
- 全静态、零依赖（无 JS 框架），数据以 JSON 内嵌
"""
from __future__ import annotations
import html
import json
import sqlite3
from collections import defaultdict
from datetime import datetime
from pathlib import Path

SCRIPT_BODY = r"""const ISSUES = __ISSUES_JSON__;
const CLASS_DOC = __CLASS_DOC_JSON__;
let activeTab = "ALL";
function fmt(s) { return String(s == null ? "" : s); }
const ESC_MAP = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" };
function esc(s) { return fmt(s).replace(/[&<>"]/g, c => ESC_MAP[c]); }
function counts() {
  const m = {};
  ISSUES.forEach(i => m[i.issue_class] = (m[i.issue_class]||0)+1);
  return m;
}
function renderTabs() {
  const m = counts();
  const tabs = ["ALL", "A", "B", "C", "D", "E"];
  document.getElementById("tabs").innerHTML = tabs.map(t => {
    const n = t === "ALL" ? ISSUES.length : (m[t]||0);
    return `<div class="tab ${t===activeTab?'active':''}" data-t="${t}">${t==="ALL"?"全部":t + " 类"}<span class="n">${n}</span></div>`;
  }).join("");
  document.querySelectorAll(".tab").forEach(el =>
    el.onclick = () => { activeTab = el.dataset.t; renderTabs(); renderRows(); });
}
function renderRows() {
  const q = document.getElementById("filter").value.trim().toLowerCase();
  const rows = ISSUES.filter(i =>
      (activeTab === "ALL" || i.issue_class === activeTab) &&
      (!q || (i.detail+i.verbatim+i.entity_ref+i.source_name).toLowerCase().includes(q)));
  const body = document.querySelector("#issues tbody");
  const clsDoc = CLASS_DOC;
  body.innerHTML = rows.map(i => `
    <tr>
      <td><span class="badge b${i.issue_class}" title="${esc(clsDoc[i.issue_class]||"")}">${i.issue_class}</span></td>
      <td>${esc(i.source_name)}</td>
      <td class="monospace">${esc(i.entity_ref)}</td>
      <td class="${'sev-' + (i.severity[0]||'i')}">${esc(i.severity)}</td>
      <td>${esc(i.detail)}${i.detector?`<div class="monospace" style="color:var(--muted)">[${esc(i.detector)}]</div>`:""}</td>
      <td>${esc(i.suggestion)}${i.verbatim?`<div class="monospace" style="color:var(--muted)">原值: ${esc(i.verbatim)}</div>`:""}</td>
    </tr>`).join("") || `<tr><td colspan="6" style="text-align:center;color:var(--muted)">无匹配问题 🎉</td></tr>`;
  document.getElementById("filter").oninput = renderRows;
}
renderTabs(); renderRows();
"""

TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<title>POC0 · SEND 中间层质检看板</title>
<style>
  :root {{
    --bg: #f6f8fa; --card: #fff; --ink: #1f2328; --muted: #6e7781;
    --line: #d0d7de; --accent: #0969da;
    --A: #1a7f37; --B: #9a6700; --C: #cf222e; --D: #8250df; --E: #bf8700;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; background: var(--bg); color: var(--ink);
         font-family: -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif; }}
  header {{ background: linear-gradient(120deg,#0d1b2a,#1b4965); color:#fff; padding: 28px 32px; }}
  header h1 {{ margin: 0 0 6px; font-size: 22px; }}
  header .sub {{ color:#bcd3e8; font-size: 13px; }}
  main {{ max-width: 1200px; margin: 24px auto; padding: 0 16px; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 12px; }}
  .kpis {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px; margin-bottom: 16px; }}
  .card {{ background: var(--card); border: 1px solid var(--line); border-radius: 10px; padding: 16px; }}
  .kpi .num {{ font-size: 26px; font-weight: 700; }}
  .kpi .lbl {{ color: var(--muted); font-size: 12px; margin-top: 2px; }}
  .pass {{ color: var(--A); }} .fail {{ color: var(--C); }}
  h2 {{ font-size: 16px; margin: 20px 0 10px; }}
  .tabs {{ display: flex; gap: 8px; flex-wrap: wrap; margin: 14px 0; }}
  .tab {{ border: 1px solid var(--line); background: #fff; padding: 6px 14px;
          border-radius: 999px; cursor: pointer; font-size: 13px; }}
  .tab.active {{ background: var(--ink); color: #fff; border-color: var(--ink); }}
  .tab .n {{ opacity: .75; margin-left: 4px; }}
  table {{ width: 100%; border-collapse: collapse; background: #fff;
           border: 1px solid var(--line); border-radius: 10px; overflow: hidden; }}
  th, td {{ padding: 8px 10px; font-size: 13px; border-bottom: 1px solid var(--line); text-align: left; }}
  th {{ background: #eaeef2; position: sticky; top: 0; }}
  tr:hover {{ background: #f3f6fa; }}
  .badge {{ display: inline-block; padding: 1px 8px; border-radius: 999px;
            font-size: 12px; font-weight: 600; color: #fff; }}
  .bA {{ background: var(--A); }} .bB {{ background: var(--B); }}
  .bC {{ background: var(--C); }} .bD {{ background: var(--D); }} .bE {{ background: var(--E); }}
  .sev-i {{ color: var(--muted); }} .sev-w {{ color: #9a6700; }} .sev-e {{ color: var(--C); font-weight:600; }}
  input#filter {{ width: 260px; padding: 6px 10px; border: 1px solid var(--line); border-radius: 8px; }}
  details {{ margin: 8px 0; }}
  pre {{ background: #f6f8fa; border:1px solid var(--line); padding: 12px; border-radius:8px;
        overflow: auto; font-size: 12px; }}
  code {{ background:#eef; padding: 1px 5px; border-radius: 4px; }}
  footer {{ text-align: center; color: var(--muted); font-size: 12px; margin: 28px 0 12px; }}
  .monospace {{ font-family: ui-monospace, Menlo, Consolas, monospace; font-size: 12px; }}
</style>
</head>
<body>
<header>
  <h1>POC0 · SEND 中间层质检看板</h1>
  <div class="sub">非临床高质量数据集 POC0 —— 公开毒理数据注入 SEND 中间层的数据治理报告</div>
  <div class="sub">Run: {run_id} · 生成时间: {generated} ·
  <a class="toplink" href="./data_browser.html" style="color:#ffd66b">📊 查看数据浏览与分析（逐条明细）→</a></div>
</header>
<main>

<h2>① 总览指标</h2>
<div class="kpis">
  {kpi_cards}
</div>

<h2>② 数据集载入概况</h2>
{dataset_table}

<h2>③ 治理问题（A–E 争议分类）</h2>
<div class="tabs" id="tabs"></div>
<div style="margin:10px 0"><input id="filter" placeholder="筛选：化合物 / 来源 / 描述…"></div>
<table id="issues">
  <thead><tr><th style="width:40px">类别</th><th style="width:60px">数据集</th>
  <th style="width:110px">对象</th><th style="width:50px">级别</th><th>详情</th>
  <th style="width:30%">建议 / 原文</th></tr></thead>
  <tbody></tbody>
</table>

<h2>④ 仲裁与裁决接入</h2>
<div class="card" style="line-height:1.8">
  <b>用户接入方式（闭环三步）：</b><br>
  1️⃣ 在看板 Class C 问题中查看每个冲突的 <code>conflict_key</code>；<br>
  2️⃣ 在仓库 <code>arbitrations.yaml</code> 中新增裁决（drop_ambiguous / drop_endpoint / keep + reason）；<br>
  3️⃣ 提交后 GitHub Actions 自动重跑，裁决生效，训练集更新。<br>
  下面是本次运行根据当前问题<b>自动生成的裁决草案</b>，可复制到 <code>arbitrations.yaml</code>：<br>
  <details open><summary>arbitrations.yaml 草案（点击复制后按需修改）</summary>
  <pre id="yamlDraft">{yaml_draft}</pre>
  </details>
</div>

<h2>⑤ 终点 × 来源矩阵（POC1 数据面）</h2>
{endpoint_matrix}

</main>
<footer>华为×谷硅 非临床高质量数据集 POC0 · 数据从源头满足 ALCOA+：原始不可改、全程可追溯 ·
  <a href="./data_browser.html">数据浏览/逐条明细</a></footer>
<script>
__SCRIPT_BODY__</script>
</body>
</html>
"""


def build(db: sqlite3.Connection, run_id: str, out_path: str, meta: dict) -> str:
    metrics = meta.get("metrics", {})
    gate_ok = metrics.get("gate_completeness_pass") and metrics.get("gate_pending_pass")

    kpis = [
        ("标签总行数", metrics.get("total_label_rows", 0), ""),
        ("结构完整行数", metrics.get("complete_rows", 0), ""),
        ("关键字段完整率", f"{metrics.get('field_completeness', 0):.1%}",
         "pass" if metrics.get("gate_completeness_pass") else "fail"),
        ("待裁决条目", metrics.get("pending_arbitration", 0),
         "pass" if metrics.get("gate_pending_pass") else "fail"),
        ("治理问题总数", meta.get("issue_count", 0), ""),
    ]
    kpi_cards = "".join(
        f'<div class="card kpi"><div class="num {cls}">{val}</div>'
        f'<div class="lbl">{lbl}</div></div>'
        for lbl, val, cls in kpis)

    # 数据集概况
    ds_rows = db.execute(
        """SELECT s.source_name, s.source_version, COUNT(t.tox_id) n
           FROM dim_study s LEFT JOIN dim_compound_tox t ON t.study_id=s.study_id
           GROUP BY s.study_id ORDER BY n DESC""").fetchall()
    dataset_table = "<table><thead><tr><th>数据集（伪研究）</th><th>版本</th><th>标签行数</th></tr></thead><tbody>"
    dataset_table += "".join(
        f"<tr><td>{html.escape(r['source_name'])}</td><td>{html.escape(r['source_version'] or '')}</td>"
        f"<td>{r['n']}</td></tr>" for r in ds_rows)
    dataset_table += "</tbody></table>"

    # 终点 × 来源
    ep_rows = db.execute(
        """SELECT t.endpoint, s.source_name, COUNT(*) n
           FROM dim_compound_tox t JOIN dim_study s ON t.study_id=s.study_id
           GROUP BY t.endpoint, s.source_name ORDER BY t.endpoint""").fetchall()
    endpoint_matrix = "<table><thead><tr><th>毒性终点</th><th>来源</th><th>行数</th></tr></thead><tbody>"
    endpoint_matrix += "".join(
        f"<tr><td>{html.escape(r['endpoint'])}</td><td>{html.escape(r['source_name'])}</td><td>{r['n']}</td></tr>"
        for r in ep_rows)
    endpoint_matrix += "</tbody></table>"

    issues_rows = db.execute(
        """SELECT issue_class, severity, source_name, entity_ref, detail,
                  verbatim, suggestion, detector
           FROM fact_issue WHERE run_id=? ORDER BY issue_class, severity DESC""",
        (run_id,)).fetchall()
    issues_json = json.dumps([dict(r) for r in issues_rows], ensure_ascii=False)

    from .issues import CLASS_DOC
    class_doc_json = json.dumps(CLASS_DOC, ensure_ascii=False)

    # 生成裁决草案 YAML（drop_ambiguous 是 DILI 训练前最常见的处置）
    pending = db.execute(
        "SELECT COUNT(*) c FROM dim_compound_tox WHERE standard_value='ambiguous_dili_concern' AND qc_status='pending'"
    ).fetchone()["c"]
    conflicts = db.execute(
        "SELECT COUNT(*) c FROM fact_arbitration WHERE status='pending'").fetchone()["c"]
    draft_lines = [
        "# arbitrations.yaml 草案 —— 由 POC0 看板自动生成，请按需取舍后提交",
        f"# 本次运行：{run_id}",
        "decisions:",
        "  - scope: {endpoint: dilirank_concern}",
        "    action: drop_ambiguous",
        f"    reason: 'DILIrank Ambiguous（因果不确定）默认不入训练；影响 {pending} 条'",
    ]
    if conflicts:
        draft_lines += [
            "  # Class C 冲突裁决示例（conflict_key 见看板 C 类问题行）：",
            "  - scope: {endpoint: dili_xu}",
            "    action: keep",
            "    reason: 'TDC-DILI 临床标注优先于 DILIrank 分级；逐条裁决后可放开'",
        ]
    yaml_draft = html.escape("\n".join(draft_lines))

    content = TEMPLATE.format(
        run_id=html.escape(run_id),
        generated=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        kpi_cards=kpi_cards,
        dataset_table=dataset_table,
        endpoint_matrix=endpoint_matrix,
        issues_json=issues_json,
        class_doc_json=class_doc_json,
        yaml_draft=yaml_draft,
        run_summary=html.escape(str(metrics.get('total_label_rows', ''))),
    ).replace("__SCRIPT_BODY__", SCRIPT_BODY)\
        .replace("__ISSUES_JSON__", issues_json)\
        .replace("__CLASS_DOC_JSON__", class_doc_json)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(content, encoding="utf-8")
    return str(out)
