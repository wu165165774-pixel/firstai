# NovelForge Codex Handoff — Roadmap 2.1

## 2026-12-21 18:34 UTC：隔离10E重跑与长度反馈修复

- 第18章验证器修复后的来源提交 `81c939290de1d3316056ec6127dc31e9714ee3f3` 上，第一次完整10E在脚本的候选哈希步骤触发 Windows PowerShell 兼容错误。改为使用 `SHA256.Create().ComputeHash()` 与 `BitConverter`，并在宿主 PowerShell 实际校验已知字节摘要。兼容修复已本地提交为 `64a00c157a02a2a61a393e7fc59934f3bcfc373b`。
- 第二次完整隔离10E通过95项前端测试、全部后端回归和单项质量门实现的专项测试，但产品工作流的两次正文尝试都未达成接受。首稿3296字符且审读失败。第二稿审读为91分并清空审稿问题，但最终只有2680字符，工作流随后判为长度不足与停滞。两份运行数据库均保留，未导入接受正文，也没有登记验收PASS。
- `Format-WorkflowRetryBrief` 现把上一稿最终字符数和机器质量门原因显式送入下一次尝试，并要求在每次修订后仍满足长度下限，同时维持原有审读与章节结尾条件。PowerShell AST 解析、合成短稿反馈断言与隔离预检均通过。机器门禁原因以竖线分隔写入重试提示。正式旅程还未在此更新后的脚本提交上运行。
- 下一轮必须先提交该提示反馈修复，保持干净源码后重新完整执行隔离10E，并允许更多有界正文尝试。此轮新增失败记录仍为本地隔离证据，均不可移作正式证据。没有修改生产数据库、发布、打 tag 或推送。

## 2026-12-21 17:52 UTC：第18章确定性清理证据修复与R21重验

- `roadmap-check-book` 此前只在第18章拒绝成书记录。只读核对表明，拒绝项是一次空 provider/model 的 `deterministic_cross_chapter_cleanup`，不是文本模型步骤。正文记录、相邻章节、接受版本和 DeepSeek 审读均一致。
- 书级校验现在只允许带精确阶段标记的确定性跨章清理，要求它紧跟成功的 DeepSeek 全文修订，回放删除区间和字符数，并验证被删全文确实出现在同一冻结 Edition 的前章正文中。provider、模型、元数据、章节坐标、删除量或来源任一不符仍会拒绝。
- 回归结果：Roadmap、Edition、Workflow passage 和隔离修订相关测试 `119 passed, 193 subtests passed`；后端全量 `1,979 passed, 6 skipped, 122 warnings, 1,646 subtests passed`。`git diff --check`、Python语法编译、基础 Compose 与 Worker Compose 配置检查均通过。
- 只读重验《欠款之后》R21 通过，检查输入为 `data/r8_roadmap21_auto_realism_r21_20261221/r8_book/edition.json`，文件 SHA-256=`a6a73d86e1ce1d4d45e92c6252d469e6f1eac4353757490e9c8456c378e46ddc`。结果 `ok` / `book_only`，Edition `edition_21707b94029c48bbbcc5649ac06dd792`，20章、83,061字，整书机器均分83.75，最低章分80，20章自动接受均核验通过，190组章节比较无重复，线程5/5、伏笔18/18、问题1/1均闭合，故事状态20/20。`automation.verified=true`，无技术恢复记录。真人盲读继续按负责人决定豁免。
- 该检查通过后仍未完成 Roadmap 发布验收。`roadmap-go-no-go` 因正式清单尚不存在而拒绝。`rehearsal_20261221a` 的迁移、回滚、恢复记录仍为 `rehearsal_only=true` 且 `source_commit=null`，不可登记为正式证据。Hosted CI、Hosted Release 与最终清单仍待完成。
- 当前仅有本地验证器、回归测试和本交接记录改动，未提交、推送、打 tag 或发布；生产数据库和小说正文未修改。正式证据须继续遵循干净来源提交绑定流程，外部发布仍需项目负责人授权。

## 1. 当前基线

```text
已发布版本：v1.0.0
当前 HEAD：fa7e64a（checkpoint commit，未打 tag）
当前阶段：R7 Book Review + Book Edition + 书级修订专用授权 scope + 跨请求协调器（发布后增强，尚未发布）
当前 Roadmap：docs/AUTONOMOUS_NOVEL_ROADMAP.md
当前 Sprint：docs/sprints/Sprint11H.md（R7 Book Edition 冻结、书级修订分支与协调器）
```

