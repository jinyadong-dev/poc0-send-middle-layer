"""载入器：把各数据源标准化为 POC1 需要的 (X=结构, Y=毒性标签) 行，写中间层。

设计（方案文档 4.2 与附录 C）：
- 每个"数据集"注册为一个伪研究 dim_study（source_name + version）；
- 化合物进 dim_test_article（含 standardize 后的 base_smiles / inchikey）；
- 标签进 dim_compound_tox（verbatim ↔ standard 双保留，qc_status 初始 pending）；
- 每行带 label_source 溯源（sheet/row），原始与标准并存（SEND --ORRES/--STRESC 同款思想）。
"""
from __future__ import annotations
from typing import Optional
import sqlite3
import pandas as pd
from . import audit, issues
from .chem import standardize
from .fetchers import FetchResult

# 受控术语表：verbatim → standard_code（B 类问题的词典自动映射）
DILI_TERM_MAP = {
    "vmost-dili-concern": "vmost_dili_concern",
    "vless-dili-concern": "vless_dili_concern",
    "vno-dili-concern": "vno_dili_concern",
    "ambiguous-dili-concern": "ambiguous_dili_concern",
    # DILIrank 历史上出现过的大小写/写法变体（B 类）
    "vmost-dili-concern ": "vmost_dili_concern",
    "most-dili-concern": "vmost_dili_concern",
    "less-dili-concern": "vless_dili_concern",
    "no-dili-concern": "vno_dili_concern",
    "vmost-dili-concern": "vmost_dili_concern",
    "ambiguous-dili-Concern": "ambiguous_dili_concern",
}

ONLINE_STRUCTURE_ENRICH = True

ENDPOINTS = {
    "dilirank": {"endpoint": "dilirank_concern", "desc": "DILIrank 2.0 肝损伤关注分级（4 级）"},
    "ames": {"endpoint": "ames_mutagenicity", "desc": "Ames 致突变（0/1）"},
    "herg": {"endpoint": "herg_inhibition", "desc": "hERG 通道抑制（0/1）"},
    "ld50_zhu": {"endpoint": "ld50_zhu", "desc": "急性毒性 LD50（-log10 mol/kg，回归）"},
    "dili": {"endpoint": "dili_xu", "desc": "DILI（Xu，0/1）"},
    "tox21": {"endpoint": "tox21_panel", "desc": "Tox21 多标签面板（12 靶点）"},
    "toxric": {"endpoint": "toxric", "desc": "TOXRIC 毒性端点（多终点，按投递文件解析）"},
}


def ensure_study(conn, run_id: str, source_name: str, version: str, note: str = "") -> str:
    study_id = f"STUDY_{source_name.upper()}"
    conn.execute(
        """INSERT OR IGNORE INTO dim_study(study_id, study_title, source_name, source_version, data_kind)
           VALUES (?,?,?,?,?)""",
        (study_id, note or f"public dataset {source_name}", source_name, version, "public"),
    )
    conn.commit()
    audit.log(conn, run_id, "parse", "register_study", "study", study_id,
              detail={"source": source_name, "version": version})
    return study_id


