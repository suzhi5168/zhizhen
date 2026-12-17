---
name: repo-sync
description: 智诊内置的线上分支代码同步与只读检索能力。通过公司内网 GitLab 只读 Token 维护各业务仓库线上分支的浅克隆镜像，支持连通测试、同步、全文检索和按行精读。
---

# repo-sync —— 线上分支代码同步与只读检索能力

本能力是智诊项目内置的独立代码获取技能与脚本。
不依赖本地 `robam/` 业务工作区目录。

## 配置来源

- 仓库与分支清单：`config/datasources.yaml` 的 `repos` 段（镜像目录、各服务仓库 URL、线上分支名与别名）。
- 只读凭证：`config/secrets.yaml` 的 `git` 段（`username` 默认 `oauth2`，`token` 填 GitLab `read_repository` 只读 Token）。
- 环境变量覆写：`ZHIZHEN_GIT_USERNAME`、`ZHIZHEN_GIT_TOKEN`、`ZHIZHEN_CONFIG_DIR`、`ZHIZHEN_DATA_DIR`。

## 命令行用法

统一输出 JSON。

```bash
# 查看仓库清单与本地镜像同步状态
./backend/.venv/bin/python skills/repo-sync/scripts/repo_sync.py list

# 秒测内网 GitLab 连通性与只读 Token 权限（不克隆代码）
./backend/.venv/bin/python skills/repo-sync/scripts/repo_sync.py test --repo user

# 同步单个服务线上分支
./backend/.venv/bin/python skills/repo-sync/scripts/repo_sync.py sync --repo user

# 并发同步全部 11 个业务仓库线上分支
./backend/.venv/bin/python skills/repo-sync/scripts/repo_sync.py sync --repo all

# 在线上镜像中全文检索（优先 rg，自动降级 grep）
./backend/.venv/bin/python skills/repo-sync/scripts/repo_sync.py search "checkIn" --repo user --glob "*.java"

# 按行精读镜像内文件（路径相对镜像目录，如 user/src/...）
./backend/.venv/bin/python skills/repo-sync/scripts/repo_sync.py read "user/pom.xml" --start-line 1 --max-lines 80
```

## 安全与口径边界

1. 认证通过内存环境变量与临时 `GIT_ASKPASS` 传递，磁盘 `.git/config` 绝不保存明文 Token。
2. 仅执行只读拉取（`--depth 1 --single-branch` 与 `reset --hard FETCH_HEAD`），不向远端推送任何改动。
3. 文件读取严格限定在镜像目录内部，拦截 `..` 路径穿越、`.git` 内部文件与二进制文件。
4. 检索与读取结果均附带线上分支名与当前 `commit_short`，避免混用本地未上线代码。
