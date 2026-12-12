# SQL 开发经验 11 条

> 来源：用户 2026-12-12 整理。前 2 条与命名相关，已落到词根机制（`knowledge/词根缺失.md` + `knowledge/特殊词.md` + `tools/check_naming.py`）；
> 其余尽量做成机检（`tools/check_sql_rules.py`）或落文档。编号 R3–R11 与检查器输出一致。

## 命名（已落地词根机制）

### R1 字段命名统一走词根翻译平台（平台待定）

字段命名一律走词根；词根表里有 → 用；**没有 → 记录到 `knowledge/词根缺失.md`，由用户补全**，不许私自发明。

- 词根唯一权威：`knowledge/wiki/01-命名与词根.md`（过渡期；未来接入翻译平台后平台为准）。
- 机检：`python tools/check_naming.py --req <需求目录>`。
- 字段段拆法：`order_cnt_30d` → `order` + `cnt` + `30d`，只登记真正缺的段。

### R2 特殊规范翻译不走词根也支持

存在特殊规范翻译（厂商字段、外部系统约定等）不翻译成标准词根——**进白名单 `knowledge/特殊词.md`，用户手工维护**，机器/开发者不写入。

- 白名单是终审记录不是自留地：进表必须有批准人。
- 机检：`tools/check_naming.py` 命中白名单的段不再报缺失。

## DDL（R3–R5）

### R3 加列 DDL 单独存放，不许混入脚本

`ALTER TABLE ... ADD COLUMN` 必须单独一个文件放（如 `alter_xxx.sql`），不许和建表、写入语句混在同一个交付脚本里——混在一起时版本回滚会"连坐"。

- 机检：`tools/check_sql_rules.py` R3（文件同时含 ALTER ADD COLUMN 与建表/写入语句 → 报错）。

### R4 新增字段放最后（二级子分区任务除外）

改表加列时新字段追加到表末尾，不插在中间；除非该任务是给二级子分区建新分区列（那必须按分区列约定放）。

### R5 数值统一 DECIMAL，禁止 DOUBLE

数值字段一律 `DECIMAL(18,2)`（金额）或 `DECIMAL(18,x)`（按需精度），**全仓库禁止 `DOUBLE` / `FLOAT`**——浮点会出 `0.1+0.2≠0.3`，对账必炸。

- 机检：`tools/check_sql_rules.py` R5。

## DML（R6–R9）

### R6 分区过滤必须紧跟表，不允许 join 后

分区过滤（`where dt = ...`）必须紧跟被过滤的表出现，不许等 JOIN 完再过滤——先 JOIN 再过滤会让查询把不该读的分区也读进来（IO 与结果都错）。

- 这条需要看查询结构，机检做不准，评审时人工看；把 `dt` 条件写在 FROM/JOIN 之后最近的 WHERE。

### R7 表别名一律 t1 t2 t3...

所有表必须起别名，别名**一律 `t1`、`t2`、`t3`…**（按出现顺序），不许用 `p`、`c`、`o` 这类语义缩写——语义别名会随业务漂移，tN 是纯位置约定，谁看都一样。

- 机检：`tools/check_sql_rules.py` R7（FROM/JOIN 后缺别名或别名非 tN → 报错）。

### R8 去重禁止 DISTINCT（除非嵌套层数太多）

去重一律用 `ROW_NUMBER() ... rn=1` 或明细层做掉；禁止 `SELECT DISTINCT`——DISTINCT 掩盖重复来源，无法对账。唯一例外：嵌套层数太多、上钻聚合不得不直接去重时，加豁免注释 `-- allow-distinct`。

- 机检：`tools/check_sql_rules.py` R8（`SELECT DISTINCT` 无豁免注释 → 报错）。

### R9 非空判断一律 COALESCE，不用 `is not null and <> ''`

空值统一用 `COALESCE(x, '')` / `COALESCE(x, 0)` 归一，不要写 `x IS NOT NULL AND x <> ''`——两种空（NULL 与空串）分开判断会在跨引擎时漏行。

- 机检：`tools/check_sql_rules.py` R9。

## 需求与流程（R10–R11）

### R10 开发需求清单必须写清本次涉及修改的所有表清单

开发清单（需求文档）必列"本次涉及修改的所有表"：新增哪些表、改哪些表（加列/改口径）、只读哪些表。写不清就不知道影响面，也不知道该备份什么。

- 位置：数据口径报告加「涉及修改表清单」段（见 `requirements/templates/REQ-translation-template.md` §10）。

### R11 开发前从特定 git 目录获取最新脚本

动手前先拿到最新脚本（git 目录待定）：开发前**问用户最新脚本地址**，基于最新版开发，不许凭记忆里的旧脚本开工。拿到后记录来源（仓库/分支/commit）到问题清单或 journal。