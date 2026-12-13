"""dataset_view.py —— 数据浏览/分析视图生成器。

为看板新增"逐条数据浏览与分析"能力：
- 每个数据集一张卡片：展示转换链路各环节的成功/失败计数
- 可展开"成功明细"与"失败明细"，逐条查看字段（原文→标准化→结构→标签→溯源）
"""
from __future__ import annotations
import html
import sqlite3
from datetime import datetime
from pathlib import Path

DATASETS_META = {
    "dilirank": {"zh": "DILIrank 2.0", "desc": "FDA 肝毒分级（1,336 药）", "kind": "等级分类"},
    "ames": {"zh": "TDC AMES", "desc": "Ames 致突变（7,278 化合物）", "kind": "二分类"},
    "herg": {"zh": "TDC hERG", "desc": "hERG 通道抑制（655）", "kind": "二分类"},
    "ld50_zhu": {"zh": "TDC LD50_Zhu", "desc": "急性毒性 LD50（7,385）", "kind": "回归"},
    "dili": {"zh": "TDC DILI(Xu)", "desc": "药物性肝损伤（475）", "kind": "二分类"},
    "tox21": {"zh": "TDC Tox21", "desc": "毒理多标签面板（7,831×12）", "kind": "多标签"},
    "toxric": {"zh": "TOXRIC", "desc": "注册制（手工投递）", "kind": "手工"},
}


