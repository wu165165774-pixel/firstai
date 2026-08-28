# Sprint 11B — Book Brief 与大纲包候选

## 状态

```text
阶段：Roadmap 2.1 R1
状态：功能实现完成，完整环境验收待补；尚未提交或发布
发布基线：v1.0.0
当前 HEAD：5c452db + 本地未提交增强
```

Sprint 11B 把作者的“故事设想 + 目标字数”从自由文本 Prompt 提升为可校验、可追踪来源 revision 的 Book Brief，并在此基础上构建 Story Bible + Novel Plan 聚合 Blueprint candidate。功能范围现已完成 Book Brief、含读者/POV/章节字数/结局方向的 Quick Create、Blueprint candidate workspace、可恢复聚合接受、结构化审核、候选修订、确定性的要求意图/极性 coverage v2、不可变候选历史、逐字段差异、恢复与接受影响分析，以及不改变硬门的 embedding 同义证据 advisory。由于当前环境仍无法执行完整 Backend/Docker/Vite 构建门禁，本 Sprint 只能描述为“功能实现完成、完整验收待补”，不能描述为已发布。

---

## 1. 目标

- 作者只填写故事设想和目标字数，也能进入大纲候选生成。
- 类型、读者、语气、POV、章节字数、风格、内容约束和结局约束均有结构字段。
- 每次候选生成冻结精确 `project_revision`；Brief 变化后旧候选必须显示 stale。
- Story Bible 与 Novel Plan 候选在一个 Blueprint read model 中审核。
- 接受前不更新 Story Bible、Novel Plan、Story Arc 或 Chapter Plan。
- 每项作者硬约束都有候选覆盖证据，或返回明确冲突。

---

## 2. Book Brief 领域边界

Book Brief 不是第六个规划权威实体。它是 Novel Project 上的强类型作者意图视图：

| Book Brief 字段 | 权威来源 |
| --- | --- |
| 标题、类型、故事设想、语言、目标字数 | `novel_projects` 对应列 |
| 风格要求 | `novel_projects.style_guide_json` |
| 内容约束 | `novel_projects.constraints_json` |
| 读者、语气、POV、章节字数偏好、结局约束、补充要求 | `novel_projects.metadata_json.book_brief` |

这样可以继续使用现有 Project revision、乐观并发和下游 stale 计算，不创建一份会与 Novel Project 漂移的重复事实。

当前“revisioned”准确表示：

- 更新必须提交 `expected_project_revision`。
- 成功更新只增加一次 Project revision。
- Novel Plan、Story Arc、Chapter Plan 按既有来源 revision 规则变 stale。
- 后续 Blueprint generation run 冻结该 revision 作为候选来源。

当前不声称 Book Brief 已有独立不可变历史列表。若后续产品需要逐版恢复作者输入，应通过 ADR 决定增加 Project revision snapshot，而不是悄悄把 metadata 当历史表。

---

## 3. 已实现接口

```text
GET   /api/v1/novels/{novel_id}/book-brief
PATCH /api/v1/novels/{novel_id}/book-brief
```

读取结果包括：

- 当前 `project_revision`。
- 完整结构化 Book Brief。
- `is_ready_for_outline`。
- 阻断字段 `blocking_fields`。
- 建议补充字段 `advisory_fields`。
- 有章节字数偏好时的 `estimated_chapter_count`。

更新行为：

- 严格拒绝未知字段、显式 `null` 和无变更请求。
- 字符串列表去空、按 NFKC/casefold 去重。
- 合并 `metadata.book_brief`，保留其他 metadata 及未知的前向兼容字段。
- stale Project revision 返回 HTTP 409。
- 不修改 Story Bible、Novel Plan 内容或它们的 revision。

当前最低生成就绪条件只有非空 `premise` 和正数 `target_word_count`。类型、读者、语气、POV、章节字数和结局方向是建议项，避免把“只给设想与字数即可生成”变成隐藏的必填表单。

Quick Create 已调用该接口：

