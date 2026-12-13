# POC0 · SEND 中间层数据治理流水线

> 华为 × 谷硅《非临床高质量数据集建设》POC0 落地：把 POC1（结构→毒性预测）所需的公开数据集
> **采集 → 解析 → 清洗 → 入 SEND 对齐中间层 → 质检出问题 → HTML 看板展示 → 人工裁决回流**，
> 在 GitHub Actions（`self-hosted: sgdev` 沙箱）上全自动运行。

## 它做什么

```
官方公开数据源                SEND 对齐中间层（SQLite）              交付物
──────────────              ────────────────────────              ──────
DILIrank 2.0 (FDA)    ──┐    dim_study / dim_test_article /      ┌─ qc_dashboard.html（质检看板）
TDC: AMES              │    dim_term / dim_condition /          ├─ send_middle_layer.db
TDC: hERG              ├──► dim_compound_tox / fact_observation ►├─ exports/poc1_training_data.csv
TDC: LD50_Zhu          │    fact_arbitration / fact_issue /     ├─ exports/poc1_pending_review.csv
TDC: DILI (Xu)         │    fact_audit（ALCOA 只增不改）         └─ run_manifest.json
TDC: Tox21             │
TOXRIC（手工投递位）    ─┘   质检检测器 A–E（争议五分类）
```

- **采集**：官方渠道直连（FDA media / Harvard Dataverse API），失败自动回退仓库内 fixtures；
- **标准化**：药名→SMILES（内置词典 + PubChem 资产）、SMILES canonical/去盐/InChIKey；
- **质检**：对齐方案文档的争议五分类——
  - **A** 同结构多来源标签（条件化保留，不仲裁）
  - **B** 术语写法不一致（词典自动映射，如 DILIrank 里真实存在的 `vMOST-DILI-concern` 大小写异常）
  - **C** 同物同终点结论互斥（进仲裁表，未决不进训练）
  - **D** 数据缺陷（SMILES 无法解析 / 生物药无结构 / 数值越界）
  - **E** 低置信（Ambiguous 分级、上游下载失败回退等）
- **门禁**：关键字段完整率 ≥ 90%（对齐方案文档 POC0 成功标准），不过则 CI 失败；
- **展示**：自包含中文 HTML 看板（KPI 卡、A–E 分类筛选、关键字检索、裁决草案生成）；
- **接入**：用户在 `arbitrations.yaml` 写裁决 → 提交 → Actions 重跑 → 裁决生效（`drop_ambiguous` / `drop_endpoint` / `keep`）。

## 在线查看结果（无需本地环境）

仓库为公开仓库，每次流水线更新后，**看板固定地址**自动反映最新结果：

```
https://raw.githubusercontent.com/jinyadong-dev/poc0-send-middle-layer/main/reports/qc_dashboard.html   （质检看板：问题总览 + 裁决）
https://raw.githubusercontent.com/jinyadong-dev/poc0-send-middle-layer/main/reports/data_browser.html （数据浏览：逐条明细 + 转换链路）
```

- 打开即是最新一次流水线生成的页面：`qc_dashboard.html` 为 A–E 问题总览与裁决入口；
  `data_browser.html` 可逐数据集查看转换链路（采集→解析→标准化→入库→质检→导出）各环节
  成功/失败数，以及每一条记录的原始标签→标准标签→结构→状态→溯源字段（成功/失败分开展开）。
- 浏览器若直接展示 raw 纯文本，加前缀渲染：`https://htmlpreview.github.io/?<上面地址>`
- 更新方式：每次 CI 在 sgdev runner 跑完后，将 `reports/*.html` 提交到 main 即可；
- 无需 GitHub Pages（Free 计划 + 私有仓库不支持），raw 链接公开可访问。

## 快速开始

```bash
# 本地运行（在线，约 4 分钟全量）
pip install -r requirements.txt
PYTHONPATH=src python3 -m poc0.run

# 离线模式（fixtures，秒级，适合无网环境/单元测试）
PYTHONPATH=src python3 -m poc0.run --offline

# 产物
#   reports/qc_dashboard.html      ← 浏览器打开看数据质量与问题清单
#   reports/exports/*.csv          ← POC1 可直接训练的 (X=SMILES, Y=标签) 数据
#   output/send_middle_layer.db    ← SQLite 中间层（可平移 ClickHouse，见 docs/）
```

## 用户接入闭环（三步）

1. **看**：下载 Actions artifact，打开 `reports/qc_dashboard.html`，按 A–E 或关键字筛选问题；
2. **裁决**：把看板里生成的 `arbitrations.yaml` 草案复制进仓库根目录的 `arbitrations.yaml`，按需修改；
3. **提交**：push 后 Actions 自动重跑，裁决落库（`fact_arbitration` 只增不改），训练集导出更新。

## GitHub Actions

工作流 `.github/workflows/poc0.yml`：

- 运行于 `runs-on: [self-hosted, sgdev]`；
- 触发：push / PR / 手动（可勾选离线模式）/ 每周一 18:00 UTC 定时重跑（监测上游数据漂移）；
- 步骤：装依赖 → 单元测试 → 流水线 → 质量门禁断言 → 上传 artifact（DB + 看板 + 导出 CSV，保留 30 天）。

## 目录结构

```
├── config/
│   ├── datasets.yaml          # 数据源注册表（URL / fixture / 版本）
│   └── schema.sql             # SEND 对齐中间层 DDL（SQLite）
├── src/poc0/
│   ├── run.py                 # 流水线编排入口
│   ├── db.py / audit.py       # 建库 / ALCOA 审计链
│   ├── fetchers.py            # 下载 + 降级 + 解析
│   ├── loaders.py             # 各数据集 → 中间层（标签+结构标准化）
│   ├── chem.py                # RDKit：canonical / 去盐 / InChIKey
│   ├── name_struct.py         # 药名→SMILES（词典+资产+在线兜底）
│   ├── qc.py                  # A–E 检测器 / 仲裁应用 / 导出 / 门禁度量
│   ├── issues.py              # 问题登记（驱动看板）
│   └── report.py              # 自包含 HTML 看板生成
├── tests/                     # 9 项单元 + 端到端测试
├── data/fixtures/            # 离线兜底数据（真实上游切片）
└── arbitrations.yaml          # 用户裁决入口（drop_ambiguous 等）
```

## 已验证的真实脏数据（看板可见）

| 类 | 发现 | 示例 |
|---|---|---|
| B | DILIrank 官方表存在 3 条大小写异常 | `vMOST-DILI-concern`（Abacavir sulfate 等） |
| D | 116 个生物药/多肽无小分子结构 | Abatacept、Adalimumab 等单抗 |
| E | Ambiguous 分级 354 条（因果不确定） | 默认不进训练，`drop_ambiguous` 一键处置 |

## 质量数据（2026-12 全量运行）

- 标签总行数 **95,075**；关键字段完整率 **99.88%**（门禁 ≥ 90% ✅）
- 覆盖毒性终点：DILIrank 分级、AMES、hERG、LD50、DILI(Xu)、Tox21×12 靶点
- 跨源结构重叠已检出（如 tox21 ∩ ames = 1,840 个共同结构 → A 类条件化标签的基础）

## 许可与引用

- DILIrank 2.0：FDA LTKB（引用 Chen M. et al., Drug Discov Today 2016 / 2025）
- TDC 数据集：Therapeutics Data Commons（Harvard Dataverse）
- 结构标准化：RDKit；本仓库代码 MIT