def upsert_article(conn, run_id, source_name, article_ref, name, smiles,
                    rec_dict: Optional[dict] = None) -> str:
    """化合物入库；返回 article_id。结构解析失败 → D 类问题 + qc 标记。"""
    article_id = f"{source_name}:{article_ref}"
    info = standardize(smiles) if smiles else None
    if info is None or not info.ok:
        issues.save(conn, issues.Issue(
            run_id=run_id, issue_class="D", severity="error",
            source_name=source_name, entity_type="article", entity_ref=article_ref,
            detail=f"SMILES 无法解析或缺失：{name!r}",
            verbatim=str(smiles), suggestion="核对原始记录结构；qc=review",
            detector="structure_parse"))
        conn.execute(
            """INSERT OR IGNORE INTO dim_test_article(article_id, source_name, source_article_ref,
                   article_name, smiles, base_smiles, inchikey, salt_form, is_salt, structure_invalid)
               VALUES (?,?,?,?,?,?,?,?,?,1)""",
            (article_id, source_name, str(article_ref), name, str(smiles or ""),
             None, None, None, 0))
        conn.commit()
        return article_id
    conn.execute(
        """INSERT OR IGNORE INTO dim_test_article(article_id, source_name, source_article_ref,
               article_name, smiles, canonical_smiles, base_smiles, inchikey, mol_weight,
               salt_form, is_salt)
           VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (article_id, source_name, str(article_ref), name, str(smiles), info.canonical_smiles,
         info.base_smiles, info.inchikey, info.mol_weight, info.salt_form, int(info.is_salt)))
    if info.is_salt:
        issues.save(conn, issues.Issue(
            run_id=run_id, issue_class="D", severity="info",
            source_name=source_name, entity_type="article", entity_ref=article_ref,
            detail=f"化合物含多片段（盐/混合物），建模 X 使用母核：{info.base_smiles}",
            verbatim=str(smiles), suggestion="保留盐型字段；建模用 base_smiles",
            detector="salt_split"))
    conn.commit()
    return article_id


def insert_label(conn, run_id, study_id, article_id, article_ref, endpoint,
                 verbatim_value, standard_value, numeric=None, unit=None,
                 label_source="", source_ref="", version="", desc="") -> None:
    conn.execute(
        """INSERT INTO dim_compound_tox(study_id, article_id, article_ref, endpoint,
               endpoint_desc, verbatim_value, standard_value, value_numeric, value_unit,
               label_source, source_ref, data_version)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (study_id, article_id, article_ref, endpoint, desc,
         str(verbatim_value), str(standard_value), numeric, unit,
         label_source, source_ref, version))
    conn.commit()


def load_dilirank(conn, run_id, fr: FetchResult, source_ref: str) -> dict:
    from .fetchers import parse_dilirank
    df = parse_dilirank(fr.data)
    study = ensure_study(conn, run_id, "dilirank", "2.0",
                          "FDA DILIrank 2.0 drug list")
    # 术语字典入库（dim_term）
    for verbatim, code in DILI_TERM_MAP.items():
        conn.execute(
            """INSERT OR IGNORE INTO dim_term(domain, verbatim, standard_code, standard_label, term_class)
               VALUES (?,?,?,?,?)""",
            ("dilirank_concern", verbatim, code,
             {"vmost_dili_concern": "vMost-DILI-concern",
              "vless_dili_concern": "vLess-DILI-concern",
              "vno_dili_concern": "vNo-DILI-concern",
              "ambiguous_dili_concern": "Ambiguous-DILI-concern"}.get(code, ""),
             "normalization" if verbatim != verbatim.lower().strip() else "exact"))
    conn.commit()
    stats = {"rows": 0, "labels": 0, "term_variants": 0}
    for i, row in df.iterrows():
        ltkb = str(row.get("LTKBID", "")).strip()
        if not ltkb:
            continue
        name = str(row.get("CompoundName", "")).strip()
        raw_label = str(row.get("vDILI-Concern", "")).strip()
        rowref = f"{fr.source_name}/sheet=version 2/row={i+3}"  # Excel 实际行号（表头2行）
        # 药名 → 结构（POC1 的 X）：词典优先，PubChem 在线补齐
        from .name_struct import lookup, lookup_online
        smi, method = lookup(name)
        if not smi and ONLINE_STRUCTURE_ENRICH:
            smi, method = lookup_online(name)
        if smi:
            smi_method = method
        else:
            smi_method = "none"
        article_id = upsert_article(conn, run_id, "dilirank", ltkb, name, smi)
        if not smi:
            issues.save(conn, issues.Issue(
                run_id=run_id, issue_class="D", severity="warning",
                source_name="dilirank", entity_type="article", entity_ref=f"{ltkb}({name})",
                detail="药名未解析到结构（词典+PubChem 均未命中）",
                suggestion="人工补录 SMILES；该行标签保留但 X 缺失不进训练",
                detector="name_to_structure"))
        stats["rows"] += 1
        norm = raw_label.lower().replace(" ", "")
        # 记录大小写异常（B 类）——例如 DILIrank 中同时存在 vMost- 与 vMOST- 两种写法
        if raw_label not in ("vMost-DILI-concern", "vLess-DILI-concern",
                             "vNo-DILI-concern", "Ambiguous-DILI-concern"):
            issues.save(conn, issues.Issue(
                run_id=run_id, issue_class="B", severity="warning",
                source_name="dilirank", entity_type="label", entity_ref=f"{ltkb}({name})",
                detail=f"肝毒分级术语写法异常：{raw_label!r}（官方数据存在大小写不一致）",
                verbatim=raw_label, suggestion=f"词典映射为 {norm}；人工确认",
                detector="term_consistency"))
            stats["term_variants"] += 1
        if norm not in DILI_TERM_MAP:
            # 未知分级（D 类）：不丢，标 pending 待仲裁
            issues.save(conn, issues.Issue(
                run_id=run_id, issue_class="D", severity="warning",
                source_name="dilirank", entity_type="label", entity_ref=f"{ltkb}({name})",
                detail=f"未知 DILI 分级值：{raw_label!r}",
                verbatim=raw_label, suggestion="qc=review；核对 FDA 原表",
                detector="unknown_value"))
            insert_label(conn, run_id, study, article_id, ltkb, "dilirank_concern",
                         raw_label, "unknown", label_source=rowref, source_ref=source_ref,
                         version="2.0", desc=ENDPOINTS["dilirank"]["desc"])
            stats["labels"] += 1
            continue
        code = DILI_TERM_MAP[norm]
        insert_label(conn, run_id, study, article_id, ltkb, "dilirank_concern",
                     raw_label, code, label_source=rowref, source_ref=source_ref,
                     version="2.0", desc=ENDPOINTS["dilirank"]["desc"])
        stats["labels"] += 1
    audit.log(conn, run_id, "parse", "load_dilirank", "study", study,
              detail=stats, digest=fr.sha256)
    return stats