- “小说特色”从必填改为可选，最低输入恢复为故事设想和目标字数。
- 项目创建后先读取并 PATCH 当前 Book Brief，再建立可恢复 Blueprint Run。
- 文风拆分为 `tones`，特色拆分为 `additional_requirements`。
- Quick Create 不再提前接受 Story Bible；它转到“大纲审核”，由 Blueprint Run 统一生成和接受两份候选。
- Blueprint generation 读取冻结 Book Brief 和更新后的 Project revision；作者 instruction 只是补充模型指令，不再是作者要求的唯一存储位置。

---

## 4. Blueprint candidate workspace

已新增候选工作区，而不是直接持久化正式规划：

```text
Book Brief @ project_revision
  -> Blueprint generation run
  -> Story Bible candidate
  -> Novel Plan candidate
  -> requirement coverage / conflict report
  -> aggregate Blueprint candidate
  -> author edit / retry / cancel
  -> 可恢复聚合接受边界
```

每个 Run 冻结：

- `novel_id`、`user_id`。
- `source_project_revision`。
- 生成时的 Provider、Model、推理/采样设置；底层结果继续保存 Prompt provenance。
- Story Bible candidate 与 Novel Plan candidate 的内部来源关系。

### 4.1 API 与状态机

```text
POST /api/v1/novels/{novel_id}/blueprints/runs
GET  /api/v1/novels/{novel_id}/blueprints/runs
GET  /api/v1/novels/{novel_id}/blueprints/runs/{run_id}
PATCH /api/v1/novels/{novel_id}/blueprints/runs/{run_id}/candidate
POST  /api/v1/novels/{novel_id}/blueprints/runs/{run_id}/revalidate
POST /api/v1/novels/{novel_id}/blueprints/runs/{run_id}/resume
POST /api/v1/novels/{novel_id}/blueprints/runs/{run_id}/accept
POST /api/v1/novels/{novel_id}/blueprints/runs/{run_id}/cancel
```

```text
pending_story_bible
  -> generating_story_bible
  -> pending_novel_plan
  -> generating_novel_plan
  -> ready
  -> accepting_story_bible
  -> pending_novel_plan_acceptance
  -> accepting_novel_plan
  -> accepted
```

- 每次 `resume` 只执行一个 LLM 阶段，避免一个请求同时承担两次长生成。
- 阶段开始时使用 operation lease 和 optimistic revision 抢占；重复执行不会并发覆盖。
- 生成失败回到对应 pending 状态并保留错误/事件，可按新 revision 重试。
- Story Bible candidate 完成后先持久化；Backend 重启后可从 Novel Plan 阶段继续。
- Novel Plan Planner 可显式读取未接受的 Story Bible candidate 临时上下文，但普通 Planner API 不开放该覆盖参数。
- Run 创建支持 `Idempotency-Key`，重复键只有在用户、小说、请求、Brief 和来源 revision 全部一致时才去重。
- user/novel 不匹配按隔离边界拒绝，不返回其他用户的 Run。

### 4.2 持久化边界

- workspace 使用独立 `blueprint_runs.db`，默认位于 `/app/data`。
- 它是可丢弃、可重生成的候选状态，不加入 `novels.db` 或 `workflow_runs.db` 的 schema v1 权威合同。
- `workspace_persisted=true` 只表示候选进度可跨进程重启读取。
- `authoritative_persisted` 表示聚合接受是否已经写入至少一项正式规划；`acceptance_complete` 只在 Story Bible 与 Novel Plan 都接受后为真。
- 当前正式备份权威清单不包含该候选数据库；这不影响已接受领域数据，但恢复整机备份后未完成候选可能需要重生成。

### 4.3 来源与覆盖报告