`v1.0.0` 的本地 Go/No-Go、Hosted CI 和 Hosted Release 均已成功。此前发布后增强已由作者创建 checkpoint commit `4f7647b`；本轮 schema v8 协调器与之前的专用授权、Edition 封面增量尚未提交、尚未分配新版本，不得描述为已发布。

## 2. 当前产品目标

```text
作者输入故事设想 + 目标字数
  -> 完整全书蓝图候选
  -> 作者统一审核、编辑、接受
  -> Director / Scene / Writer / Critics / Judge
  -> validated ChapterStateDelta
  -> 监督写作或一次授权后的自动成书
  -> Book Edition / Reader Export
```

Roadmap 2.1 已由用户确认。实施顺序为 R0-R8，当前不得跳过 R0/R1 直接增加自由形式 Director Agent。

## 3. 当前发布后增强范围

- Quick Create：主题、特色、类型、文风、目标字数。
- Story Bible 结构化 candidate-only generation、显式接受和人物/地点实体对齐。
- Novel Plan / Story Arc / Chapter Plan 结构化输出有界重生成。
- Auto Planning Wizard：一个 Story Arc 和连续 Chapter Plan 范围。
- 规划完成后创建范围限定的 Novel Orchestration。
- Orchestrator 对 resumable Workflow 的安全同步和新 attempt 绑定。
- accepted prior Manuscript 结尾连续性 handoff。
- 按 Chapter Plan scene beats 分段写作、确定性 scene contract、正文 validator 和当前 scene 有界重试。
- 旧开场复写、跨章/章内重复、计划越界和长度填充检查。
- 临时 Provider 连接测试，密钥不持久化。
- 当前实现、Roadmap、Changelog 和 Sprint 11A 文档收口。
- Book Brief 强类型读模型、PATCH API、Project revision 并发、outline readiness 与非破坏性 metadata 合并。
- Quick Create 在 Story Bible generation 前保存 Book Brief；特色改为可选，最低输入为故事设想和目标字数。
- Blueprint candidate workspace：两阶段 resume、operation lease、幂等、stale、用户隔离、事件、coverage 和零权威写入。
- Planner 可由内部 Blueprint 服务显式注入未接受 Story Bible candidate 上下文；普通 Planner API 边界不变。
- Blueprint 聚合接受：顺序复用现有领域接受/实体对齐服务，重绑定 Bible revision 和 Novel Plan 人物 `entity_id`，以候选摘要恢复 checkpoint 失败，并阻断重复/并发写入。
- Blueprint 结构化审核 UI：Run 列表/恢复、阶段推进、Story Bible/Novel Plan 卡片、coverage 确认、事件审计与统一接受；Quick Create 已接入。
- Blueprint 候选修订：fresh/状态/revision 门禁、结构与跨候选人物引用校验、coverage 重算、编辑审计，以及可增删核心结构项的作者表单；接受前保持权威零写入。
- Blueprint coverage v2：确定性 forbid/require/preference 意图与对象抽取、前后置极性证据、Book Brief 同对象冲突、候选冲突硬门、证据片段，以及旧 v1 报告显式 revalidate。
- Blueprint Candidate revision：独立 append-only 快照、旧 workspace baseline 迁移、owner-scoped 历史/详情/逐字段 diff、完整或半成品恢复为新版本，以及正式接受影响分析；Run revision 继续只负责操作并发。
- Quick Create 已补读者、POV、单章字数和结局约束；coverage semantic advisory 使用 embedding 只为 unresolved 提供相似证据，固定不改变硬门或任何 revision。
- R2 `full_book_budget_v1` 已产生精确 Volume/Arc/Chapter 字数与坐标、八阶段路线和逐章 Narrative Rhythm；GET 可只读预览，POST 以独立 cN append-only 保存到候选工作区，绑定 Candidate vN 并在候选/来源变化后显式 stale。UI 可刷新恢复与重新编译，但仍不生成正式 Arc/Chapter。
- compilation 已内嵌 `global_story_director_v1` 初始控制契约，包含主线/冲突/悬念、高潮窗口、Plot milestone、人物弧里程碑、伏笔窗口和阶段情绪/节奏指令；它明确是 candidate-only 且 runtime progress 未初始化，跨字段坐标会 fail closed。
- 可恢复 Story Arc batch 已落地：内部 Planner 可成对读取 Blueprint Story Bible/Novel Plan candidates，固定卷/弧/章节范围；workspace 按坐标保留 append-only rN 尝试、operation lease、失败重试和 stale，UI 可分批推进。公开 Planner API 和正式 Story Arc 均未被绕过。
- 可恢复 Chapter batch 已落地：只有 ready Arc candidate 能解锁所属章节；确定性临时 candidate_arc_id、章节号、字数、阶段/节奏、至少两场和 start/end 状态变化均 fail closed。workspace 按章保留 rN/lease/retry/stale，正式 Chapter Plan 仍零写入。
- `full_book_blueprint_v1` 只读 validator 已落地：完整核对 stale、坐标覆盖、Arc/Chapter revision 绑定、字数、Stage/Rhythm、场景/状态变化、coverage 和零权威写入，并只在全包无硬错误时给出 `acceptance_allowed=true`。UI 显示可解释 issue。
- Arc/Chapter 坐标现有 append-only 历史、逐字段 diff、作者 JSON 编辑和 restore-as-new-revision；Arc 变化会显式使旧绑定 Chapter stale，UI 支持逐项审核与恢复。
- `/accept-full-book` 已复用五层领域服务完成可恢复统一接受：重绑定人物/地点/正式 Arc ID，逐实体保存 digest checkpoint，并在正式写入后 checkpoint 失败时对账恢复，5 Arc/40 Chapter 测试无重复且重复请求幂等。UI 只在全书硬门通过时开放该动作。
- Book Review + Book Edition 已接入：书级审核提供稳定 `snapshot_token`，只有 pass 且 accepted-only 的快照才能通过 `POST /api/v1/novels/{novel_id}/editions` 冻结；Edition 保存正文/hash、规划和 Story Arc revisions、Workflow 来源与审核报告，使用 Project revision 二次校验、同快照幂等，且不写回 Canon/Memory/Graph/Story State/Manuscript。
- Edition-bound ZIP 导出已接入 `GET /api/v1/novels/{novel_id}/editions/{edition_id}/export`：导出仅读取冻结 Edition payload，校验 hash/坐标/count，manifest 标记 `source=book_edition`，重复导出字节一致；同路径 `/docx` 与 `/epub` 已提供确定性标准库导出并携带 Edition manifest，文本出版元数据同步映射到 `book.json`、DOCX core properties 和 EPUB package metadata。新 Edition 在既有 review JSON 内保存隐藏全载荷 seal，三格式导出前统一校验；旧 Edition 回退到冻结 Book Review 坐标对账。24 章约 70 万字符、删除章节和损坏 JSON 回归已通过，损坏载荷不会交付文件。冻结出版元数据已进一步生成 Markdown/DOCX/EPUB 的确定性标题页与版权页，空元数据不伪造版权内容。可选 PNG/JPEG 封面解码后最大 5 MB，API 只返回描述符，私有 bytes 绑定 v2 seal，并分别内嵌到 ZIP、DOCX DrawingML 和 EPUB cover-image；载荷或 seal 损坏 fail closed。新增可配置冻结版式：A4/A5/Letter 页面、字体/字号、边距、行距、首行缩进、对齐、章节换页和可选目录页，显式版式绑定 v3 payload seal；复杂模板、页眉页脚与高级分页控制仍待补。旧 `/export` 仍是当前权威状态兼容导出。
- Book Review finding 人工处理状态已完成首个纵切：novels authority 内新增 finding ledger/event 表，稳定 ID 绑定 snapshot/code/path/evidence，GET/PATCH API 和前端状态控件已接入；GET Review 保持只读，处理状态不改变机器审核结果，旧快照会显式 stale，硬问题仍阻断 Edition。
- Book Revision Branch 已完成首个纵切：candidate-only、append-only 分支冻结 Book Review snapshot、规划与 accepted Manuscript 来源，确定性计算直接/下游章节、复查范围和 Story State replay 起点；POST/GET API 与前端 finding 选择、分支影响摘要已接入，不直接改写正文或权威状态。新增 `assessment_digest` 绑定的显式接受后动作 API 与 v6 action ledger，支持刷新审核、事实投影重试、Story State 投影重试、连续性复查和 Story State replay；新增稳定 `report_digest` 的分支专用连续性报告和前端按需读取。前端可执行当前 assessment 推荐动作，首次使用稳定幂等键；失败/中断后按 `retry:N` 追加新 attempt。动作开始先持久化 `processing`，多章每章更新 checkpoint，新 attempt 只续跑未完成章节；刷新后恢复最近动作审计并聚合多章完成/失败结果。另有只读 action-plan 以依赖顺序展示章节范围和 attempt 状态，15 分钟 processing 租约阻止并发 retry，单动作与批量 checkpoint 会刷新隐藏租约心跳，过期 attempt 可安全接管，旧 ledger 兼容回退到 `created_at`。新增有限批量执行接口，绑定 assessment/plan digest、排序动作白名单和 `confirm_plan=true`，逐步刷新计划且失败/处理中停止；嵌套动作和批量 checkpoint 均追加审计，确认不替代 Orchestrator 生产授权，也不自动接受 Manuscript。过期评估/冲突输入 fail closed，动作结果可幂等读取并保留失败 blocker。
- Schema v8 新增独立书级修订动作协调器表与 API：启动时冻结专用授权、assessment/plan digest、accepted-source 指纹、动作白名单和最大尝试次数；`GET/POST .../coordinators`、详情和 `/advance` 支持跨请求恢复，每次只推进一个动作并持久化 revision、attempt、lease、checkpoint 与 blocker。授权撤销/过期、来源或范围漂移、并发 lease 和乐观 revision 冲突均 fail closed；协调器不 enqueue 正文、不 import/accept Manuscript，也不扩大 Chapter Orchestrator 授权。前端工作台可启动协调器、刷新恢复并显式“继续一步”。
- 修订执行计划已改为按需读取；ready 修订任务已接入现有异步 Workflow。Workflow summary 只读暴露受限的生成目标/branch/task 绑定，前端会显示每个任务的最新运行状态、保持展开分支并复用显式 Manuscript import。Grounding 与 import 会回查真实 branch/task、规划 revisions 和 accepted Manuscript hash，仍不自动接受或投影。
- 正文审核上下文已补齐：Manuscript chapter 读模型只读计算 `latest_source_workflow_run_id`；候选页显示书级修订/普通 Workflow 来源、accepted 基线长度与有限首处差异片段。接受逻辑不会推进书级修订之外的普通全书任务；普通全书任务只有当前 step 精确匹配章节 ID、候选 revision 和来源 Workflow run 时才推进。

