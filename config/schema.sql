-- ============================================================
-- POC0 · SEND 对齐中间层（SQLite 实现）
-- 依据《华为×谷硅 非临床高质量数据集建设》第四章 4.2 与附录 A/B 设计
-- POC 范围：POC1（结构→毒性预测）所需的化合物级标签层 + 治理支撑表
-- 生产环境迁移：同构 DDL 可平移到 ClickHouse（类型替换 + 引擎注释见 docs/clickhouse.md）
-- ============================================================

PRAGMA foreign_keys = ON;

-- ---------- 维度表 ----------
-- 试验维度（公开数据集按“伪研究”组织，dim_study 承载来源与版本）
CREATE TABLE IF NOT EXISTS dim_study (
    study_id      TEXT PRIMARY KEY,             -- STUDYID（SEND 一级主键）
    study_title   TEXT,                        -- 研究标题
    source_name   TEXT NOT NULL,               -- 来源系统/数据集名（如 dilirank、ames）
    source_version TEXT,                       -- 数据集版本（如 2.0）
    data_kind     TEXT NOT NULL DEFAULT 'public',   -- public | manual | private
    fetched_at    TEXT,                        -- 采集时间（ISO8601）
    created_at    TEXT DEFAULT (datetime('now'))
);

-- 受试物维度（SEND 无独立受试物域，自扩展；POC1 的 X 来自这里）
CREATE TABLE IF NOT EXISTS dim_test_article (
    article_id      TEXT PRIMARY KEY,          -- 内部主键：来源:外部ID
    source_name     TEXT NOT NULL,
    source_article_ref TEXT,                  -- 外部原始标识（LTKBID / Drug_ID 等）
    article_name    TEXT,                      -- 化合物/药物名
    smiles          TEXT,                     -- 标准结构（X 输入）
    canonical_smiles TEXT,                    -- RDKit canonical（去盐去电荷前的规范化）
    base_smiles     TEXT,                     -- 去盐/去电荷后的母核结构（建模 X）
    inchikey        TEXT,                      -- 结构指纹（跨源去重键）
    mol_weight      REAL,
    salt_form       TEXT,                     -- 盐型
    is_salt         INTEGER DEFAULT 0,         -- 是否含盐/混合物
    structure_invalid INTEGER DEFAULT 0,       -- SMILES 无法解析
    created_at      TEXT DEFAULT (datetime('now'))
);

-- 条件维度（POC1 公开集无动物实验条件，保留字段以承接结构化条件标签）
CREATE TABLE IF NOT EXISTS dim_condition (
    condition_id   TEXT PRIMARY KEY,           -- study:condition 序号
    study_id       TEXT NOT NULL REFERENCES dim_study(study_id),
    species        TEXT,                       -- SPECIES（公开集多为 NULL/体外）
    strain         TEXT,
    route          TEXT,                       -- 给药途径 EX
    dose           REAL,
    dose_unit      TEXT,
    duration       TEXT,                       -- 周期/时点
    created_at     TEXT DEFAULT (datetime('now'))
);

-- 术语字典（SEND --ORRES → --STRESC 的 verbatim→standard 映射）
CREATE TABLE IF NOT EXISTS dim_term (
    term_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    domain         TEXT NOT NULL,              -- 所属域（如 DILI 肝毒分级）
    verbatim       TEXT NOT NULL,              -- 原始表述（含大小写/别名变体）
    standard_code  TEXT NOT NULL,              -- 受控术语码（统一小写规范）
    standard_label TEXT,
    term_class     TEXT DEFAULT 'exact',       -- exact | normalization
    UNIQUE(domain, verbatim)
);

-- ---------- 事实表 ----------
-- 化合物→毒性标签表（SEND 无对应域，自扩展；POC1 的 (X,Y) 直接数据源）
CREATE TABLE IF NOT EXISTS dim_compound_tox (
    tox_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    study_id       TEXT NOT NULL REFERENCES dim_study(study_id),
    article_id     TEXT REFERENCES dim_test_article(article_id),
    article_ref    TEXT,                      -- 冗余外部标识，便于问题定位
    endpoint       TEXT NOT NULL,             -- 毒性终点（受控小写：dilirank_vmost 等）
    endpoint_desc  TEXT,
    verbatim_value TEXT,                      -- --ORRES 原始结果
    standard_value TEXT,                      -- --STRESC 标准结果
    value_numeric  REAL,                     -- 数值型结果（LD50 等）
    value_unit     TEXT,
    label_source   TEXT,                      -- 标签来源行定位（sheet+row 等）
    source_ref     TEXT,                      -- 溯源 URL/文件
    data_version   TEXT,
    qc_status      TEXT NOT NULL DEFAULT 'pending',   -- ok | pending | excluded | invalid
    arbitrate_status TEXT DEFAULT 'none',     -- none | pending | resolved
    created_at     TEXT DEFAULT (datetime('now'))
);