def _load_binary_dataset(conn, run_id, fr: FetchResult, source_name: str,
                         endpoint: str, desc: str, value_col: str = "Y",
                         id_col: str = "Drug_ID", smiles_col: str = "Drug") -> dict:
    from .fetchers import parse_tdc_tsv
    df = parse_tdc_tsv(fr.data)
    study = ensure_study(conn, run_id, source_name, "tdc-1.x",
                          f"TDC dataset {source_name}")
    stats = {"rows": 0, "labels": 0, "struct_invalid": 0}
    for i, row in df.iterrows():
        sid = str(row.get(id_col, "")).strip() or f"row_{i}"
        smi = str(row.get(smiles_col, "")).strip()
        val = row.get(value_col, "")
        rowref = f"{source_name}/row={i}"
        try:
            val_f = float(val)
        except (TypeError, ValueError):
            val_f = None
        if val_f is None:
            issues.save(conn, issues.Issue(
                run_id=run_id, issue_class="D", severity="warning",
                source_name=source_name, entity_type="label", entity_ref=sid,
                detail=f"标签值无法解析为数值：{val!r}",
                verbatim=str(val), suggestion="qc=review", detector="value_parse"))
            continue
        article_id = upsert_article(conn, run_id, source_name, sid, sid, smi)
        insert_label(conn, run_id, study, article_id, sid, endpoint,
                     val_f, ("1.0" if val_f >= 0.5 else "0.0") if endpoint in ("ames_mutagenicity","dili_xu","herg_inhibition") else val_f,
                     numeric=val_f, label_source=rowref, source_ref="https://tdcommons.ai",
                     version="tdc", desc=desc)
        stats["rows"] += 1
        stats["labels"] += 1
    audit.log(conn, run_id, "parse", f"load_{source_name}", "study", study,
              detail=stats, digest=fr.sha256)
    return stats


