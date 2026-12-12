---
name: sk-sql-dml
version: 0.2.0
owner: 开发者1/开发者2
status: implemented
stage: P2
---

# sk-sql-dml — 生成幂等的分区写入 SQL

> 状态：**已实现**（validate.py + schema.json + 正反用例）。2026-12-12 落地，判据全部可机检。
> 实现：`validate.py --sql out.sql [--ddl target.ddl] [--input contract.json] [--json]`；用例 `.tmp/test_guard_dml.py`。

## 什么时候被调用

B 线 P2；两轨各自产出 DML

## 输入

model_design + 目标表 DDL + 上游表

## 输出

一条 INSERT OVERWRITE ... PARTITION 语句 + 重跑说明

## 判据（怎么算过）

- INSERT OVERWRITE 指定分区，不许全表覆盖（允许 WITH 前缀；禁 INSERT INTO 追加）
- 重跑同参数结果一致（幂等）
- 字段数/类型与 DDL 一致（带 --ddl 时校验列数）
- 每条 SQL 带用途注释与口径引用（REQ-YYYYMMDD-NN 或本体指标 id）
- 禁 SELECT * 写入、括号配平、单语句

## 失败怎么处理

上游缺分区 → 返回依赖缺口，不写兜底假数据

## 不做什么

不建表、不改 DDL（那是 sk-sql-ddl）
