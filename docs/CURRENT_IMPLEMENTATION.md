# NovelForge 当前实现状态

## 1. 快照信息

- 项目：NovelForge
- 快照日期：2026-08-30
- 已发布版本：`v1.0.0`
- 当前 HEAD：`fa7e64a`（checkpoint commit，未打 tag）
- Schema 版本：8
- 当前阶段：Roadmap 2.1 R7 — Book Review、Book Edition 冻结、书级修订分支、专用授权和跨请求协调器首个纵切（尚未发布）
- 当前主路线：[自动优质成书 Roadmap 2.1](AUTONOMOUS_NOVEL_ROADMAP.md)

`v1.0.0` 已完成本地 Go/No-Go、Hosted CI 和 Hosted Release。当前工作区包含一批尚未提交、尚未形成新版本的发布后增强；它们不能被描述为已发布功能。

本文只记录当前真实实现，不再重复拼接早期 Sprint 快照。历史演进保存在 `docs/sprints/`、`docs/CHANGELOG.md` 和 Git 历史中。

当前 Compose 挂载的实际 `data/novels.db` 只读 `PRAGMA user_version=1`；代码目标 Schema 为 v8。生产/验收数据尚未由本轮自动迁移，升级必须沿用离线备份与显式 migration 流程。

书级修订协调器 Worker 为显式 opt-in profile：完成 Schema migration 后可运行 `docker-compose --profile book-revision -f docker-compose.yml -f docker-compose.worker.yml up -d book-revision-worker`；默认 Compose 不启动该服务。

---

## 2. 产品目标

当前北极星目标：

```text
作者输入故事设想 + 目标字数
  -> 系统生成完整全书蓝图候选
  -> 作者统一审核、编辑、接受
  -> 作者授予监督写作或自动成书权限
  -> Director / Scene / Writer / Critics / Judge 自动闭环
  -> accepted Manuscript + validated ChapterStateDelta
  -> 全书编辑与读者格式导出
```

当前系统已完成大部分领域和运行底座，但还没有完成“一次审核完整大纲后自动生成整本优质小说”的产品闭环。

---

## 3. 已发布的 v1.0.0 能力

### 3.1 基础运行与 Provider

- FastAPI、Uvicorn、Docker Compose 和独立 Worker。
- 本地 Ollama `qwen3:8b` 与 `qwen3-embedding:0.6b`。
- Qwen Local、DeepSeek、OpenAI、Claude、DashScope Provider 适配。
- Provider 能力目录、配置状态、健康探测和模型选择。
- Prompt Catalog、不可伪造的 prompt revision 与请求摘要 provenance。

云 Provider 只有在运营方配置有效密钥和端点后才可用；没有真实密钥时不宣称付费生成验收通过。

### 3.2 权威规划链

```text
Novel Project
  -> Story Bible
  -> Novel Plan
  -> Story Arc
  -> Chapter Plan
```

- Novel Plan 使用不可变 revision、乐观并发和 Project/Bible 来源 revision。
- Story Arc 是独立持久化实体，具有稳定 `arc_id`。
- Chapter Plan 是独立持久化实体，只保存 `arc_id`；卷号和弧号通过 Story Arc JOIN 推导。
- `is_stale` 基于来源 revision 不匹配。
- Planner 支持 Novel Plan、Story Arc 和 Chapter Plan 三种结构化候选。
- Planner generation 保持 candidate-only、`persisted=false`，接受通过独立边界进入领域存储。
- Story Arc 和 Chapter Plan 固定坐标、canonical entity reference 和 stale gate 已实现。

### 3.3 Canon、Memory、RAG 与一致性

- Canonical Entity Registry、稳定 entity ID、别名索引和确定性解析。
- Story Bible 人物/地点显式对齐。
- Session、Working、Long-term Memory 生命周期、revision、TTL、提升和事件审计。
- SQLite Memory、FAISS、Embedding、关键词/向量混合召回。
- 独立 External Knowledge SQLite/FAISS 命名空间和可追踪 citation。
- Vector/Temporal Graph 双路检索、超时隔离、RRF 融合、去重和字符预算。
- Temporal Graph 事件/关系、章节有效区间、不可变来源 revision 和历史查询。
- Knowledge Perspective 已支持 WORLD_TRUTH、CHARACTER_KNOWLEDGE、CHARACTER_BELIEF、READER_KNOWLEDGE。
- Consistency Engine 可阻断身份、关系、生死、地点、时间线、证据和知识范围冲突。

### 3.4 Chapter Workflow 与质量门

```text
Chapter Draft
  -> Review
  -> Rewrite
  -> Re-review
  -> Quality Gate
```

- Chapter Workflow 绑定 fresh Chapter Plan ID/revision。
- Grounding 注入 Project、Story Bible、Novel Plan、Story Arc、Chapter Plan、Canon、accepted prior Manuscript 和检索证据。
- Review 输出结构化维度分数、问题和 candidate facts。
- 支持最低 overall/维度阈值、问题追踪、自动重写、停滞检测和最大修订轮次。
- 确定性 Consistency conflicts 可否决模型自评。
- 持久化 Run、事件、章节版本、异步队列、DLQ、超时、背压、重试和恢复已实现。

### 3.5 Manuscript、事实投影与全书编排

