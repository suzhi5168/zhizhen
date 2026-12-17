---
name: log-query
description: 智诊内置的 Kibana 只读日志查询能力。用于查询线上服务报错日志、按 TraceId / 线程 / 关键词追溯上下文、按 1 小时分片拉取 4 小时巡检日志，以及检测 Kibana 连通性。
---

# log-query —— 线上日志只读查询能力

本能力是智诊项目内置的独立日志查询技能与脚本。
不依赖外部 `robam/ops`。

## 配置来源

- 非敏感配置：`config/datasources.yaml` 的 `logs` 段（Kibana 地址、服务索引、字段映射、时区）。
- 可选认证凭证：`config/secrets.yaml` 的 `logs.<env>` 段（`api_key` 或 `username` / `password`）。
- 环境变量覆写：`ZHIZHEN_LOG_API_KEY`、`ZHIZHEN_LOG_USERNAME`、`ZHIZHEN_LOG_PASSWORD`、`ZHIZHEN_CONFIG_DIR`。

## 命令行用法

统一输出 JSON。成功返回 `"ok": true`，失败返回 `"ok": false` 与 `"error"`。

```bash
# 查看已配置的日志环境
./backend/.venv/bin/python skills/log-query/scripts/log_query.py env

# 列出服务与索引映射
./backend/.venv/bin/python skills/log-query/scripts/log_query.py services

# 实测 Kibana 连通性与延迟
./backend/.venv/bin/python skills/log-query/scripts/log_query.py test

# 查看服务字段映射
./backend/.venv/bin/python skills/log-query/scripts/log_query.py fields --service user

# 查询最近 30 分钟 ERROR 日志
./backend/.venv/bin/python skills/log-query/scripts/log_query.py query \
  --service user --level ERROR --last 30m --limit 50 --order desc

# 4 小时巡检分片拉取（255 分钟窗口按 60 分钟切片，避免单次 500 条截断）
./backend/.venv/bin/python skills/log-query/scripts/log_query.py query \
  --service user --level ERROR --last 255m --slice-minutes 60 --limit 500 --order desc

# 按 TraceId 跨服务追踪完整调用链
./backend/.venv/bin/python skills/log-query/scripts/log_query.py query \
  --service all --from "2026-12-14 08:00:00" --to "2026-12-14 08:30:00" \
  --trace-id "<TraceId>" --limit 100 --order asc
```

## 安全与结果口径

1. 只放行 Kibana 代理的 `_search` 与 `_field_caps` 只读端点。
2. 禁止自动跟随 HTTP 重定向，防止凭证泄露。
3. 单次窗口上限 7 天，单次返回上限 500 条，响应上限 20 MiB。
4. `partial=true` 表示超时或部分分片失败，必须视为结果不完整，不可当成“无报错”。
5. `truncated=true` 表示存在更多命中，缩小窗口或启用 `--slice-minutes` 分片查询。
