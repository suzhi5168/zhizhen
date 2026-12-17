# AIO 智诊

AI 24 小时线上值守与对话式智能排查平台。
核心形态为唯一入口的对话式值守桌面（`/` 与 `/pet`）。
项目已内置日志、线上代码镜像与只读数据库三套独立能力，不依赖外部 `robam` 工作区或 `ops` 脚本。

## 目录结构

```text
zhizhen/
├── config/                    # 数据源配置与凭证模板（secrets.yaml 已 .gitignore）
│   ├── datasources.yaml       # Kibana 地址/索引、内网 GitLab 11 仓库/分支、MySQL 只读连接
│   ├── datasources.yaml.example
│   └── secrets.yaml.example   # 敏感凭证模板（复制为 secrets.yaml 并 chmod 600）
├── skills/                    # 智诊内置三套只读能力与一套共用排查方法
│   ├── _common/               # 公共配置加载器与凭证脱敏
│   ├── log-query/             # Kibana 7.17.8 只读查询与大窗口分片拉取
│   ├── repo-sync/             # 内网 GitLab 线上分支浅克隆镜像、同步与检索
│   ├── db-readonly/           # PyMySQL 生产只读查询、跨库寻表与五重只读校验
│   └── incident-investigation/ # 自动巡查与对话共用的取证方法（方法本身不执行查询）
├── data/
│   ├── repos/                 # GitLab 线上分支只读镜像缓存（不入 git）
│   ├── knowledge/             # 智诊自有知识库目录
│   └── records/               # 智诊自有排查记录归档目录
├── backend/
│   ├── app/                   # FastAPI 后端（巡检、归档、多 Agent、实况对话、运行日志）
│   ├── web/                   # 唯一前端：对话式值守桌面（pet.html / pet.js / pet.css / 独立角色动画层）
│   └── data/                  # 运行态数据、SQLite 归档库（zhizhen.db）、每日备份与运行日志（logs/）
└── docs/                      # 历史需求说明书、方案与本地试用记录
```

## 核心运行机制

1. **每 4 小时整点持久巡检**：默认按北京时间 `00:00 / 04:00 / 08:00 / 12:00 / 16:00 / 20:00` 触发。调度状态落盘 `backend/data/patrol/schedule_state.json`，同槽位重启不重复执行。
2. **分片防截断日志采集**：单轮覆盖 `4h15m`（含 15 分钟重叠防漏采），按 `60` 分钟拆成 5 个切片并行拉取 8 个服务 ERROR 日志并合并去重。
3. **6 条只读 SQL 对账规则**：每轮按规则周期检查业务数据盲区，规则文件在 `backend/data/patrol_rules.json`。
4. **排查前自动同步线上代码**：触发自动排查或深度排查前，按需增量同步目标服务的 GitLab 线上分支（`main`，仅 `web` 为 `master`，5 分钟内防抖）。
5. **实况对话式桌面（`/`）**：支持快捷运维指令与自由提问自动立案多 Agent 排查（`POST /api/desk/chat`），通过 SSE（`GET /api/cases/{id}/events`）实时驱动主卡与角色状态。
6. **独立角色动画层**：角色渲染与玩耍调度独立在 `pet-runtime.js`、`pet-play.js` 与 `backend/web/pet/`。当前仅本地调试使用上游素材；后期替换公司原创角色只需换素材与动作映射，不改业务代码。
7. **启动自愈**：服务启动自动把上次进程意外中断滞留的 `running` 案卷回收为 `error` 状态。

## 告警排查

- 排查方法借鉴 robam 的 `online-issue`，沉淀在 `skills/incident-investigation/SKILL.md`。自动巡查和聊天立案读取同一份方法。
- Skill 规定取证顺序和结论条件。平台服务端执行明确的只读工具、结果分页、完整性标记和证据缺口补查，不能只依赖提示词自觉执行。
- 自动立案带入本轮告警样本的时间、TraceId 和堆栈摘要。粘贴告警时也能识别明确标注的 TraceId。
- 有 TraceId 时先在窄时间窗跨服务查请求上下文。没有 TraceId 时只把同一服务和线程的日志当候选线索。结果不完整时保留原标记和分页位置。
- 同工作区的 `知识/` 和 `排查/` Markdown 可供只读检索。智诊独立运行时继续使用自有知识库与归档。
- 首轮证据不足时围绕主要缺口补查一轮。案卷用 `diagnosis_status` 标明根因是否已验证。报告生成状态独立记录。

## 超时与整案预算

- 自动巡查和人工深度排查的整案预算默认 1800 秒。对话立案的整案预算默认 1200 秒。
- 预算到期后不再进入新的取证或分析阶段。已经发出的单个请求允许按自身超时返回。平台保留一次报告生成调用，未验证的根因保留 `insufficient_evidence`。
- 单次模型请求默认超时 180 秒。失败后最多重试 1 次。OpenAI SDK 的隐式重试已关闭，避免与平台重试叠加。
- 以上配置支持 `INVESTIGATION_AUTO_BUDGET_SEC`、`INVESTIGATION_CHAT_BUDGET_SEC`、`LLM_REQUEST_TIMEOUT_SEC` 和 `LLM_MAX_RETRIES`。修改后重启服务生效。

