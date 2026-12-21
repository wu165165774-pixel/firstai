# NovelForge

NovelForge 是面向长篇小说的本地优先 AI 创作系统。它把故事规划、章节生产、审核、正式正文与连续性事实分成可恢复、可审计的领域边界。小说工作台中的规划、正文生成与审核固定使用 DeepSeek；R8 悬疑蓝图/成书迭代也固定使用 DeepSeek。历史 Qwen 运行报告继续作为历史证据保留，不再用于本项目后续迭代。底层 Qwen Local Provider 仅为旧 API/运行兼容保留，工作台不会将其作为小说生成选项；`qwen3-embedding:0.6b` 仍仅承担既有向量检索，不生成小说文本。

## 当前能力

- `Novel Project -> Story Bible -> Novel Plan -> Story Arc -> Chapter Plan` 权威规划链。
- Planner 结构化候选生成与显式接受，固定坐标、revision 与 stale 门禁。
- Chapter Draft / Review / Rewrite / Re-review 工作流、持久队列和外部 Worker。
- 正文候选导入、人工接受、不可变 Manuscript revision 与全小说 Orchestrator。
- Session / Working / Long-term Memory、外部知识库、FAISS 与 Temporal Graph 双路检索。
- 接受后事实通过事务 outbox 和逐存储 checkpoint 回写 Memory、Vector 与 Temporal Graph。
- Vue 3 创作工作台：项目库、规划领域编辑、Planner 候选审核接受、章节生产、正文审核和事实投影状态。
- 快速创作入口：最低只填写故事设想与目标字数，保存强类型 Book Brief 后建立可恢复的 Story Bible + Novel Plan 聚合 Blueprint 候选；统一审核、编辑和接受前不写入正式规划。
- 大纲审核工作台：结构化查看与编辑 Story Bible / Novel Plan，检查作者要求覆盖、Run 事件和接受影响；Candidate revision 独立保存不可变历史，可逐字段比较并把完整或半成品旧版恢复为新版本。
- 审核式自动规划向导：确认 Novel Plan 后自动准备 Story Arc，并在每章接受后连续生成下一章 Chapter Plan；所有候选继续保持人工显式接受边界。
- 规划到生产衔接：本轮规划完成后可仅进入生产页，或明确点击“进入并启动本轮生产”；任务只冻结本轮 Story Arc、章节范围和已接受 revisions。正文人工接受后自动推进下一章，质量门和人工正文接受边界保持不变。
- 模型接口临时测试：工作台可测试 DeepSeek 直连接口或兼容网关；API Key 只随本次请求使用，不持久化。
- 可选 Bearer 身份认证：令牌绑定固定用户、资源所有权隐藏和管理员运维门禁。
- Provider 能力目录：区分注册、配置与实时可用状态，工作台按能力选择 Provider/Model。
- Prompt Catalog：内部 LLM 调用记录不可伪造的 prompt revision 与最终渲染摘要，Planner/Workflow 在工作台展示所选版本。
- 小说级确定性 ZIP 导出：仅包含 accepted manuscript、当前规划与逐文件 SHA-256 manifest。
- 通过书级审核后可冻结 append-only Book Edition，并从冻结快照确定性导出 ZIP/DOCX/EPUB；DOCX/EPUB 交付前有内建结构预检，另提供 EPUBCheck + LibreOffice 外部兼容验收 CLI（只有两工具真实通过才返回 PASS），当前生产路径高级版式样书也已完成 Microsoft Word 人工打开/显示 smoke。
- CI 与 tag 发布工程：自动回归、三镜像构建、确定性源码制品、checksum 及升级/回滚 runbook。
- 默认关闭的本地可信插件运行时：Manifest v2 完整性、Plugin API/Core SemVer 兼容、显式权限授权、事务式扩展注册、生命周期回滚和管理员 Catalog。
- RC 默认部署安全：宿主端口仅绑定 `127.0.0.1`、Debug 默认关闭、非本机暴露 fail closed，并由 Nginx 返回基础浏览器安全响应头。
- 正式版 Go/No-Go：聚合备份、迁移、导出、发布、插件、部署、依赖与真实产品旅程 PASS 证据；本地准入和 Hosted 分发状态分开判定。
- RC 依赖与回滚门禁：Backend/Frontend 完整 lock、容器与 GitHub Action 不可变引用、schema-aware 升级/回滚矩阵和隔离回滚探针。