-- 观察事实长表（一行=一次观察；POC0 公开集不写入此表，预留给 POC1 客户数据）
CREATE TABLE IF NOT EXISTS fact_observation (
    obs_id         INTEGER PRIMARY KEY AUTOINCREMENT,  -- --SEQ
    study_id       TEXT NOT NULL REFERENCES dim_study(study_id),
    subject_id     TEXT,                      -- USUBJID
    condition_id   TEXT REFERENCES dim_condition(condition_id),
    article_id     TEXT REFERENCES dim_test_article(article_id),
    domain         TEXT NOT NULL,             -- DOMAIN（MI/LB/BW…）
    observation_type TEXT NOT NULL,           -- Findings/Interventions/Events
    test_code      TEXT,                      -- --TESTCD
    test_name      TEXT,                      -- --TEST
    verbatim       TEXT,                      -- --ORRES
    standard_code  TEXT,                      -- --STRESC
    result_numeric REAL,
    result_unit    TEXT,
    severity       TEXT,                      -- --SEV
    chronicity     TEXT,                      -- --CHRON
    distribution   TEXT,                      -- --DIST
    wsi_path       TEXT,                      -- 自扩展：WSI 路径
    organ          TEXT,
    spontaneous_flag INTEGER,
    noael_reported REAL,
    source_ref     TEXT,
    data_version   TEXT,
    qc_status      TEXT DEFAULT 'pending',
    arbitrate_status TEXT DEFAULT 'none',
    created_at     TEXT DEFAULT (datetime('now'))
);

-- 补充表（SEND SUPPx 模式：新增属性不改主表）
CREATE TABLE IF NOT EXISTS supp_observation (
    supp_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    obs_id         INTEGER NOT NULL REFERENCES fact_observation(obs_id),
    qnam           TEXT NOT NULL,             -- 补充属性名
    qval           TEXT,                      -- 补充属性值
    qlabel         TEXT,                      -- 说明
    source_original INTEGER DEFAULT 1
);

-- 仲裁表（结论互斥/多版本：存疑值→裁决值+依据+裁决人）
CREATE TABLE IF NOT EXISTS fact_arbitration (
    arbitration_id INTEGER PRIMARY KEY AUTOINCREMENT,
    tox_id         INTEGER,                   -- 指向 dim_compound_tox（POC0 范围）
    obs_id         INTEGER,                   -- 或指向 fact_observation（预留）
    conflict_key   TEXT NOT NULL,             -- 同一对象+终点冲突组键
    stored_value   TEXT,                      -- 存疑原值
    verdict_value  TEXT,                      -- 裁决值
    verdict_reason TEXT,                      -- 依据
    arbiter        TEXT,                      -- 裁决人
    status         TEXT NOT NULL DEFAULT 'pending',  -- pending | resolved | dismissed
    decided_at      TEXT,
    created_at     TEXT DEFAULT (datetime('now'))
);

-- 治理问题登记表（A–E 争议分类落库，驱动 HTML 看板）
CREATE TABLE IF NOT EXISTS fact_issue (
    issue_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id         TEXT NOT NULL,
    issue_class    TEXT NOT NULL,             -- A|B|C|D|E（争议五分类）
    severity       TEXT NOT NULL DEFAULT 'info',  -- info | warning | error
    source_name    TEXT NOT NULL,             -- 数据集
    entity_type    TEXT NOT NULL,             -- article | study | label
    entity_ref     TEXT NOT NULL,             -- 定位（LTKBID / Drug_ID / 行号）
    detail         TEXT,                      -- 人话描述
    verbatim       TEXT,                      -- 原始值
    suggestion     TEXT,                      -- 建议动作
    detector       TEXT NOT NULL,             -- 检测器名
    detected_at     TEXT DEFAULT (datetime('now'))
);

-- 审计表（ALCOA：只增不改）
CREATE TABLE IF NOT EXISTS fact_audit (
    audit_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id         TEXT NOT NULL,
    stage          TEXT NOT NULL,             -- fetch|parse|normalize|qc|arbitrate|export
    action         TEXT NOT NULL,
    object_type    TEXT,
    object_ref     TEXT,
    detail         TEXT,                      -- JSON 快照/说明
    digest         TEXT,                      -- detail 内容 SHA-256
    prev_digest    TEXT NOT NULL DEFAULT 'GENESIS',  -- 前一行 row_digest（哈希链）
    row_digest     TEXT NOT NULL,             -- 本行完整性 SHA-256（含 prev）
    actor          TEXT DEFAULT 'poc0-pipeline',
    created_at     TEXT NOT NULL              -- ISO8601（含微秒，用于链排序）
);

-- ========== 篡改防护：物理禁止对审计表做任何 UPDATE/DELETE ==========
-- 唯一写入路径是 INSERT（audit.py），任何 UPDATE/DELETE 一律 ABORT。
-- 注：TRIGGER 是应用层之上的第二道防线；真正的"检测"依赖哈希链 + 外部锚点。
CREATE TRIGGER IF NOT EXISTS trg_audit_block_update
BEFORE UPDATE ON fact_audit
BEGIN
    SELECT RAISE(ABORT, 'fact_audit is append-only: UPDATE forbidden (ALCOA)');
END;

CREATE TRIGGER IF NOT EXISTS trg_audit_block_delete
BEFORE DELETE ON fact_audit
BEGIN
    SELECT RAISE(ABORT, 'fact_audit is append-only: DELETE forbidden (ALCOA)');
END;

DROP TRIGGER IF EXISTS _trg_audit_block_update_dummy;
DROP TRIGGER IF EXISTS _trg_audit_block_delete_dummy;

-- ---------- 索引 ----------
CREATE INDEX IF NOT EXISTS idx_tox_article ON dim_compound_tox(article_id);
CREATE INDEX IF NOT EXISTS idx_tox_endpoint ON dim_compound_tox(endpoint);
CREATE INDEX IF NOT EXISTS idx_issue_class ON fact_issue(run_id, issue_class);
CREATE INDEX IF NOT EXISTS idx_article_inchikey ON dim_test_article(inchikey);
CREATE INDEX IF NOT EXISTS idx_obs_domain ON fact_observation(domain);
