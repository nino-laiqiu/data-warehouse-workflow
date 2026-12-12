---
name: sk-sql-guard
version: 0.2.0
owner: 开发者1
status: implemented
stage: P2
---

# sk-sql-guard — B 线写 SQL 的红线审核（比 A 线多三条）

> 状态：**已实现**（validate.py + schema.json + 正反用例）。2026-12-12 落地。
> 实现：`validate.py --sql out.sql [--ddl target.ddl] [--json]`；用例 `.tmp/test_guard_dml.py`。

## 什么时候被调用

P2 产出后、G2 之前；P3 裁决后的 final 也要过

## 输入

一条 SQL + 目标表 DDL

## 输出

pass / violations[]

## 判据（怎么算过）

- A 线六条全部适用（A1 开头：查询 SELECT/WITH、写入出现 INSERT OVERWRITE 可带 WITH 前缀；A2 dt 过滤；A3 禁 SELECT *；A4 JOIN 查询 ≤3 / 写入 ≤8；A5 查询须 LIMIT；A6 禁危险关键字）
- 写入必须带分区且分区列在列定义之后（B1）
- 目标表列与 SELECT 列数、顺序一致（B2，有 --ddl 时校验）
- 禁用 SELECT * 写入（B3，列序漂移风险）

## 失败怎么处理

任一不过 → 打回同一轨重写，不许跨轨借代码

## 不做什么

不改写 SQL；不评价方案优劣