## 存储、去重与运行日志

- **告警归档库（SQLite 3 WAL）**：位于 `backend/data/zhizhen.db`。旧版告警表继续供页面使用，生命周期数据另外保存在告警类型、发生记录、案卷、排查轮次、诊断和版本化输出表中。
  - `alerts` 按归一化 `signature` 归并；`alert_occurrences` 保存每轮发生记录；同一连续问题复用一个案卷和已有诊断。
  - `investigation_runs` 记录每次实际排查；`diagnoses` 记录结论依据；`case_outputs` 分开保存聊天短结论、修复交接和技术报告。
  - 告警静默满一个完整巡查窗口后结束当前问题。以后再次出现时新建案卷并指向上一段案卷。
  - `samples` 按 `message + stack` 的 `content_hash` 去重，每签名最多保留最近 20 条不同样本。
  - 每天首次写入前自动热备到 `backend/data/backup/zhizhen-YYYYMMDD.db`，保留最近 30 份副本。
- **平台自身运行日志**：位于 `backend/data/logs/`，按天轮转（默认留 30 天，可用 `ZHIZHEN_LOG_KEEP_DAYS` 调整）：
  - `app.log`：业务运行主日志（同步输出 stdout）。
  - `access.log`：API 与页面请求状态码及耗时（ms）。
  - `metrics.jsonl`：结构化 JSONL 指标流（LLM token/耗时、工具调用、巡检汇总、仓库同步、对话意图）。

## 快速启动与数据源验证

1. 准备依赖与凭证（严禁将凭证提交 git）：

```bash
cd /Users/feng/robam/zhizhen
./backend/.venv/bin/pip install -r backend/requirements.txt
cp config/secrets.yaml.example config/secrets.yaml
chmod 600 config/secrets.yaml
# 填写 config/secrets.yaml 中的 git.token（read_repository）与 database.prod.password
# 同时支持环境变量覆盖：ZHIZHEN_GIT_TOKEN / ZHIZHEN_DB_PASSWORD / DEEPSEEK_API_KEY
```

2. 单独测试三路内置只读能力：

```bash
./backend/.venv/bin/python skills/log-query/scripts/log_query.py test
./backend/.venv/bin/python skills/repo-sync/scripts/repo_sync.py test --repo user
./backend/.venv/bin/python skills/db-readonly/scripts/db_readonly.py test
```

3. 启动服务并访问 `http://127.0.0.1:5180/`：

```bash
cd /Users/feng/robam/zhizhen/backend
./.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 5180
```

## 当前开发进展（截至 2026-12-14）

### 已改（本地，未提交 git）

- 阶段 1：内置 `log-query`、`repo-sync`、`db-readonly` 三套只读技能脚本与配置模板，三路实测全通。
- 阶段 2：后端替换全部工具层并清除所有外部 `robam` / `ops` 硬依赖；新增僵尸案卷启动自愈。
- 阶段 3：实现每 4 小时固定整点持久化调度、`4h15m` 按 60 分钟切片采集、排查前自动拉仓。
- 阶段 4：对话式桌面实况化并接管根路径 `/`，已清理旧五栏静态前端文件（`backend/web/` 仅留对话桌面）。
- 观测与精度：补齐 `backend/data/logs/` 三类结构化运行日志；修复 `archive/writer.py` 的 `4h15m` 折算比例（`0.9412`）。
- 大肥鱼 AI 监控助理陪伴层（`pet_companion.py` / `pet-play.js` / `pet.js`）：新增双脑意图分流（闲聊不误立案）、交接班迎宾请安、作息 × 饭点 × 节气 × 告警紧张度动态动作权重、排查 SSE 全工具演艺、拖拽悬空与分部位点击、右键投喂/哄睡/算力钱袋胶囊菜单、值守待办提醒及每晚 23:30 自动撰写《大肥鱼值班手账》（落盘 `zhizhen.db`）。

### 待推进

- 本地持续功能优化与体验打磨（如通知渠道配置浮层、排查准确率调优、自定义告警规则交互等）。
- 替换为携带公司元素的原创角色素材。
- 阶段 5（暂未启动）：制作公司内网服务器 Docker Compose / systemd 独立部署包与上线体检脚本。
- 视情况清理已不再使用的演示路由 `backend/app/pet_demo.py` 与 `backend/data/pet_demo/`，并将项目纳入 git 版本管理。

## 安全边界

- 日志、GitLab 仓库与生产 MySQL 全程只读；AI 永不写生产库，修复只给只读核验后的建议 SQL。
- GitLab 认证通过临时内存 `GIT_ASKPASS` 传递，磁盘 `.git/config` 绝不保存明文 Token。
- MySQL 建连强制 `SET SESSION TRANSACTION READ ONLY`、单条白名单校验、自动 `LIMIT` 与 15 秒超时。
- 所有展示层、日志与指标输出前统一脱敏，前端不回显任何明文凭证。