- 每章使用稳定 Manuscript Chapter，正文 revision append-only。
- 质量门通过的 Workflow 默认只能导入为 reviewed candidate，不会自动接受。
- Novel Orchestrator 已增加显式 `production_mode=authorized_auto` 契约：创建时必须携带授权 ID、授权 revision 和带时区的过期时间；监督模式保持默认兼容。
- 授权自动接受只在 Workflow 完成、委员会 `pass`、硬门/专项 Critic/Story State 逾期门均通过、完整 Quality Vector 达到更高阈值、Grounding source revisions 与候选 Manuscript revision 精确匹配时调用现有 Manuscript acceptance 服务；否则保留 `waiting_for_acceptance` 并记录 `auto_acceptance_blocked` 事件。
- 自动接受事件记录授权 ID/revision、质量向量和 source revisions，并复用 accepted-only projection 边界；不会绕过 Manuscript、Memory、FAISS、Temporal Graph 或 Story State 的领域服务。
- `POST .../revoke-authorization` 可在运行中用乐观 revision 撤销自动授权，切回 `supervised`，保留授权与撤销审计且不删除候选/历史。
- `POST .../update-authorization` 可在监督任务上授予自动授权，或在自动任务上轮换授权 ID/revision/expiry；严格要求未来时区 expiry 与递增授权 revision，并保留 granted/updated 审计事件。
- Orchestration summary 暴露当前授权与历史最高 revision，工作台据此预填下一 revision；已排队 Workflow 绑定授权快照，授权变化不会追认旧候选。
- Manuscript 显式接受使用乐观并发并重新验证规划来源。
- candidate facts 随 Manuscript revision 冻结。
- 只有 accepted revision 才通过 outbox 投影 Memory、FAISS 和 Temporal Graph。
- 投影使用逐 sink checkpoint、幂等 retry、启动恢复和旧 revision 撤回/重激活。
- Novel Orchestrator 冻结 Chapter Plan revision 顺序，一次只排队一章。
- Orchestrator 支持暂停、恢复、失败重试、幂等创建、事件审计和重启恢复。

### 3.6 Vue 工作台与运维

- 项目库、规划编辑、Planner 候选审核、Workflow 创建、全书任务和正文审核。
- 事实投影状态、失败重试和 accepted-only 小说导出。
- 可验证 ZIP 包含当前规划、accepted Markdown 和逐章 Markdown。
- Bearer 鉴权、用户/小说隔离和管理员运维门禁。
- 离线备份/恢复、显式 Schema Migration、依赖锁定、升级/回滚矩阵。
- 插件 Manifest/Catalog 和 opt-in 受控本地插件运行时。
- CI、生产镜像、确定性 Release artifacts 和 SHA-256 校验。

---

## 4. 当前发布后增强（未发布）

以下功能存在于当前脏工作区，自动化测试已覆盖，但尚未形成新版本。

### 4.1 Book Brief 后端契约

- Book Brief 是 Novel Project 的强类型作者意图视图，不增加重复权威表。
- `GET/PATCH /api/v1/novels/{novel_id}/book-brief` 提供结构化读取和乐观并发更新。
- 核心字段继续使用 Project 列；读者、语气、POV、章节字数和结局等扩展字段合并到 `metadata.book_brief`。
- 返回 outline readiness、阻断字段、建议字段和预计章节数。
- Brief 更新只增加 Project revision；Story Bible/Novel Plan 内容 revision 不变，下游按既有来源 revision 规则变 stale。
- Quick Create 在生成 Story Bible 候选前先保存 Book Brief；特色已改为可选，最低输入为故事设想和目标字数。

当前限制：尚无独立 Book Brief 不可变历史。Quick Create 与聚合审核 UI 已覆盖读者、POV、章节字数和结局方向。

### 4.2 Blueprint candidate workspace

- 独立非权威 `blueprint_runs.db` 持久化 Run、阶段结果、operation lease、错误和事件。
- 每次 resume 只生成 Story Bible 或 Novel Plan 一个阶段，失败后返回对应 pending 状态并可重试。
- Novel Plan 生成可读取同一 Run 中未接受的 Story Bible candidate，不要求提前更新正式 Story Bible。
- Run 冻结 Book Brief 与 Project/Story Bible/Novel Plan revisions；来源变化后实时显示 stale 并阻止继续。
- ready read model 聚合 Story Bible candidate、Novel Plan candidate 与逐要求 coverage report。
- 创建支持严格幂等匹配，读取和控制绑定 user/novel，候选工作区可在 Backend 重启后继续。
- `workspace_persisted=true` 与 `authoritative_persisted=false` 明确区分候选进度和正式规划。

聚合接受按 Story Bible -> entity alignment -> Novel Plan 顺序复用现有领域服务，自动将候选人物名称重绑定为正式 `entity_id` 和新的 Bible revision；无法唯一对齐时不会写 Novel Plan。Run/阶段/候选摘要用于恢复跨数据库 checkpoint 失败，避免重试重复写入。“大纲审核”工作台提供 Run 恢复、结构化 Story Bible/Novel Plan 卡片、候选表单修订、coverage 重校验、事件审计和统一接受；Quick Create 已转入该工作台。候选 PATCH 使用 Run optimistic revision，只在 fresh、未接受状态写 workspace，并确定性校验跨候选人物引用。coverage `intent_polarity_v2` 解析 forbid/require/preference、对象和前后置极性证据，检测候选冲突与 Book Brief 同对象冲突；metadata 不参与证据，旧 v1 报告必须显式 revalidate，同义改写仍诚实保留 unresolved。

