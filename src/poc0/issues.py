"""治理问题登记（A–E 争议分类）—— 方案文档 POC0 的“争议分类与处理”落地。

A 不同条件结论差异   → 条件化标签，正常入库不仲裁
B 术语/解析不一致   → 词典自动映射 + 人工确认
C 结论互斥(同对象同条件) → 仲裁表：两版保留 + 版本化 + 专家裁决，未决不进训练
D 数据缺陷/不可信   → qc=review → 补录或标无效
E 解析低置信        → 标记 low-confidence → 人工复核
"""
from __future__ import annotations
import sqlite3
from dataclasses import dataclass

CLASS_DOC = {
    "A": "不同条件结论差异（如不同剂量/种属/数据集口径），保留为条件化标签，正常入库",
    "B": "术语/写法不一致（大小写、别名、OCR 变体），词典自动映射 + 人工确认",
    "C": "同化合物同终点结论互斥，进仲裁表，未决（pending）不进训练集",
    "D": "数据缺陷/不可信（缺字段、SMILES 不可解析、越界），标 qc=review/invalid",
    "E": "解析低置信（来源行无法结构化、字段缺失严重），人工复核",
}


@dataclass
class Issue:
    run_id: str
    issue_class: str   # A|B|C|D|E
    severity: str      # info|warning|error
    source_name: str
    entity_type: str   # article|study|label
    entity_ref: str
    detail: str
    verbatim: str = ""
    suggestion: str = ""
    detector: str = ""


def save(conn: sqlite3.Connection, iss: Issue) -> int:
    cur = conn.execute(
        """INSERT INTO fact_issue(run_id, issue_class, severity, source_name,
                                  entity_type, entity_ref, detail, verbatim,
                                  suggestion, detector)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (iss.run_id, iss.issue_class, iss.severity, iss.source_name,
         iss.entity_type, iss.entity_ref, iss.detail, iss.verbatim,
         iss.suggestion, iss.detector or "unknown"),
    )
    conn.commit()
    return cur.lastrowid