## 4. 最近一次已验证结果

本轮新增 Worker identity / 双节点 lease contention 回归；Worker 可通过 `NOVELFORGE_BOOK_REVISION_COORDINATOR_WORKER_ID` 标识节点，身份只进入内部幂等键、私有 lease token 和日志，SQLite compare-and-swap 仍负责跨节点互斥。

```text
Backend focused tests: Book Review 32/32, Book Revision Worker 10/10, Schema Migration 11/11, Release Engineering 15/15
Backend full regression: 779/779 passed in Docker (304.046s)
Book Edition focused tests: 15/15 passed
Book Review focused tests: 32/32 passed in the current container run
Book Revision Worker focused tests: 10/10 passed in the current container run
Schema migration focused tests: 11/11 passed
Frontend tests: 76/76 passed
Frontend bundle verification: passed (810053 bytes)
Python compileall: passed
docker-compose config --quiet: passed
docker-compose worker merge config: passed
git diff --check: exit 0
```

完整回归覆盖当前 checkpoint、source-digest fail-closed 过滤、七维 Critic Panel、局部复评保护和跨章节质量指标。宿主 Python 仍缺少 `loguru`/`httpx` 等锁定依赖，宿主 Vite production build 仍受 Node `spawn EPERM` 限制；后端完整回归已通过 Docker 容器验证。