候选内容现使用独立 Candidate revision：生成、作者修订、coverage revalidate 和恢复都会在 `blueprint_candidate_revisions` 追加不可变快照，Run revision 继续只负责操作级乐观并发。旧 workspace 自动补 `legacy_baseline`；历史详情、逐字段 diff、下游影响和接受影响均有 owner-scoped API。恢复历史版本会创建下一 Candidate revision，恢复半成品则回到 Novel Plan 生成阶段，且不会写正式规划。候选数据库默认不自动清理，也不属于正式备份权威清单；未来清理必须显式、可预览且不影响权威恢复。

R2 第一切片新增 `full_book_budget_v1` 编译器：根据冻结总字数、单章偏好和 Novel Plan 分卷权重，确定性产生 Volume/Arc/连续 Chapter 坐标、精确字数预算、八阶段路线和逐章 Narrative Rhythm。默认终局五章为 build/tension/climax/aftermath/release；前端提供阶段长度、Arc 坐标和章节节奏图。GET 保持零写入预览；POST 以独立 Compilation revision 在 `blueprint_full_book_compilations` 追加不可变 workspace artifact，绑定 Candidate revision，候选或来源变化后显式 stale。compilation 同时内嵌 `global_story_director_v1` 初始路线，强类型保存主线、冲突、悬念、高潮、Plot milestone、人物弧、伏笔窗口和阶段情绪/节奏指令，并明确尚未初始化运行时进度。该结果仍不创建正式 Arc/Chapter，后续仍需可恢复分批 LLM 生成与统一接受。

R2 Arc 批次使用当前 compilation 的固定坐标和章节范围，通过仅供 Blueprint 内部调用的 Planner candidate-context 同时读取未接受 Story Bible/Novel Plan。`blueprint_arc_candidates` 按坐标保存 append-only rN 尝试；Run operation lease、批次状态、逐项错误和 stale 支持失败后原位重试。前端每批默认领取 3 个，展示 ready/failed 与范围。Arc candidate 仍为 `persisted=false`，没有创建正式 Story Arc。

R2 Chapter 批次只领取 ready Arc candidate 覆盖的章节，使用确定性临时 `candidate_arc_id` 和 candidate Bible/Plan/Arc/前序 Chapter grounding。`blueprint_chapter_candidates` 按章节保存 append-only rN；章节号、字数、阶段、节奏、至少两个 scene beats 和 start/end state 变化均 fail closed。无 ready Arc 时零领取且不推进 Run。UI 默认每批 5 章并展示进度/失败/stale；正式 Chapter Plan 仍为零写入。

R2 `full_book_blueprint_v1` validator 只读聚合 Run/Compilation/Arc/Chapter/coverage，核对来源与上游 revision、全坐标覆盖、字数回收、临时 Arc 绑定、Stage/Rhythm、场景与状态变化、`persisted=false` 边界。报告给出 path 级 issue、错误/警告计数与未来统一接受门禁；UI 已展示。完整 5 Arc/40 Chapter 测试得到 120000 字、0 error，并确认正式 Arc/Chapter 列表为空。

R2 Arc/Chapter 现各自提供 owner-scoped append-only 历史、逐字段 diff、作者 JSON 修订和 restore-as-new-revision。Arc revision 改变会使绑定旧修订的 Chapter candidate 显式 stale，只有重新生成到当前 Arc revision 后才能通过全书 validator。编辑/恢复继续只写 Blueprint workspace，并由 Run optimistic revision 保护。

R2 完整统一接受使用独立 `/accept-full-book`：先执行全书 validator 与 unresolved 人工确认，再复用五层权威领域服务，按正式 Story Bible entity IDs 重绑定人物/地点，并把 Chapter 临时 Arc ID 换成新建 Story Arc 的稳定 `arc_id`。每个正式 Arc/Chapter 都在 workspace 保存 digest checkpoint；若正式写入后 checkpoint 失败，重试会通过实体 metadata 对账并继续，不重复创建。完整成功后 Run 记录实际 Arc/Chapter 计数，重复请求幂等。UI 在 compilation 存在时隐藏 Bible/Plan-only 旧接受入口，并只在全书硬门通过时显示完整接受。

### 4.3 Quick Create 与 Story Bible generation

- 前端最低输入故事设想和目标字数，可选输入特色、类型、文风、目标读者、POV、单章目标字数和结局约束。
- 系统先创建 Novel Project，再生成完整 Story Bible 候选。
- Story Bible generation 返回结构化、已验证、`persisted=false` 的候选。
- 候选支持一次自动结构化输出重试。
- 作者编辑并接受 Story Bible 后，显式对齐人物和地点实体。
- 系统随后生成 Novel Plan 候选，接受后进入自动规划向导。

当前限制：生成仍附带可读的自由文本 instruction，但它已不再是作者要求的唯一存储位置；同义改写通过 embedding 只提供非阻断 advisory，不能替代确定性 coverage 或人工极性判断。

### 4.4 Planner 稳定性

- Planner 增加更严格的完整 JSON 输出限制。
- 第一次结构化输出无效或截断时，以低温、无推理和更高 token 预算重生成一次。
- parser 增加常见字段别名兼容，但最终仍进入严格 Pydantic schema。
- metadata 记录生成次数、首次 finish reason 和结构化重试状态。

### 4.5 自动规划与生产衔接