- 读取 Run 时实时比较 Project、Story Bible、Novel Plan revision，返回 `is_stale` 和精确 `stale_reasons`。
- stale Run 可查看，但不得继续生成。
- coverage 为每条 `constraints` 和 `additional_requirements` 分配稳定 `REQ-NNN`，并记录 validator version、意图、对象、证据方法、路径、片段和关联要求。
- `intent_polarity_v2` 确定性解析“禁止/不得/避免”和“必须/需要/至少”等中英文意图，抽取约束对象，并区分候选中的肯定、前置否定、后置否定和否定反转表达。
- 同一对象同时存在 require/forbid 时，两条要求都明确标为 `cross_requirement` conflict；候选肯定出现禁用对象或否定必须对象时也标为 conflict，并硬阻断接受。
- metadata 不参与证据检索，避免模型把作者要求复制到 provenance 后伪造覆盖。找不到确定性短语、只有同义改写或仅凭“未出现”时仍为 `unresolved`，不会让 LLM 自评越过硬约束。
- 老的 `exact_text_v1` 报告可读取但不能直接接受；作者必须调用显式 revalidate，成功后增加 Run revision 并写审计事件。

设计与自动化测试覆盖以下契约：

- 生成、重试和取消不会更新五层权威规划。
- Brief 更新后旧候选 stale，不能继续生成。
- Novel Plan candidate 使用同一 Run 中的未接受 Story Bible candidate，而不要求先写正式 Story Bible。
- 重启后长任务状态可恢复，重复请求不产生重复运行。
- 每项 `constraints` 与 `additional_requirements` 都有 `covered`、`conflict` 或 `unresolved` 结果及候选证据路径。

### 4.4 可恢复聚合接受

- 一个 `accept` 请求按 Story Bible -> Novel Plan 顺序执行，通过现有两个领域接受服务写入，不直接操作权威表。
- Story Bible 接受后重新读取正式 revisions，再用新的 Bible revision 构造 Novel Plan 接受请求，解决候选生成来源不能直接复用的问题。
- Story Bible 接受后先通过既有实体对齐服务注册人物/地点；Novel Plan 中基于候选名称的临时人物引用会确定性替换为正式 `entity_id`，无法唯一对齐时 fail-closed，不写 Novel Plan。
- 两个正式实体的 metadata 都写入 Blueprint Run、阶段与候选 SHA-256 标记；若权威写入成功但 workspace checkpoint 失败，重试会先核对 revision、完整候选内容和标记，再补记状态，不会重复写入。
- 接受也使用 operation lease、optimistic revision 和事件；活动租约阻断并发重复接受。
- `conflict` 要求会硬阻断；存在 `unresolved` 时调用者必须提交 `confirm_unresolved_requirements=true`，避免把确定性检查尚未证明的约束静默当成已满足。
- 接受开始后不允许取消，因为 Story Bible 可能已经成为正式 revision；失败 Run 保留在可恢复状态。

### 4.5 结构化作者审核 UI

- 主导航新增“大纲审核”，按 Run 列出状态、revision、stale 与更新时间，并支持刷新和恢复历史 Run。
- 一个操作可顺序调用两个 `resume` 阶段生成完整候选，也可以逐阶段推进；页面轮询显示断线后仍在执行的 operation。
- Story Bible 以世界、角色、地点、规则、时间线卡片展示；Novel Plan 以核心摘要、主线节拍、人物弧和分卷结构展示。
- coverage 按 `REQ-NNN` 展示 covered/conflict/unresolved、意图、对象、校验方法、证据片段和关联冲突；有 unresolved 时必须勾选人工确认，旧 validator 则必须先重新校验。
- 侧栏展示冻结 Book Brief、三类来源 revision、正式写入状态和完整 Run event audit trail；高级用户仍可展开 JSON。
- Quick Create 保存 Book Brief 后创建带幂等键的 Blueprint Run，并直接进入统一审核，不再先写正式 Story Bible。

### 4.6 候选修订与重新校验

- 只允许在 `pending_novel_plan` 或 `ready`、来源 fresh、尚未开始正式接受时编辑；更新必须携带 Run `expected_revision`。
- PATCH 接受 Story Bible、Novel Plan 任一或两者的完整结构候选；Pydantic 严格拒绝未知字段、缺失核心结构和字段越界。
- 保存前确定性检查 Story Bible 人物名称/别名是否唯一，以及 Novel Plan 人物弧和主线节拍引用能否解析；失败返回 422，workspace revision 与候选保持不变。
- 完整候选保存后重新计算 requirement coverage；Story Bible 在 Novel Plan 生成前被编辑时，后续 Planner 读取保存后的候选，而不是原始模型输出。
- 每次成功编辑只增加一次 Run revision，生成结果 metadata 记录编辑次数，event trail 记录目标、可选修订说明和 coverage 计数；接受前仍不写正式规划。
- UI 提供世界、主题、角色、地点、规则、全书核心方向、主线节拍、人物弧和分卷的结构化表单，可增删核心列表项；未显示的高级字段通过深拷贝保持不变。
- Run revision 继续只承担操作级乐观并发；候选内容使用独立的 Candidate revision，不再混用两类版本语义。