## 5. 必须保留的领域边界

- 权威规划链：`Novel Project -> Story Bible -> Novel Plan -> Story Arc -> Chapter Plan`。
- Story Arc 使用稳定 `arc_id`。
- Chapter Plan 只持久化 `arc_id`；卷号/弧号继续由 Story Arc JOIN 推导。
- Story Bible/Planner generation 在接受前保持 candidate-only、`persisted=false`。
- Story Arc generation 保留请求的卷号/弧号；Chapter Plan generation 保留 `arc_id`/章节号。
- Novel Plan stale 时仍可重生成；Story Arc 需要 fresh Novel Plan；Chapter Plan 需要 fresh Novel Plan 和 selected Arc。
- Manuscript revision append-only；未接受候选不得进入后续连续性或事实投影。
- Director、Critic、Judge 和 LLM State Delta 都不能直接写 Canon。
- LLM 只能提议状态变化；验证通过并接受 Manuscript 后才投影。
- 不删除数据库、验收小说、失败运行或历史证据来制造测试通过。
- 当前挂载的 Compose `data/novels.db` 只读检查为 `PRAGMA user_version=1`；代码目标 Schema 为 v8。不要在本轮自动迁移这份实际数据，发布前按既有离线备份、升级和回滚流程显式执行 migration 并复核备份。