- Auto Planning Wizard 可生成并接受一个 Story Arc 和连续 Chapter Plan 范围。
- 固定卷/弧/章坐标、接受顺序和 production selection 由确定性前端函数构建。
- 完成后可留在规划页、进入生产页或启动本轮范围的 Novel Orchestration。
- Orchestrator 可同步 `waiting_for_workflow`，并为可恢复运行建立新的 Workflow attempt。
- 正文人工接受后，工作台可推进等待接受的全书任务。

当前限制：向导仍要求作者填写卷号、弧号、起始章节、章节数和每章字数；它不是 Roadmap R2 的全书蓝图编译器。

### 4.6 Chapter Workflow 连续性与分场景写作强化

- accepted prior Manuscript 使用结尾 excerpt 作为下一章连续性 handoff。
- 长章节按照 Chapter Plan scene beats 分段生成。
- 每个 scene beat 可携带 `quality_contract`：required terms、forbidden terms、POV/地点/参与者标记、状态变化标记和未来场景边界。
- 分段拼接会裁剪重复 overlap、元话语和段落重复。
- `SceneContractValidator` 对当前场景执行确定性 required/forbidden/future 信息、POV、地点、参与者、状态变化与 closing-state 检查；已接受的场景前缀不会在失败时被覆盖。
- `scene_retry_attempts` 提供有界的当前 scene 重生成；只有验证通过的候选才提交到章节正文，失败时保留 `failed_segment`、违规码和重试证据。
- WorkflowStorage 以 append-only `workflow_scene_revisions` 保存每个候选 scene 的 revision ID、source digest、正文 hash、验证结果和提交状态；run detail 与只读 scene-revisions API 可在重启后恢复审计，不会把场景候选当作 Manuscript revision。
- 跨 Workflow resume 会沿当前 run 的 parent lineage（不包含兄弟分支）选择同一 Chapter Plan/source digest 下连续通过的最长 scene 前缀；只在父 run 于 segmented draft 阶段失败时自动启用，Review/Rewrite 失败仍保留最新整章正文。可通过 `scene_checkpoint_scene_id` 或 `scene_checkpoint_scene_order` 显式选择前缀，恢复后从下一场继续，checkpoint provenance/hash 会写入 Workflow metadata。
- 增加旧开场复写、跨章复述、章内重复、长度填充和计划越界的确定性检测。
- Review/Rewrite 获得更明确的 Chapter Plan、连续性、长度和事实提取契约。
- 失败保留为可恢复运行，不自动导入 Manuscript。

当前限制：POV、地点、参与者和 closing-state 的正文检查需要 Chapter Plan 在 `quality_contract` 中提供显式文本标记；未提供标记时不会进行猜测式语义判断。委员会默认仍是确定性模式；显式 `critic_mode=hybrid` 时已可独立调用七个专项 Critic，并保存模型路由、token、延迟和 prompt provenance。Workflow 级 `critic_budget_tokens`、剩余预算和 `rewrite_scope` 已接入；scene 级 targeted rewrite 会只复评受影响 Critic，并对未受影响维度做回归保护。Novel Orchestration 现累计跨章节评审 token/延迟/失败/估算成本并在任务摘要显示，`critic_routing=importance` 可按章序和 Arc 边界选择核心/完整委员会；Story State obligation report 已进入整章/分场景 Grounding，但书级人工校准和 scene revision 明细交互仍待实现。
- R4/R5 首个 Scene Engine/Committee 纵切已完成：`ScenePlanner` 将 Chapter Plan scene beats 编译为稳定、只读的 `SceneContract`，包括 POV、参与者、地点、时间、节奏、表面目标、冲突、揭露、turning point、opening/exit state、required state change 与字数预算；Grounding 将章节级和分场景 contract 提供给 Writer。当前已接入确定性 validator、有界当前场景重生成、append-only scene revision、lineage checkpoint 局部恢复、ReviewCommittee/Quality Vector 和七维确定性 Critic Panel。委员会只生成审计报告和 targeted rewrite plan，不写正文或 Canon；对 scene state change 与 Review 的 `story_state_proposal` 只做 advisory 对账，正式投影仍要求 accepted Manuscript。Chapter Grounding 还会读取当前章节的 Story State obligation report，以只读 `story_state_obligations` 注入整章/分场景 Writer 与 Critic context；逾期承诺由 Committee 生成 hard gate，due 窗口保持 advisory；无 Story State plan 时显式标记 `no_plan`，不阻塞旧项目。

### 4.7 临时 Provider 接口测试

- 工作台可对 Ollama、OpenAI-compatible 和 Anthropic 协议发送有界测试请求。
- API Key 只存在于当前请求，不持久化，也不返回给客户端。
- 错误输出进行长度限制和密钥清理。

该接口只验证临时连接，不改变后台 Workflow 的正式 Provider 配置。

### 4.8 只读章节质量基准

`backend/app/benchmarks/` 提供不接入正式 Orchestrator 的实验纵切：固定三场 Chapter Plan fixture 可生成短/中/长目标，`BenchmarkService` 在内存中运行 Draft、Review、必要的 Rewrite/Re-review，并汇总 Scene Contract validator、Review Committee/Quality Vector、review-required 原因、prompt/completion/total tokens、延迟、正文长度和配置单价下的估算费用。每场最多 3 次生成/补写，补写提示要求逐字落实状态证据；目标字数 90% 是确定性硬门；整章和单场景均有 80 个非空白字符的精确重复硬门。`BenchmarkReport` 与样本强制 `persisted=false`、`writes_performed=false`，不会写入 Novel、Canon、Manuscript、Story State 或 Orchestration。