### 4.7 不可变候选历史、差异与恢复

- `blueprint_candidate_revisions` 位于独立候选 workspace，按 `(run_id, candidate_revision)` append-only 保存 Story Bible generation result、可选 Novel Plan result、coverage、摘要和 SHA-256；它不是正式规划权威表。
- Story Bible 生成、Novel Plan 生成、作者编辑、coverage revalidate 和历史恢复都会建立候选 revision；generation lease、acceptance lease 等纯操作状态只增加 Run revision，不制造内容版本。
- 旧 workspace 首次打开时只在候选库内补一份 `legacy_baseline`，不修改 Story Bible、Novel Plan、Story Arc 或 Chapter Plan。
- 列表/详情/diff API 绑定 novel、run 和 user；diff 输出确定性的字段路径、add/remove/replace、前后值以及 Story Bible、Novel Plan、coverage 和下游 Arc/Chapter 影响分类。
- 恢复不会移动指针或覆盖旧行，而是从历史快照创建下一 Candidate revision；恢复半成品会安全回到 `pending_novel_plan`，恢复完整候选保持 `ready`。
- 恢复继续受 fresh source、Run optimistic revision、未开始正式接受和跨候选人物引用校验约束；测试证明恢复前后五层正式规划 revision 不变。
- 接受影响 API 对比当前正式 Story Bible / Novel Plan 与候选，列出字段变化量、现有 Arc/Chapter 数量、预计 stale 影响、coverage 硬门和 unresolved 人工确认要求。
- UI 区分 `Run rN` 与 `Candidate vN`，可选择历史版查看最多 500 项服务端差异、影响标签和接受影响，再将历史版恢复为新版本。

### 4.8 Quick Create 完整 Book Brief 输入

- 保持故事设想和目标字数为最低输入，项目名称、类型、文风和特色仍可选。
- 新增目标读者、POV 策略、单章目标字数与结局方向/约束，并随同一次 optimistic Book Brief PATCH 保存。
- 这些字段同时进入 Blueprint 冻结 Book Brief 和 generation instruction；审核侧栏显示读者、POV、单章字数和结局约束，避免入口已填写但审核时不可见。
- 单章目标字数在客户端先做整数与 `0..100000` 边界校验，服务端继续以 Book Brief schema 为最终门禁。

### 4.9 非阻断语义证据 advisory

- `POST .../candidate/coverage-advisory` 只分析当前 v2 coverage 中的 `unresolved` 项，默认使用 `qwen3-embedding:0.6b` 对作者要求与去除 metadata 的候选文本做 cosine 相似度排序。
- 报告固定声明 `advisory_only=true` 和 `hard_gate_unchanged=true`；可能相关的证据只显示路径、片段和相似度，不改变 coverage、不增加 Run/Candidate revision，也不写正式规划。
- Embedding 不负责判断否定、禁止或必须等极性；即使达到阈值也只标为 `possible_match`，仍需作者人工确认。服务不可用时返回 `available=false`，确定性接受门禁保持正常。
- advisory 计算期间若 Run revision 变化则返回冲突，避免把旧候选的相似证据展示成当前结果。

### 4.10 Candidate workspace 生命周期决策

- 当前默认不自动删除 Blueprint Run、事件或 Candidate revisions，避免后台清理破坏作者恢复能力。
- `blueprint_runs.db` 仍明确是可重建的非权威候选工作区，不加入五个正式权威数据库，也不进入 accepted novel export。
- 需要迁移机器时可由操作者额外复制该 SQLite 文件，但正式灾备恢复不依赖它；未来若增加清理，必须是显式、可预览、只处理已接受/取消且超过保留期的 Run，不能为了测试或节省空间静默删除。