## 6. 当前文档

- `docs/AUTONOMOUS_NOVEL_ROADMAP.md`：当前主路线。
- `docs/CURRENT_IMPLEMENTATION.md`：当前真实实现快照。
- `docs/sprints/Sprint11A.md`：R0/Post-v1 增强收口。
- `docs/sprints/Sprint11D.md`：R3 Dynamic Story State 当前 Sprint。
- `docs/sprints/Sprint11E.md`：R4 Scene Engine 首个纵切。
- `docs/ROADMAP.md`：v1 历史 Roadmap，不再是当前待办。
- 根目录 `RELEASE_*_STEPS.md`、`AUTO_PRODUCTION_VERIFY_STEPS.md`、`FULL_BOOK_RECOVERY_STEPS.md` 和 `STORY_ARC_CHAPTER_PLAN_STEPS.md` 是历史/操作说明，不代表当前 Roadmap 状态。

## 7. R0-R5 状态

R0 文档与基线收口已完成，R1/R2 的候选蓝图、全书编译与可恢复统一接受已完成，R3/R4 的 accepted-only Story State、Director/Scene Engine 纵切已完成，R5 已完成专项 Critic、局部复评保护、跨章节指标、重要度路由和 Story State 义务 Grounding 汇合。当前工作区仍是发布后未提交增强，不提交、不打 tag，直到版本范围和发布门禁由作者明确决定。

## 8. 当前代码任务

Roadmap R7 / Sprint 11H：

- Book Review 已提供只读、revision-bound 的全书门禁；Book Edition 以 `snapshot_token` 冻结 accepted-only 内容和来源 revisions。
- Edition-bound ZIP/DOCX/EPUB 已提供稳定导出、raw content hash 对账、隐藏全载荷 seal、旧 Edition Book Review 坐标兼容对账和 Edition identity headers；大型/损坏载荷回归与 PNG/JPEG 冻结封面三格式内嵌已覆盖，旧当前状态 `/export` 仍兼容保留。
- 书级修订分支与下游影响范围已完成首个纵切：分支冻结 Book Review snapshot、Project/规划/accepted Manuscript 来源 revisions，确定性计算直接章节、下游章节、连续性与事实投影复查范围、Story State replay 起点、受影响 Arc 和 planning refresh；创建幂等、快照/Project revision 门禁、列表/详情读取和前端 finding 选择均已接入。新增只读 `/post-acceptance-assessment`，比较冻结来源与当前 accepted revision/hash，显示分支候选接受状态、外部改动、projection outbox、下游复查/replay 范围和 fail-closed 推荐动作；评估不自动 enqueue、accept 或投影。分支保持 candidate-only，不自动改写正文或权威状态。
- schema v8 专用授权驱动的跨请求自动协调器已完成首个纵切：协调器绑定 branch、assessment/plan digest、accepted-source 指纹、动作白名单、revision、attempt 与 lease，`/advance` 每次只推进一个动作，浏览器刷新或请求中断可恢复；长耗时嵌套动作已有请求内异步 lease heartbeat 和短租约回归，opt-in `book-revision-worker` Compose profile 已按更新时间公平调度 ready/过期协调器，每轮每个协调器最多一步，存储使用 `updated_at + coordinator_id` keyset cursor 分页，单轮最多扫描 5000 条，真实 SQLite 游标和 503 条 active waiting 跨页压力回归已通过，且在 novels schema 未 current 时不初始化 branch storage。现有 Chapter Orchestrator 授权仍只覆盖其 Workflow 候选自动接受，不能挪用于书级投影/replay；协调器仍必须显式 import 和人工/Chapter 授权 accept Manuscript。

