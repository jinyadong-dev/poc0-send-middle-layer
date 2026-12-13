# SQLite → ClickHouse 迁移指南

POC 阶段用 SQLite（零依赖、可交付单文件）。生产环境（方案文档第四章）建议 ClickHouse，迁移要点：

1. **类型映射**：`TEXT→String`、`INTEGER→UInt32/Int64`、`REAL→Nullable(Float64)`、
   `datetime('now')→now()`；主键改为 `ORDER BY`+`PRIMARY KEY`（引擎 MergeTree）。
2. **审计表只增**：`fact_audit` 使用 `ReplacingMergeTree` 语义上应为 `MergeTree`（只 INSERT，
   代码层已保证不 UPDATE，配 `ON CLUSTER` 时加副本键）。
3. **长表查询模式**：`fact_observation`/`dim_compound_tox` 按查询路径建二级索引
   （`article_id`、`endpoint`、`run_id`），对应 schema.sql 中 SQLite 索引。
4. **物化视图**：任务层宽表投影（POC1 训练集导出）可用
   `MATERIALIZED VIEW ... GROUP BY base_smiles, endpoint` 实现，替代导出 CSV 的 Python 逻辑。
5. **连接串**：中间层访问层仍走 `poc0.db.connect()` 接口，后续可替换为
   `clickhouse-driver`/`clickhouse-connect`，SQL 方言差异集中在 loaders.py 的 INSERT 段。

迁移不改语义：`verbatim`（原文）与 `standard_value`（受控术语）双保留、
`fact_audit`/`fact_arbitration` 只增不改、ALCOA 溯源字段全部保留。