def load_ames(conn, run_id, fr, source_ref):
    return _load_binary_dataset(conn, run_id, fr, "ames",
        "ames_mutagenicity", "Ames 致突变（0/1）")

def load_herg(conn, run_id, fr, source_ref):
    return _load_binary_dataset(conn, run_id, fr, "herg",
        "herg_inhibition", "hERG 通道抑制（0/1）")

def load_ld50(conn, run_id, fr, source_ref):
    from .fetchers import parse_tdc_tsv
    df = parse_tdc_tsv(fr.data)
    study = ensure_study(conn, run_id, "ld50_zhu", "tdc-1.x", "TDC LD50_Zhu")
    stats = {"rows": 0, "labels": 0}
    for i, row in df.iterrows():
        sid = str(row.get("ID", "")).strip() or f"row_{i}"
        smi = str(row.get("X", "")).strip()
        try:
            val = float(row.get("Y", ""))
        except (TypeError, ValueError):
            issues.save(conn, issues.Issue(
                run_id=run_id, issue_class="D", severity="warning",
                source_name="ld50_zhu", entity_type="label", entity_ref=sid,
                detail="LD50 数值无法解析", verbatim=str(row.get("Y","")), 
                suggestion="qc=review", detector="value_parse"))
            continue
        article_id = upsert_article(conn, run_id, "ld50_zhu", sid, sid, smi)
        insert_label(conn, run_id, study, article_id, sid, "ld50_zhu",
                     val, val, numeric=val, unit="-log10(mol/kg)",
                     label_source=f"ld50_zhu/row={i}",
                     source_ref="https://tdcommons.ai", version="tdc",
                     desc="急性毒性 LD50（-log10 mol/kg，值越大越毒）")
        stats["rows"] += 1; stats["labels"] += 1
    audit.log(conn, run_id, "parse", "load_ld50_zhu", "study", study,
              detail=stats, digest=fr.sha256)
    return stats


def load_dili(conn, run_id, fr, source_ref):
    return _load_binary_dataset(conn, run_id, fr, "dili",
        "dili_xu", "DILI（Xu 等，0/1）")


def load_tox21(conn, run_id, fr, source_ref):
    from .fetchers import parse_tdc_tsv
    df = parse_tdc_tsv(fr.data)
    label_cols = [c for c in df.columns if c not in ("ID", "X")]
    study = ensure_study(conn, run_id, "tox21", "tdc-1.x", "TDC Tox21 multi-label panel")
    stats = {"rows": 0, "labels": 0, "missing_labels": 0}
    for i, row in df.iterrows():
        sid = str(row.get("ID", "")).strip() or f"row_{i}"
        smi = str(row.get("X", "")).strip()
        article_id = upsert_article(conn, run_id, "tox21", sid, sid, smi)
        for lc in label_cols:
            v = row.get(lc, "")
            if v == "" or v is None:
                stats["missing_labels"] += 1
                continue     # Tox21 空值=该靶点无实验数据（非缺失标签）
            try:
                fv = float(v)
            except (TypeError, ValueError):
                issues.save(conn, issues.Issue(
                    run_id=run_id, issue_class="E", severity="warning",
                    source_name="tox21", entity_type="label", entity_ref=f"{sid}:{lc}",
                    detail=f"Tox21 标签无法解析：{v!r}", verbatim=str(v),
                    suggestion="人工复核", detector="value_parse"))
                continue
            insert_label(conn, run_id, study, article_id, sid, f"tox21_{lc.lower()}",
                         fv, fv, numeric=fv, label_source=f"tox21/row={i}/col={lc}",
                         source_ref="https://tdcommons.ai", version="tdc",
                         desc=f"Tox21 {lc} 靶点（0/1）")
        stats["rows"] += 1
        stats["labels"] += sum(1 for lc in label_cols
                               if row.get(lc, "") not in ("", None))
    audit.log(conn, run_id, "parse", "load_tox21", "study", study,
              detail=stats, digest=fr.sha256)
    return stats