人工质量校准使用独立 `HumanRating`，只生成 machine-minus-human `calibration_delta`；没有人工评分时报告明确为空，不能把模型分数称为人工验收。`backend/app/benchmarks/cli.py` 可选择场景、`mystery`/`romance` fixture profile 并输出实验 JSON 文件；空场景选择不会静默运行默认套件。新增 `--blind-from-report`/`--blind-output` 导出不含机器评分的离线盲评包，以及 `--merge-report`/`--ratings` 不调用 Provider 的离线评分合并；未知样本 ID 和冲突参数 fail closed。确定性 fake-provider 测试覆盖 fixture digest、跨题材 profile、盲评脱敏与离线合并、CLI 冲突校验、Writer 未来信息边界、精确重复硬门、pass、重写闭环、长度硬门、空选择和人工校准（15/15）。

当前限制：尚未把真实 Qwen 长章节结果写入发布证据，也未完成多题材人工盲评；真实运行必须在 Compose 中执行并保留 provider 不可用、解析失败和 review_required 等非 PASS 结果。

Compose 真实样本（2026-08-25）已保留在 `data/qwen_chapter_benchmark_short.json`、`data/qwen_chapter_benchmark_medium.json`、`data/qwen_chapter_benchmark_long.json`、第二轮 `data/qwen_chapter_benchmark_short_v3.json`、边界失败样本 `data/qwen_chapter_benchmark_short_v4.json` 以及修复后 `data/qwen_chapter_benchmark_short_v5.json`、`data/qwen_chapter_benchmark_medium_v3.json`、`data/qwen_chapter_benchmark_long_v3.json`、重复门复测 `data/qwen_chapter_benchmark_short_v6.json`：第一轮短/中/长分别为 17,623 tokens/92.9 秒/overall 75/`review_required`、22,755/131.3 秒/78/`review_required`、26,665/140.4 秒/84/`review_required`；移除 Writer 可见未来 `reserved_terms` 后，短/中/长复测分别为 6,996 tokens/48.5 秒/overall 85、30,314 tokens/171.4 秒/overall 84、22,606 tokens/130.2 秒/overall 84；新增重复门后短样本 v6 为 7,026 tokens/51.3 秒/overall 82，3/3 场通过且重复门通过。所有样本均无人工评分；机器 PASS 不能作为质量接受或发布 PASS。对既有长样本检测到 441 字符精确重复，后续同类长样本必须阻断；中/长仍需人工检查语义重复和过度推进。

跨题材 `romance` 短样本 `data/qwen_chapter_benchmark_romance_short_v2.json` 为 `review_required`（1/3 场景、1461/1200 字符、overall 82、18,558 tokens、约 104.0 秒），长度/重复门通过但两场缺少状态变化证据；无 Provider/解析错误、无权威写入、无人工评分。该结果是稳定性证据，不是质量接受。

言情状态证据校准后，`data/qwen_chapter_benchmark_romance_short_v3.json` 为机器 `pass`（3/3 场景、1581/1200 字符、overall 85、9469 tokens、约 63.7 秒），`data/qwen_chapter_benchmark_romance_medium_v1.json` 也为机器 `pass`（3/3 场景、2769/2400 字符、overall 84、27,190 tokens、约 157.0 秒）；两者长度/重复门均通过且无权威写入。这是契约和跨长度机器证据，不是人工质量接受，言情长篇与人工盲评仍待完成。

已从短篇报告导出 `data/qwen_chapter_benchmark_romance_short_v3_blind.json` 作为人工评分输入；盲评包不含模型、机器分数、委员会、token 或 provider 信息。人工评分合并仍是离线实验步骤，不会接受正文或投影 Story State。

---

## 5. 当前自动化验证

Book Brief 业务源码改动之前，同一发布后增强源码快照最近一次完整验证结果：

```text
Backend focused tests: 66 passed
Backend full regression: 595/595 passed in 132.196s
Frontend tests: 49/49 passed
Frontend production image build: passed
docker-compose config --quiet: passed
git diff --check: exit 0
```

R0 文档收口时的旧计数保留在历史记录中；当前会话再次确认 Backend full regression 709/709、Frontend 52/52、Python compileall、bundle 校验（677147 bytes）、Compose config、Backend 健康、Recovery GET/POST OpenAPI 路由和 `git diff --check`。Book Brief 改动后通过内存契约；当前 Blueprint workspace、全书 compilation、Global Director、Arc/Chapter batches、validator、Arc/Chapter 历史编辑/恢复及可恢复完整统一接受源码实际通过 31/31 内存 SQLite service/API tests，完整审核 UI通过 Frontend 44/44 和 App/BlueprintStudio SFC parse/script/template compile。Sprint 11D 的 Story State schema/storage/service/API/Grounding/migration 聚焦测试实际通过 17/17，full-book acceptance 到 StoryStatePlan 持久化/幂等专项测试通过 1/1。宿主 Python 仍缺少 `pytest`、`loguru` 和锁定运行依赖 `httpx`/`faiss`，宿主 Vite fresh build 仍受 Node 子进程 `spawn EPERM` 限制。