- Book Brief 与 Blueprint generation run/read model 已完成，来源 revisions 已冻结并实时判 stale。
- coverage v2 已提供确定性意图/对象/极性 evidence、Book Brief 与候选 conflict、旧报告 revalidate；同义改写与模型语义判断仍只适合作为 advisory。
- Candidate revision 历史、字段 diff、append-only restore 和接受影响已完成；下一步不再把 Run revision 冒充内容版本。
- R1 功能范围已完成；Candidate workspace 默认不自动清理、不进入正式导出或权威备份，完整环境验收仍待补。
- 接受前权威规划零写入已有测试；仍需在完整环境执行真实磁盘恢复和 full regression。
- 可恢复聚合接受已完成，解决 Story Bible 接受后的 Novel Plan revision 重绑定和跨库 checkpoint 重试。
- R1/R2 功能范围已完成。R3 首个纵切已完成 schema v2、accepted-only state outbox、validated Delta/immutable Snapshot replay、revision replacement/revalidation、Story State API、Grounding，以及 accepted Global Director 的 Thread/Foreshadow/Question registries 和到期报告。
- 当前下一主线是 R6 真实 Qwen 基准的人工质量校准与跨题材稳定性验证；授权生命周期、Arc Review、Orchestration Recovery Assessment 与受控恢复动作首个纵切已完成。LLM 仍只能提议，只有 accepted Manuscript outbox 可以授权投影。
- R6 基准纵切已加入 `backend/app/benchmarks/`：固定短/中/长 Chapter Plan fixture、内存 Draft/Review/Rewrite/Re-review、Scene Validator 与 Committee 报告、token/延迟/估算成本、`review_required` 原因和可选人工 `calibration_delta`。所有报告强制 `persisted=false`/`writes_performed=false`，CLI 只写实验 JSON；新增整章/单场景 80 字符精确重复硬门；已加入 `--blind-from-report`/`--blind-output` 脱敏盲评包和 `--merge-report`/`--ratings` 离线合并，未知样本 ID 与冲突参数均 fail closed；确定性 fake-provider 测试 15/15、Backend full regression 724/724 通过。下一步是对导出的盲评包进行人工评分和更多题材稳定性验证。
- 已完成两次 Compose 真实 Qwen 样本：中章节 22,755 tokens/131.3 秒/overall 78/`review_required`（2/3 场通过），长章节 26,665 tokens/140.4 秒/overall 84/`review_required`（1/3 场通过）；无 Provider/解析错误、无人工评分，原始报告位于 `data/qwen_chapter_benchmark_medium.json` 与 `data/qwen_chapter_benchmark_long.json`。这些是机器基准证据，不是 PASS；下一步是人工盲评与针对长度/场景边界/状态变化失败的修复迭代。
- 短章节真实样本也已完成：17,623 tokens/92.9 秒/overall 75/`review_required`（1/3 场通过），无 Provider/解析错误或人工评分；原始报告为 `data/qwen_chapter_benchmark_short.json`。短/中/长三档当前均未达到自动接受门槛，下一步优先修复状态变化证据与目标长度达成，再做人工盲评。
- 基准第二轮已增加每场最多 3 次生成/补写、显式状态/必需词提示、后续场景信息抽象边界和 90% 场景长度硬门；后续具体 `reserved_terms` 只保留在 Validator 侧；确定性 fake-provider 回归为 6/6。长度门只会阻断，不会降低 Scene Validator 或 Committee 要求。
- 第二轮真实短样本已完成：`data/qwen_chapter_benchmark_short_v3.json` 为机器 `pass`，3/3 场通过、1396/1200 字符、overall 85、11,751 tokens/60.7 秒；无人工评分，因此不代表人工接受或长篇 PASS。相较上一轮 593/1200、1/3 场、overall 75，补写与“选择/决定”替代状态证据有效；中样本复测已在下方记录，长样本和人工盲评仍待完成。
- Writer 信息边界复测已完成：`data/qwen_chapter_benchmark_short_v4.json` 记录了当前契约暴露具体 `reserved_terms` 导致首场 `future_information_leakage` 的失败；移除该字段后，`data/qwen_chapter_benchmark_short_v5.json` 为 3/3 场、1340/1200、overall 85、6,996 tokens/48.5 秒的机器 `pass`，`data/qwen_chapter_benchmark_medium_v3.json` 为 3/3 场、2548/2400、overall 84、30,314 tokens/171.4 秒的机器 `pass`。两份报告均无 Provider/解析错误并保持候选只读；中样本正文仍有重复段落和过度推进，不能作为人工质量接受。
- 长章节边界复测已完成：`data/qwen_chapter_benchmark_long_v3.json` 原始运行是 3/3 场、5613/4800、overall 84、22,606 tokens/130.2 秒且无未来信息硬门失败；按新增 80 字符精确重复规则复核时发现 441 字符重复片段，因此在当前规则下应为 `review_required`，不能作为无条件机器 `pass` 或人工质量接受。
- 精确重复门短样本复测已完成：`data/qwen_chapter_benchmark_short_v6.json` 为 3/3 场、1213/1200、overall 82、7,026 tokens/51.3 秒，`repetition_gate_passed=true`，无 Provider/解析错误或权威写入。短样本机器 `pass` 仍不等同于人工接受。
- 跨题材 profile 已接入：`build_scenarios("romance")` 保持 `short/medium/long` 坐标，CLI 支持 `--fixture-profile romance`，空场景选择不再回退默认套件。真实言情短样本 `data/qwen_chapter_benchmark_romance_short_v2.json` 为 `review_required`（1/3 场景、1461/1200、overall 82、18,558 tokens、约 104.0 秒），长度/重复门通过但两场缺少状态变化证据；无 Provider/解析错误、无人工评分、无权威写入。下一步仍是人工盲评和更多题材稳定性验证。
- 言情状态证据已校准为关系变化的 `相信/信任` 与揭露变化的 `刻痕/改写`，没有放宽硬门；`data/qwen_chapter_benchmark_romance_short_v3.json` 为机器 `pass`（3/3 场景、1581/1200、overall 85、9469 tokens、约 63.7 秒），长度/重复门通过且无权威写入。v2 保留为失败证据，言情中/长篇和人工盲评仍待完成。
- 言情中篇 `data/qwen_chapter_benchmark_romance_medium_v1.json` 也为机器 `pass`（3/3 场景、2769/2400、overall 84、27,190 tokens、约 157.0 秒），长度/重复门通过且无 Provider/解析错误或权威写入；这只是跨长度机器证据，言情长篇和人工盲评仍待完成。
- 已从 `data/qwen_chapter_benchmark_romance_short_v3.json` 导出 `data/qwen_chapter_benchmark_romance_short_v3_blind.json`；包内不含 provider/model/机器分数/Committee/token。评分完成后可离线合并，不会重新调用 Qwen 或写入权威状态。
- R4 首个 Scene Engine 纵切已完成：Chapter Plan beats 编译为稳定 Scene Contracts，并由 Chapter Grounding 携带到 Writer；已补齐确定性正文 validator、仅当前 scene 的有界重生成和 append-only scene revision 持久化/幂等读取。R5 首个 Review Committee/Quality Vector 纵切已接入 Chapter Workflow：每轮保存委员会报告，统一模型问题、最新 scene retry 结果和质量硬门，并生成 scoped targeted rewrite plan。跨 Workflow scene checkpoint 也已完成首个纵切：`WorkflowRunStorage.select_scene_checkpoint()` 沿精确 parent lineage 选择同一 Chapter Plan/source digest 的最长连续通过前缀；`WorkflowRunService.resume()` 仅在 segmented draft 失败时自动局部恢复，也支持 `scene_checkpoint_scene_id` / `scene_checkpoint_scene_order` override。恢复以 `scene_checkpoint` step/metadata 留痕，从下一场继续；Review/Rewrite 失败仍使用整章 checkpoint。下一主线是 Story State proposal/真实专项 Critics 汇合、checkpoint 前端可视化和完整依赖环境回归。
- R4 首个 Scene Engine 纵切已完成：Chapter Plan beats 编译为稳定 Scene Contracts，并由 Chapter Grounding 携带到 Writer；已补齐确定性正文 validator、仅当前 scene 的有界重生成和 append-only scene revision 持久化/幂等读取。R5 首个 Review Committee/Quality Vector 纵切已接入 Chapter Workflow：每轮保存委员会报告，统一模型问题、最新 scene retry 结果和质量硬门，并生成 scoped targeted rewrite plan。跨 Workflow scene checkpoint 也已完成首个纵切：`WorkflowRunStorage.select_scene_checkpoint()` 沿精确 parent lineage 选择同一 Chapter Plan/source digest 的最长连续通过前缀；`WorkflowRunService.resume()` 仅在 segmented draft 失败时自动局部恢复，也支持 `scene_checkpoint_scene_id` / `scene_checkpoint_scene_order` override。恢复以 `scene_checkpoint` step/metadata 留痕，从下一场继续；Review/Rewrite 失败仍使用整章 checkpoint。委员会现有七维确定性 Critic Panel，可从硬门证据生成专项分数与 targeted findings；下一主线是真实 Critic 模型路由、Story State proposal 汇合和 checkpoint 前端可视化。
- R5 真实专项 Critic 第二个纵切已完成：`critic_mode=deterministic` 保持兼容默认；hybrid 全书编排可透传七维委员会及独立路由。新增 Workflow 级 `critic_budget_tokens` 硬预算、调用前预留、已用/剩余 token/延迟审计；预算、超时、异常、身份不匹配或缺证据均 fail closed 为 `review_required`。委员会输出 `rewrite_scope`（none/scene/chapter/review）、受影响场景和 finding/critic 列表，Rewrite prompt 强制保护未受影响场景；前端显示评审预算、决定和改写范围。该纵切已由下方第三个纵切继续补齐成本、局部复评和回归保护。
- R5 第三个纵切已完成：scene 级 targeted rewrite 后只重跑上一轮受影响的专项 Critic，其他已通过质量维度作为保护基线；保护维度跌破阈值时 fail closed 为 `review_required` 并记录回归证据。Novel Orchestration 导入候选时累计跨章节 Critic 调用、失败、token、延迟和按显式输入/输出单价计算的估算成本，摘要 API/UI 可见 `quality_metrics`；默认单价为 0，不构成真实账单。Full-book Orchestration 也支持确定性的 `critic_routing=importance`，普通章节走核心委员会，首尾/Arc 边界/显式重要章节走完整委员会。
- R5 第四个纵切已完成：Chapter Grounding 现在读取当前章节的 Story State obligation report，将伏笔兑现窗口、叙事问题和线程到期状态作为只读 `story_state_obligations` 注入完整/分场景 Writer 与 Critic context，并记录 plan revision、due/overdue 计数；Review Committee 对逾期承诺生成 hard gate（高重要度收束逾期进入 `review_required`，普通逾期进入 chapter targeted rewrite），窗口内 `due` 仍是 advisory。没有 Story State plan 的旧项目明确使用 `no_plan`，不阻塞工作流。计划义务和 occurred-state 继续分离，只有 accepted Manuscript 的精确证据才能投影状态。
- R6 首个纵切已完成：Novel Orchestration 增加默认监督/显式授权自动两种生产模式；`authorized_auto` 必须绑定授权 ID、revision 和带时区 expiry。自动接受严格要求 Workflow completed、Committee `pass`、空 hard-gate/findings/critic failures、无 Story State overdue、完整 Quality Vector 达标、fresh Grounding source revisions 和精确 Manuscript candidate source；失败只记录 `auto_acceptance_blocked` 并保持候选待审，成功复用 ManuscriptService acceptance 并记录 `chapter_auto_accepted` 授权/质量审计。授权撤销、授予和严格递增 revision 轮换已接入，Arc Review、Recovery Assessment 与受控恢复动作首个纵切已完成，真实 Qwen 短/中/长基准已复测，下一步是人工质量校准与跨题材稳定性验证。
- R6 授权撤销纵切已接入：`POST .../revoke-authorization` 以乐观 revision 将运行中的 `authorized_auto` 切回 `supervised`，保留授权/撤销事件，不触碰候选、accepted Manuscript 或投影数据。
- R6 授权更新纵切已接入：`POST .../update-authorization` 支持监督任务授予或自动任务轮换授权；新的授权 revision 必须严格递增、expiry 必须带时区且在未来，变更以乐观 revision 持久化并追加 granted/updated 审计事件。它不会修改候选正文、accepted Manuscript 或 Story State 投影。
- R6 Orchestration Recovery Assessment 首个纵切已接入：`GET /api/v1/novels/{novel_id}/orchestrations/{orchestration_id}/recovery` 以 `expected_revision` 乐观门禁汇总当前章节、候选接受状态、Workflow/Committee 阻断、规划 stale、前置 accepted checkpoint、受影响后续章节和 Arc Review 状态；输出 fail-closed 恢复状态、建议动作、finding 与证据。匹配的 `POST` 仅允许评估明确授权的 `retry`、`advance`、`resume`，成功动作追加 `orchestration_recovery_action` 审计事件；候选接受、规划刷新和 Arc Review 仍由各自领域接口处理。