## 启动

先确认 Docker Desktop 与 GPU 容器运行环境可用，再从仓库根目录执行：

```powershell
docker-compose -f docker-compose.yml -f docker-compose.worker.yml up -d --build
```

服务地址：

- 创作工作台：`http://localhost:18081`
- Backend API：`http://localhost:18080`
- OpenAPI：`http://localhost:18080/docs`
- Ollama：`http://localhost:11434`

### 查看隔离蓝图候选（clean49）

验收用的 clean49 蓝图候选保存在独立数据库，不会出现在正式工作台的项目列表中。需要审核该候选时，从仓库根目录运行：

```powershell
.\scripts\start_clean49_review.ps1
```

脚本会启动独立审核工作台 `http://localhost:18082`，并检查用户 `r8-brief-edition-20260903T143705` 的项目已经可见。审核完成后可运行 `.\scripts\stop_clean49_review.ps1` 停止临时容器；正式工作台 `http://localhost:18081` 始终连接正式数据库，不会被切换。

三个宿主端口默认只监听 `127.0.0.1`。不要为了远程访问直接改成 `0.0.0.0`；非本机绑定至少要求启用 Bearer 鉴权并关闭 Debug，面向不可信网络时还应在本机 loopback 前增加 HTTPS 反向代理与防火墙。完整边界见 [部署安全说明](docs/operations/DEPLOYMENT_SECURITY.md)。

工作台通过 Nginx 将同源 `/api/` 请求代理到 Backend，不依赖浏览器跨域配置。开发模式默认关闭鉴权；首次进入时填写用于隔离项目的 `user_id`。

## 启用身份认证

复制 `.env.example` 为不提交的 `.env`，设置 `AUTH_ENABLED=true` 与 `AUTH_TOKENS_JSON`。令牌映射格式如下：

```json
{
  "至少16字符的随机令牌": {
    "user_id": "author-1",
    "roles": ["user"]
  },
  "另一个管理员随机令牌": {
    "user_id": "operator",
    "roles": ["admin"]
  }
}
```

启用后，除 `/api/v1/health` 外的业务 API 都要求 `Authorization: Bearer <token>`。普通用户只能访问令牌绑定的用户、小说、Workflow Run 和 Memory；队列、Worker、DLQ、Operations 与 Prometheus 接口要求 `admin`。工作台令牌只保存在浏览器 `sessionStorage`，关闭会话后清除。不要把真实令牌写入仓库、URL、日志或验收文档。

插件 manifest 放在 `plugins/<package>/novelforge-plugin.json`，通过 `PLUGIN_ENABLED_JSON` 精确声明允许启用的插件 ID。代码执行默认关闭；启用时还需要 Manifest v2 entry point SHA-256、`PLUGIN_EXECUTION_ENABLED=true` 和 `PLUGIN_PERMISSION_GRANTS_JSON` 显式授权。`GET /api/v1/plugins` 仅允许管理员读取并返回当前 Backend 进程状态。插件运行在宿主应用进程权限下，不是恶意代码沙箱，只应加载来源可信且已审计的本地代码。完整契约见 [插件运维说明](docs/operations/PLUGINS.md)。

可在 Backend 容器内用临时随机令牌运行不暴露宿主端口的认证矩阵验收：

```powershell
docker exec -w /app novelforge-backend python scripts/verify_auth_runtime.py
```

## 配置模型 Provider

小说工作台、R8 生成运行器和项目质量迭代固定使用 DeepSeek 模型。只读 benchmark 与冻结正文复评也拒绝 Qwen 和非 DeepSeek 模型；历史 Qwen 报告保留为历史证据，不作为后续迭代输入。旧 Provider/API 兼容代码保留，但不用于本项目后续创作。将 DeepSeek API key 配置在不提交的 `backend/.env`（可从 `backend/.env.example` 复制），默认模型读取 `DEEPSEEK_MODEL`：