本轮 R6 Arc Review、Recovery Assessment 与受控恢复动作，以及 R7 Book Review finding ledger、Book Edition/Edition Export、书级修订分支、按需执行计划、修订 Workflow 入队/状态可见性、接受后 action ledger 和专用连续性复查报告纵切在 Compose backend 容器中实际验证：Backend full regression、Book Review 聚焦、Schema migration、Frontend 和 bundle 的最终数字见下方最新验证记录。接受后多章投影/replay 动作已补逐章成功、失败和阻断结果，单章异常不会丢失已完成章节的审计摘要；动作整体仍 fail-closed。随后又补入跨请求逐章 checkpoint：动作先写入 `processing`，每章完成后更新同一 attempt；失败/中断后使用新的 `retry:N` 幂等键只续跑未完成章节，已完成/no-change/not-required 章节不重复执行。checkpoint 带隐藏 accepted-source 指纹，Book Review 仅因投影状态变化产生新 digest 时仍可安全继承进度，章节 ID/revision/hash 变化则拒绝继承。接受后动作另有 15 分钟 processing 租约：活动租约拒绝并发 retry，过期租约追加 `action_lease_expired` blocker 后安全接管；单动作与批量动作每次持久化 checkpoint 时都会刷新隐藏租约心跳，并发门禁以心跳优先、旧记录以 `created_at` 兼容回退。心跳不进入 API `result`，也不需要数据库迁移。新增只读动作编排计划，并在其上增加显式计划确认的有限批量执行：请求绑定 assessment digest、plan digest、排序后的动作白名单和 `confirm_plan=true`；每一步重新读取计划并复用单动作 gate，失败/处理中即停止，嵌套 action ledger 与已完成步骤保留。Schema v7 又新增书级修订专用授权记录：授权仅绑定当前 novel/branch、assessment digest、plan digest、有序动作白名单、revision 与最长 24 小时 expiry；可查询、幂等创建、乐观撤销，并在授权批量执行的每一步前复核。授权证据写入 batch ledger，撤销/过期/范围漂移 fail closed，且固定 `authorizes_manuscript_acceptance=false`。Book Edition 进一步支持最大 5 MB 的 PNG/JPEG 封面：冻结 bytes 仅保存在私有 payload，API 只返回描述符；含封面的 Edition 使用 v2 seal，ZIP/DOCX/EPUB 返回前统一校验描述符、bytes、hash 和 seal，并分别交付原图、DrawingML 图片关系和 EPUB cover-image。宿主 Vite fresh build 仍受 Node `spawn EPERM` 限制。Book Edition、finding handling、revision branch action 和 continuity report 均不自动接受 Manuscript 或修改规划；只有 accepted revision 才能进入事实投影和 Story State replay。

---

本次 R7 书级修订专用授权纵切后的最终复核：

```text
Backend full regression: 779/779 passed in Docker (304.046s)
Book Review focused: 32/32 passed
Book Revision Worker focused: 10/10 passed
Book Edition focused: 15/15 passed
Schema migration focused: 11/11 passed
Release engineering focused: 15/15 passed
Frontend tests: 76/76 passed
Vue bundle verification: passed (810053 bytes)
Python compileall: passed
docker-compose config --quiet: passed
docker-compose worker merge config: passed
git diff --check: exit 0
```

## 6. 当前未完成的目标能力

Worker identity note: `NOVELFORGE_BOOK_REVISION_COORDINATOR_WORKER_ID` can assign a unique node/process identity. It is carried only in internal idempotency keys, private lease tokens, and worker logs; SQLite compare-and-swap remains the cross-node ownership gate.

按 Roadmap 2.1，以下仍未完成：