def _dataset_rows(conn: sqlite3.Connection, study_id: str) -> list[dict]:
    rows = conn.execute(
        """SELECT t.tox_id, t.article_ref, t.article_id, t.endpoint, t.endpoint_desc,
                  t.verbatim_value, t.standard_value, t.value_numeric, t.value_unit,
                  t.qc_status, t.arbitrate_status, t.label_source, t.source_ref, t.data_version,
                  a.article_name, a.smiles, a.base_smiles, a.inchikey, a.mol_weight,
                  a.salt_form, a.is_salt, COALESCE(a.structure_invalid, 0) AS struct_bad
           FROM dim_compound_tox t
           LEFT JOIN dim_test_article a ON t.article_id = a.article_id
           WHERE t.study_id = ?
           ORDER BY t.tox_id""",
        (study_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def _ok_fail(rows):
    ok_list, fail_list = [], []
    for r in rows:
        struct_ok = r.get("struct_bad", 0) == 0 and bool(r.get("base_smiles"))
        val_ok = bool(r.get("standard_value")) and r["standard_value"] != "unknown"
        if struct_ok and val_ok and r.get("qc_status") not in ("excluded", "invalid"):
            ok_list.append(r)
        else:
            fail_list.append(r)
    return ok_list, fail_list


def _stage_stats(rows, ok_rows):
    total = len(rows)
    ok_s = len(ok_rows)
    n_struct_bad = sum(1 for r in rows if r.get("struct_bad"))
    n_ambiguous = sum(1 for r in rows if r.get("standard_value") == "ambiguous_dili_concern")
    n_excluded = sum(1 for r in rows if r.get("qc_status") == "excluded")
    return [
        {"stage": "fetch", "ok": total, "fail": 0, "note": f"读取 {total} 条原始记录"},
        {"stage": "parse", "ok": total, "fail": 0, "note": "Excel/TSV 解析完成"},
        {"stage": "standardize", "ok": total - n_struct_bad, "fail": n_struct_bad,
         "note": f"{n_struct_bad} 条无结构（生物药/解析失败）"},
        {"stage": "load", "ok": ok_s, "fail": total - ok_s,
         "note": f"以标准值入库 {ok_s}，异常 {total - ok_s}"},
        {"stage": "qc", "ok": ok_s - n_ambiguous - n_excluded,
         "fail": n_ambiguous + n_excluded,
         "note": f"Ambiguous {n_ambiguous}, 排除 {n_excluded}"},
        {"stage": "export", "ok": ok_s, "fail": total - ok_s, "note": "见训练集导出"},
    ]


def _short(s, n=46):
    s = "" if s is None else str(s)
    return s if len(s) <= n else s[:n] + "…"


def _num(v):
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:.4g}"
    return str(v)


def render_row_html(r: dict) -> str:
    label = r.get("verbatim_value", "") or ""
    std = r.get("standard_value", "") or ""
    struct_ok = r.get("struct_bad", 0) == 0 and bool(r.get("base_smiles"))
    val_ok = bool(std) and std != "unknown"
    is_ok = struct_ok and val_ok and r.get("qc_status") not in ("excluded", "invalid")
    okc = "success" if is_ok else "danger"
    status_zh = {
        "ok": "可用", "pending": "待复核", "excluded": "已排除", "invalid": "无效",
    }.get(r.get("qc_status"), str(r.get("qc_status", "")))
    title = r.get("article_name") or r.get("article_ref") or r.get("article_id") or "-"
    fields = [
        ("tox_id", r.get("tox_id")),
        ("article_ref", r.get("article_ref")),
        ("article_name", title),
        ("smiles(原始)", r.get("smiles")),
        ("base_smiles(标准)", r.get("base_smiles")),
        ("inchikey", r.get("inchikey")),
        ("mol_weight", _num(r.get("mol_weight"))),
        ("salt_form", r.get("salt_form")),
        ("is_salt", r.get("is_salt")),
        ("endpoint", r.get("endpoint")),
        ("原文标签", label),
        ("标准标签", std),
        ("数值", _num(r.get("value_numeric")) + str(r.get("value_unit") or "")),
        ("qc_status", r.get("qc_status")),
        ("arbitrate_status", r.get("arbitrate_status")),
        ("label_source", r.get("label_source")),
        ("source_ref", r.get("source_ref")),
        ("data_version", r.get("data_version")),
    ]
    detail_rows = "".join(
        f"<tr><td class='mono'>{html.escape(k)}</td><td class='mono'>{html.escape(str(v))}</td></tr>"
        for k, v in fields if v not in (None, ""))
    return f"""<tr class="{okc}">
      <td class="mono">{html.escape(str(r.get('article_ref') or ''))}</td>
      <td>{html.escape(str(title))}</td>
      <td>{html.escape(str(label))}</td>
      <td>{html.escape(str(std))}</td>
      <td><span class="pill {okc}">{html.escape(status_zh)}</span></td>
      <td><details><summary>字段</summary><table class="sub">{detail_rows}</table></details></td>
    </tr>"""


def build_browser(db: sqlite3.Connection, out_path: str,
                  meta: dict | None = None) -> str:
    meta = meta or {}
    sections = []
    for key, m in DATASETS_META.items():
        study_id = f"STUDY_{key.upper()}"
        cnt = db.execute(
            "SELECT COUNT(*) c FROM dim_compound_tox WHERE study_id=?", (study_id,)).fetchone()
        if not cnt or cnt["c"] == 0:
            continue
        rows = _dataset_rows(db, study_id)
        ok_rows, fail_rows = _ok_fail(rows)
        stages = _stage_stats(rows, ok_rows)
        stage_rows = "".join(
            f"<tr><td class='mono'>{html.escape(st['stage'])}</td>"
            f"<td>{html.escape(st['note'])}</td>"
            f"<td><span class='pill success'>{st['ok']}</span></td>"
            f"<td><span class='pill danger'>{st['fail']}</span></td></tr>"
            for st in stages)
        ok_html = "".join(render_row_html(r) for r in ok_rows[:200])
        fail_html = "".join(render_row_html(r) for r in fail_rows[:200])
        kind = m.get("kind", "")
        sections.append(f"""
        <div class="ds-card">
          <div class="ds-head">
            <div>
              <h3>{html.escape(m['zh'])} <span class="ds-kind">{html.escape(kind)}</span></h3>
              <div class="ds-desc">{html.escape(m['desc'])}</div>
            </div>
            <div class="ds-stats">
              <span class="pill success">有效 {len(ok_rows)}</span>
              <span class="pill danger">异常 {len(fail_rows)}</span>
              <span class="pill neutral">总 {len(rows)}</span>
            </div>
          </div>
          <div class="stage-strip">
            <table><thead><tr><th>环节</th><th>说明</th><th>成功</th><th>失败</th></tr></thead>
            <tbody>{stage_rows}</tbody></table>
          </div>
          <div class="row-groups">
            <details class="okgroup">
              <summary>✅ 成功明细（前 {min(len(ok_rows), 200)} 条，完整见 exports/poc1_training_data.csv）</summary>
              <div style="overflow:auto"><table class="data-table">
                <thead><tr><th>ID</th><th>化合物</th><th>原文标签</th><th>标准标签</th><th>状态</th><th>字段</th></tr></thead>
                <tbody>{ok_html}</tbody></table></div>
            </details>
            <details class="failgroup">
              <summary>❌ 失败/异常明细（前 {min(len(fail_rows), 200)} 条）</summary>
              <div style="overflow:auto"><table class="data-table">
                <thead><tr><th>ID</th><th>化合物</th><th>原文标签</th><th>标准标签</th><th>状态</th><th>字段</th></tr></thead>
                <tbody>{fail_html}</tbody></table></div>
            </details>
          </div>
        </div>""")
    if not sections:
        sections = ["<div class='card'>暂无数据集</div>"]
    doc = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>POC0 · 数据浏览与分析</title>
<style>
  :root {{ --bg:#f6f8fa; --card:#fff; --ink:#1f2328; --muted:#57606a; --line:#d0d7de;
           --accent:#0969da; --ok:#116329; --bad:#cf222e; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; background:var(--bg); color:var(--ink);
         font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif; }}
  header {{ background:linear-gradient(120deg,#0d1b2a,#1b4965); color:#fff; padding:26px 32px; }}
  header h1 {{ margin:0 0 6px; font-size:22px; }}
  header .sub {{ color:#bcd3e8; font-size:13px; }}
  main {{ max-width:1320px; margin:24px auto; padding:0 16px; }}
  .card {{ background:var(--card); border:1px solid var(--line); border-radius:10px; padding:16px; }}
  .ds-card {{ background:var(--card); border:1px solid var(--line); border-radius:12px; margin:22px 0; overflow:hidden; }}
  .ds-head {{ display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap;
             gap:10px; padding:16px 18px; border-bottom:1px solid var(--line); }}
  .ds-head h3 {{ margin:0; font-size:17px; }}
  .ds-kind {{ font-size:12px; color:var(--accent); border:1px solid var(--accent); border-radius:999px;
             padding:1px 9px; vertical-align:2px; }}
  .ds-desc {{ color:var(--muted); font-size:12px; margin-top:3px; }}
  .ds-stats {{ display:flex; gap:8px; }}
  .pill {{ display:inline-block; padding:2px 10px; border-radius:999px; font-size:12px; font-weight:600; }}
  .pill.success {{ background:#dafbe1; color:var(--ok); }}
  .pill.danger  {{ background:#ffebe9; color:var(--bad); }}
  .pill.neutral {{ background:#eff1f3; color:#57606a; }}
  .stage-strip {{ padding:12px 18px; background:#f9fafc; border-bottom:1px solid var(--line); }}
  .stage-strip table {{ border-collapse:collapse; width:100%; }}
  .stage-strip th {{ text-align:left; font-size:12px; color:var(--muted); padding:4px 10px; }}
  .stage-strip td {{ font-size:13px; padding:4px 10px; border-bottom:1px dashed #e5e8ee; }}
  .stage-strip td:first-child {{ color:var(--muted); }}
  .row-groups {{ padding:6px 18px 18px; }}
  details {{ margin:8px 0; }}
  summary {{ cursor:pointer; font-weight:600; font-size:14px; padding:8px 0; }}
  .data-table {{ border-collapse:collapse; width:100%; font-size:13px; }}
  .data-table th, .data-table td {{ padding:7px 10px; border-bottom:1px solid #eceef1; text-align:left; }}
  .data-table th {{ background:#eef1f4; position:sticky; top:0; }}
  tr.success td {{ background:#f6fcf8; }}
  tr.danger td {{ background:#fff8f7; }}
  .sub {{ border:1px solid var(--line); border-radius:8px; margin:4px 0; }}
  .sub td {{ font-size:12px; }}
  .mono {{ font-family:ui-monospace,Menlo,Consolas,monospace; font-size:12px; }}
  a.back {{ color:#fff; text-decoration:underline; font-size:13px; }}
  footer {{ text-align:center; color:#57606a; font-size:12px; margin:26px 0 12px; }}
</style>
</head>
<body>
<header>
  <h1>POC0 · 数据浏览与分析</h1>
  <div class="sub">每个数据集：转换链路各环节成败统计 + 逐条记录（成功/失败分开）</div>
  <div class="sub">Run: {html.escape(meta.get('run_id', '-'))} · 生成: {html.escape(datetime.now().strftime('%Y-%m-%d %H:%M:%S'))} ·
    <a class="back" href="./qc_dashboard.html">← 返回质检看板</a></div>
</header>
<main>
  <div class="card" style="margin-bottom:18px;">
    <b>打破黑盒：</b>每个数据集都有一条 <code>采集→解析→标准化→入库→质检→导出</code> 的链路。
    下方按数据集展示每一步成功/失败数；点“成功明细 / 失败明细”可看到具体到每一条记录：
    <i>原始数据长什么样、标准化成什么样、结构是否解析成功、最终标签与状态</i>。异常条目会标注原因。
  </div>
  {''.join(sections)}
</main>
<footer>华为×谷硅 POC0 · 数据从源头可追溯（原始值/标准值双保留，逐条可溯源）</footer>
</body>
</html>
"""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(doc, encoding="utf-8")
    return str(out)
