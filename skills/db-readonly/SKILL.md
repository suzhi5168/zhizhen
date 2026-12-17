---
name: db-readonly
description: 智诊内置的 MySQL 生产只读数据库查询能力。支持连通性检测、库/表/结构查看、只读 SQL 取证、跨库自动寻表与对账规则执行，全程严格禁止写操作。
---

# db-readonly —— MySQL 生产只读查询能力

本能力是智诊项目内置的独立数据库取证技能与脚本。
使用 `PyMySQL` 直连 MySQL，不依赖外部 `robam/ops`。

## 配置来源

- 实例与安全参数：`config/datasources.yaml` 的 `database` 段（Host、Port、只读账号、默认库、自动寻库前缀、超时与条数上限）。
- 只读密码：`config/secrets.yaml` 的 `database.<env>.password`。
- 环境变量覆写：`ZHIZHEN_DB_PASSWORD`（或 `ZHIZHEN_DB_PASSWORD_<ENV_UPPER>`）、`ZHIZHEN_CONFIG_DIR`。

## 命令行用法

统一输出 JSON。

```bash
# 查看数据库脱敏配置与密码状态
./backend/.venv/bin/python skills/db-readonly/scripts/db_readonly.py info

# 测试只读库连通性与延迟
./backend/.venv/bin/python skills/db-readonly/scripts/db_readonly.py test

# 列出当前只读账号可见的业务库
./backend/.venv/bin/python skills/db-readonly/scripts/db_readonly.py databases

# 列出指定库或默认库表清单
./backend/.venv/bin/python skills/db-readonly/scripts/db_readonly.py tables --db roki_aio_user

# 查看表结构
./backend/.venv/bin/python skills/db-readonly/scripts/db_readonly.py desc app_user_check_in_record --db roki_aio_user

# 执行单条只读 SQL
./backend/.venv/bin/python skills/db-readonly/scripts/db_readonly.py query \
  "SELECT COUNT(*) AS cnt FROM app_user_check_in_record" --db roki_aio_user --limit 50
```

## 五重只读安全边界

1. 账号层：仅配置生产只读账号。
2. 会话层：建连即执行 `SET SESSION TRANSACTION READ ONLY`。
3. 语法层：剥离注释和字面量后，仅放行单条 `SELECT / SHOW / EXPLAIN / DESC / WITH`，拦截写语句、锁语句、文件读写与 `SLEEP / BENCHMARK`。
4. 防拖垮层：自动补 `LIMIT`（上限 500），并设置 `max_execution_time=15000`（15 秒）。
5. 脱敏层：报错与结果中自动遮蔽密码，不向前端或模型暴露明文凭证。