- Book Brief 独立不可变历史；Blueprint coverage 已有 embedding advisory，但尚无独立 LLM Critic advisory。
- 全书 Blueprint 的 POV 分布、承诺承载和伏笔/人物弧覆盖报告仍需随 R3 Story State 注册表深化；全包生成、逐项审核、恢复和统一接受已完成。
- 随写作状态持续更新的 Global Story Director，以及 Arc Director、Chapter Director；当前只有生成全书候选前的 Global Director 初始 contract。
- Scene Engine 的 Chapter/Scene contract、validator、分场景重试和 checkpoint 已完成首个纵切；仍需把富 Story State proposal 与真实 Qwen 评审证据做更深汇合，并补 checkpoint 前端可视化。
- Review JSON 已能提议并在 accepted 正文投影时验证富 Dynamic CharacterState 和有方向 RelationshipState；schema、幅度门、ledger 与 replay 已完成，模型输出的完整依赖环境回归待补。
- Foreshadow Registry 和 Narrative Question Registry 的 occurred-state transition 已支持结构化 proposal、ID/窗口/状态机校验；planned registry、窗口、状态机和到期报告已完成。
- Director 驱动、可根据已写内容调整的 Narrative Rhythm Controller；当前只有确定性初始节奏规格。
- 覆盖人物心理、关系、资源、伤势、伏笔、问题栈与 Arc 进度的完整 ChapterStateDelta；accepted-only world/knowledge adapter 和可重放 Novel State Snapshot 已完成。
- 七维 Continuity、Character、Plot、Emotion、Pacing、Prose、Originality Critics，以及 Quality Judge/Quality Vector/targeted rewrite 已接入；仍需真实 Qwen 人工校准和跨题材稳定性证据。
- Planner/Writer/Critic/Judge 独立模型路由。
- 作者一次授权后的生产生命周期、动态授权撤销/更新已完成首个纵切；Arc Review、Orchestration Recovery Assessment 与受控恢复动作首个纵切已完成，真实 Qwen 长章节校准和完整无人值守生命周期仍待补。
- Arc Review 通过 `GET /api/v1/novels/{novel_id}/arcs/{arc_id}/review` 汇总当前 Arc/Chapter Plan stale、accepted Manuscript 覆盖、实际/目标字数、Workflow Committee 质量证据、Critic failures 和 Story State due/overdue；只读、accepted-only、支持 `expected_arc_revision` 乐观门禁，输出 `pass`/`review_required`/`not_ready` 与 path 级 findings。
- Orchestration Recovery Assessment 通过 `GET /api/v1/novels/{novel_id}/orchestrations/{orchestration_id}/recovery` 汇总当前章节、Workflow/Committee 证据、规划绑定、前置 accepted checkpoint、候选接受状态、Arc Review 状态和受影响后续章节；支持 `expected_revision` 乐观门禁，输出 fail-closed 恢复状态、建议动作、阻断原因和可复用 checkpoint。该接口只读，不 enqueue、retry、accept 或修改任何权威状态。
- 受控恢复动作通过同路径 `POST` 提供，但必须先通过同一 `expected_revision` 的评估；仅允许评估明确授权的 `retry`、`advance`、`resume`，候选接受、刷新规划和 Arc Review 继续由各自领域接口完成，任何不安全动作均返回 409。成功动作追加 `orchestration_recovery_action` 事件，记录评估 revision、状态、建议动作、受影响章节和可复用 checkpoint。
- 书级编辑修订分支与下游影响分析已完成首个纵切：分支冻结 Book Review snapshot、Project revision、accepted Manuscript revision/hash 和规划 revisions，确定性计算直接章节、下游章节、连续性复查、事实投影复查、Story State replay 起点、受影响 Arc 和 planning refresh 标志；创建幂等、快照/Project revision 门禁、GET 列表/详情和前端 finding 选择均已接入。执行计划按分支展开时读取，ready task 可通过专用接口复用既有异步 Workflow；Workflow 列表只暴露受限的生成目标/branch/task 绑定，前端显示最新运行状态并复用显式 Manuscript import。Grounding 与 import 都回查真实 branch/task、规划 revisions 与 accepted source hash。分支和 Workflow candidate 均不直接改写正文或权威状态，仍需显式 accept。基础可配置冻结版式已完成，复杂模板、页眉页脚与高级分页控制仍待补。
- R7 首个书级审核纵切已接入 `GET /api/v1/novels/{novel_id}/book-review`：只读汇总当前 Novel Plan/Story Arc/Chapter Plan、accepted Manuscript、Workflow/Committee 质量证据、字数偏差、跨章精确重复、stale、Story State 义务和稳定 `snapshot_token`；未接受候选不计入，来源 revision 不匹配和缺章会 fail closed。
- R7 Book Edition 首个冻结纵切已接入 `POST/GET /api/v1/novels/{novel_id}/editions`：仅允许 `Book Review.status == pass` 的 accepted-only 快照，冻结规划/正文 revision、正文 hash、Workflow 来源和审核报告；相同 snapshot 幂等，Project revision 竞态返回 409，Edition 为 append-only 且不回写任何权威故事状态。
- R7 Edition-bound 导出已接入：ZIP 使用 `GET /api/v1/novels/{novel_id}/editions/{edition_id}/export`，DOCX/EPUB 使用同路径追加 `/docx` 或 `/epub`；三种格式只读取冻结 Edition payload，校验章节坐标、chapter_count、正文 hash、冻结 Book Review 坐标和新 Edition 的隐藏全载荷 seal，DOCX/EPUB 包内保存 Edition manifest，ZIP 另提供阅读 Markdown、章节 Markdown 和原始正文 `.txt` 对账文件。旧 Edition 没有 seal 时兼容回退到 Book Review 坐标对账；删除章节、损坏 JSON 或 seal 不匹配均在返回任何文件前 fail closed，API 不泄漏底层损坏内容。冻结出版元数据映射到 `book.json`、DOCX core properties 和 EPUB package metadata，并生成确定性标题页/版权页：Markdown 包含副标题、作者与版权信息，DOCX 使用分页，EPUB 把 title/copyright XHTML 写入目录、manifest 和 spine；空元数据只生成标题页，不伪造版权内容。可选封面接收 PNG/JPEG、解码后最大 5 MB，API 仅返回 media type/extension/length/hash/alt text，私有 bytes 绑定 v2 seal；ZIP、DOCX、EPUB 分别内嵌原图、DrawingML 和 cover-image，任何封面载荷或 seal 损坏都拒绝导出。现在支持可配置冻结版式（A4/A5/Letter、字体/字号、边距、行距、首行缩进、对齐、章节换页和可选目录页），显式版式绑定 v3 payload seal；复杂模板、页眉页脚与高级分页控制仍待补。重复导出确定性一致，并提供 Edition ID/编号响应头。24 章、约 70 万字符的大型样本已完成 ZIP/DOCX/EPUB 交叉验证。旧 `/novels/{novel_id}/export` 保持兼容，不宣称使用冻结 Edition。
- R7 finding 人工处理纵切已接入：稳定 `finding_id` 绑定 Book Review snapshot、code、path 和 evidence digest；GET Book Review 保持只读，只有显式 PATCH 才写入独立 handling ledger 和追加事件。状态支持 `open`、`acknowledged`、`resolved`、`wont_fix`，使用乐观 revision；快照变化后旧记录标记 stale，任何人工状态都不会改变机器 status 或绕过 Edition 门禁。
- R7 Book Revision Branch 首个纵切已接入：`POST /api/v1/novels/{novel_id}/book-review/revision-branches` 创建 candidate-only、append-only 分支；execution plan 按需读取，`.../tasks/{task_id}/enqueue` 只把 ready task 放入现有 Workflow 队列。冻结 accepted 正文作为 Writer 修订基线，并在执行计划、Worker Grounding、Manuscript import 三处 fail closed 校验来源。前端已关联最新 Workflow 并提供显式 import，但不会自动 import、accept 或投影。
- Schema v8 书级修订跨请求协调器已接入：启动时冻结专用授权、assessment/plan digest、accepted-source 指纹和有序动作白名单；列表/详情/创建与 `/advance` 每次最多推进一个动作，持久化 revision、attempt、lease、checkpoint 和 blocker，支持浏览器刷新/请求中断后恢复。长耗时嵌套动作期间由请求内异步 heartbeat 持久化续租，心跳丢失在最终 compare-and-swap 处 fail closed。新增 opt-in `book-revision-worker` Compose profile，按更新时间公平调度 ready/可恢复协调器，每个协调器每轮最多一步，活动 waiting/running lease 跳过，过期 lease 通过同一授权/来源/乐观锁门禁恢复；Worker 在 novels schema 未 current 时不初始化 branch storage。授权撤销、过期、来源或范围漂移、并发 lease 和乐观 revision 冲突均 fail closed；协调器不 enqueue、import 或 accept Manuscript。
- 正文审核现在明确区分 accepted 与 pending candidate：Manuscript chapter 列表/详情只读计算并暴露最新候选的 `latest_source_workflow_run_id`，正文页显示书级修订分支或普通章节 Workflow 来源，并提供候选相对 accepted 基线的首处变化和有限片段预览。书级修订分支另有只读 post-acceptance assessment，比较冻结来源与当前 accepted revision/hash，识别候选待接受、分支候选已接受及分支外改动，读取 Fact Projection/Story State outbox 状态，列出连续性复查、事实投影复查和 Story State replay 范围，并给出带 `assessment_digest` 的 fail-closed 推荐动作；评估本身不 enqueue、accept、reproject、replay 或写权威状态。新增专用只读连续性报告 `.../post-acceptance-assessment/continuity-recheck`，按分支受影响章节筛选当前 Book Review findings，生成稳定 `report_digest`，并在前端分支面板展示检查范围、问题数和重试入口。`.../post-acceptance-assessment/actions` 显式动作 API 与 append-only action ledger 支持 `refresh_book_review`、`retry_fact_projection`、`retry_story_state_projection`、`run_continuity_recheck`、`replay_story_state`；均要求当前 digest 和幂等键，过期评估返回 409，失败动作保留 blocker/审计证据，只有 accepted revision 才允许投影或重放。前端现可直接执行当前评估推荐动作，按稳定幂等键记录并在刷新后恢复最近 20 条动作审计；投影/复查结果按多章完成与失败数量汇总，失败/中断后按确定性 `retry:N` 新 attempt 续跑未完成章节，processing 记录可恢复，仍不自动接受 Manuscript 或绕过任何门禁。
- 接受候选后的全书编排推进已收紧：书级修订候选不会推进普通全书任务；普通全书任务只有在当前 step 的 `manuscript_chapter_id`、`candidate_revision` 和 `workflow_run_id` 与刚接受候选全部精确匹配时才会推进，避免并行运行或旧候选被误消费。
- 多题材长篇质量基准和人工盲评。