---

## 5. 当前验证

```text
Python compileall (app + tests): PASS
Book Brief service contract (in-memory SQLite): PASS
Book Brief OpenAPI GET/PATCH contract: PASS
Book Brief API handler / validation contract: PASS
Blueprint workspace/service/API contract: 24/24 PASS (in-memory SQLite mode)
Frontend tests: 42/42 PASS
BlueprintStudio SFC parse/script/template compile: PASS
Existing Vue bundle verification: PASS (539953 bytes)
Backend full unittest discovery: BLOCKED (missing host dependencies and temporary-directory permissions)
Fresh Vite build: BLOCKED (`esbuild` child process `spawn EPERM`)
git diff --check: PASS
```

新增自动化测试覆盖：

- Project -> Book Brief 强类型读取。
- 原子更新与 Project revision 增长。
- 字段去重和章节数估算。
- metadata 非破坏性合并。
- Story Bible revision 不变、Novel Plan 内容 revision 不变且 stale。
- 过期 revision 冲突。
- API 成功、409、422 与 OpenAPI 路由。
- Blueprint 两阶段 resume、失败重试、事件顺序和 operation revision。
- Run 幂等创建、用户隔离、取消和 stale 阻断。
- Story Bible candidate -> Novel Plan candidate 临时上下文传递。
- ready candidate 的 coverage 与接受前五层权威数据零变化。
- 聚合接受的 Story Bible -> Novel Plan revision 重绑定和正式 metadata 来源标记。
- 接受幂等、活动租约并发阻断、未解决要求显式确认和 API 409。
- 权威写入成功但 workspace checkpoint 失败后的无重复写入恢复。
- 旧 workspace schema 的接受字段升级，以及 ready 后来源变化的 fail-closed 拒绝。
- Story Bible 实体注册、Novel Plan 人物引用重绑定，以及无法对齐时的部分接受恢复状态。
- 候选修订的 optimistic revision、结构/跨候选人物引用校验、coverage 重算、事件审计和正式数据零写入。
- Story Bible 修订后继续生成 Novel Plan 时使用保存后的候选上下文。
- coverage v2 的 forbid/require/preference 意图、前后置否定、否定反转、证据片段、候选冲突和 Book Brief 同对象冲突。
- 旧 `exact_text_v1` 报告接受阻断、显式 revalidate、revision 增长和审计事件。
- Candidate revision 与 Run revision 分离、生成/编辑/revalidate 快照、旧 workspace baseline 迁移、版本详情与逐字段 diff。
- 完整/半成品历史恢复为新 revision、恢复后的 Planner 再生成、影响分类、正式规划零写入和 restore optimistic revision。
- 接受影响中的正式字段变化、现有 Arc/Chapter 数量、stale 预警、硬门与 unresolved 确认提示。
- embedding semantic advisory 的相似证据、只分析 unresolved、Run 并发稳定性，以及 coverage/正式规划零变化。
- Blueprint 前端 API 的创建、列表、详情、恢复、取消和聚合接受请求。
- 前端状态动作门禁、阶段呈现、coverage 标签与 optimistic revision payload。

当前 PATH 中的宿主 Python 缺少 `pytest`、`loguru` 和锁定运行依赖 `httpx`，系统临时目录也不允许 SQLite 写入；因此本轮用显式内存模式实际执行 Blueprint tests。默认测试路径仍使用真实临时文件并包含重新打开 storage 的恢复检查，但该磁盘恢复分支尚未在当前受限会话执行。Docker Engine 管道继续返回 Access denied。内存契约测试不能替代依赖完整环境中的 focused/full regression 和真实磁盘恢复测试。

---

## 6. 剩余工作

1. 在依赖完整环境中执行磁盘恢复测试、Planner focused tests、Backend full regression、Frontend build、Compose 和镜像门禁。

R1 功能实现已经满足进入 R2 全书蓝图编译器的代码前置条件，但在完整环境验收前仍不提交、不打 tag、不描述为发布完成。此 Sprint 不增加 Director、动态状态或自动接受正文。