```text
DEEPSEEK_ONLY=true
QWEN_CHAT_ENABLED=false
DEEPSEEK_API_KEY=
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_MODEL=deepseek-v4.1-flash
DEEPSEEK_REQUEST_TIMEOUT_SECONDS=600
DEEPSEEK_MAX_RETRIES=2

# OpenAI-compatible Provider 保留为显式兼容选项，不是小说生成默认值。
OPENAI_API_KEY=
OPENAI_BASE_URL=https://api.openai.com/v1
OPENAI_MODEL=deepseek-v4.1-flash
```

默认部署在统一文本调用入口执行 DeepSeek-only 策略，显式指定 Qwen、DashScope、Claude 或其他模型的旧 API 请求同样会被拒绝；OpenAI 兼容传输只允许 DeepSeek 模型，并拒绝 Qwen/Distill 模型别名。临时接口测试也遵守同一限制。旧 Provider 实现只保留兼容代码，默认配置不能调用它们。Compose 将 `DEEPSEEK_ONLY=true` 与 `QWEN_CHAT_ENABLED=false` 固定传给 Backend 和执行 Worker。

DeepSeek 请求时限默认 600 秒，SDK 网络重试默认 2 次，可分别通过 `DEEPSEEK_REQUEST_TIMEOUT_SECONDS` 与 `DEEPSEEK_MAX_RETRIES` 配置。DeepSeek 未配置时，新小说任务应明确失败，不会自动回退到 Qwen。当前 Qwen embedding 仅用于向量检索；它与小说规划、正文生成和评审分开。

空 key 表示未配置。`GET /api/v1/providers` 返回能力与配置状态但不发起网络请求；增加 `?probe=true&timeout_ms=3000` 才会并行执行有界健康探测。响应不会包含 key 或 base URL。工作台使用同一目录选择 Provider/Model，并在目录暂时不可访问时保留手工输入回退。

工作台顶部的“模型配置”用于测试临时 DeepSeek 接口：填写 Base URL、DeepSeek 模型和 API Key 后点击“测试接口”。测试请求只发送一条极短提示，不保存密钥，也不会自动改变后台无人值守任务使用的 Provider。服务进程需重载才能读取新的模型策略与配置。

`GET /api/v1/prompts` 返回内部 Prompt ID、当前 revision 和可用 revisions，不返回 Prompt 正文。Agent、Planner、Workflow、Consistency 与 Memory extraction 的结果 metadata 使用 `prompt_provenance` 记录所选 revision、最终渲染字符数和 SHA-256；摘要用于核对实际请求，不作为正文或配置存储。

## 前端开发

```powershell
cd frontend
npm ci
npm test
npm run build
npm run dev
```

开发服务器运行于 Vite 默认端口，并把 `/api` 代理到 `http://localhost:18080`。生产镜像使用 `npm ci` 构建静态资源，并由 Nginx 提供 SPA fallback、静态缓存与后端代理。

## 文档

- [v1.0 中文使用说明（网页版 / 可打印 PDF）](docs/USER_GUIDE.html)
- [当前实现](docs/CURRENT_IMPLEMENTATION.md)
- [自动优质成书 Roadmap 2.1](docs/AUTONOMOUS_NOVEL_ROADMAP.md)
- [用自定义 Brief 一次运行到冻结成书](docs/operations/R8_ISOLATED_BOOK_RUN.md)
- [离线盲读和评分](docs/operations/R8_QUALITY_ACCEPTANCE.md#离线阅读与评分)
- [v1 历史 Roadmap](docs/ROADMAP.md)
- [Sprint 11A：Post-v1 创作入口与生产强化基线](docs/sprints/Sprint11A.md)
- [Sprint 11B：Book Brief 与大纲包候选](docs/sprints/Sprint11B.md)
- [Sprint 11H：Book Edition、书级修订与阅读器导出](docs/sprints/Sprint11H.md)
- [Sprint 08E.1](docs/sprints/Sprint08E1.md)
- [发布、升级与回滚](docs/operations/RELEASE.md)
- [依赖锁定与更新](docs/operations/DEPENDENCY_LOCKS.md)
- [插件契约与安全边界](docs/operations/PLUGINS.md)
- [Sprint 08E.2](docs/sprints/Sprint08E2.md)
- [Sprint 09A](docs/sprints/Sprint09A.md)
- [Sprint 09B.1](docs/sprints/Sprint09B1.md)
- [Sprint 09B.2](docs/sprints/Sprint09B2.md)
- [Changelog](docs/CHANGELOG.md)