这些是当前产品主线；插件市场扩展、社交功能和无关 Provider 扩展不是近期优先级。

---

## 7. 不变的安全与领域边界

1. 未接受候选不得污染正式 Plan、Manuscript、Memory、FAISS 或 Temporal Graph。
2. Director、Critic、Judge 和 LLM State Delta 不得直接写 Canon。
3. 正式状态变化必须绑定来源 revision、正文证据、知识范围和章节有效性。
4. 自动成书不得通过降低阈值、忽略 stale 或删除失败记录继续。
5. 现有数据库和验收数据不得为了测试通过而删除。
6. 规划、正文和状态 revision 必须可恢复、可审计、可重放。

---

## 8. 当前下一步

```text
R0 当前基线收口
  -> R1 Book Brief 与大纲包候选
  -> R2 全书蓝图编译器
  -> R3 Dynamic Story State
  -> R4 Director Chain + Scene Engine
  -> R5 Critic Committee + Quality Judge
  -> R6 Autonomous Book Orchestrator
  -> R7 Book Edition / Reader Export
  -> R8 长篇质量基准与发布
```

R0 已收口。R1/R2 功能闭环已完成。R3-R5 的 accepted-only Story State、Scene Engine 和专项质量委员会已接入；R6 授权、Arc Review 与恢复纵切已接入；R7 Book Review、finding ledger、Edition 与三格式导出、修订分支、按需执行计划、ready task Workflow 入队、显式接受后受控动作链和书级修订专用授权 scope 首个纵切已接入。多章动作已具备逐章结果审计、跨请求 checkpoint、显式 retry 断点续跑、checkpoint 租约续期、有限批量执行和精确授权审计；大型/损坏 Edition 导出验证、基础标题页/版权页、冻结封面二进制和可配置冻结版式已完成。schema v8 授权驱动的跨请求自动协调器已接入，单步长动作具备请求内 lease heartbeat，opt-in 独立 worker 调度首个纵切已接入；复杂出版模板、规模压测与人工质量校准仍是下一步。现有章节 Orchestrator 授权仍只覆盖绑定 Chapter Workflow 的候选自动接受，不能挪作书级动作授权。
