# Sprint 11C — R2 全书蓝图编译器

## 状态

```text
阶段：Roadmap 2.1 R2
状态：功能范围完成；完整依赖环境回归与真实大包性能验收待补
发布基线：v1.0.0
当前 HEAD：5c452db + 本地未提交增强
```

Sprint 11C 的目标是把已生成的 Story Bible + Novel Plan 聚合候选继续展开为覆盖全书的 Volume、Story Arc 和 Chapter Plan 候选集合，并最终让作者在一个界面统一审核、一次接受。本 Sprint 必须继续遵守 candidate-only、固定坐标、来源 revision、可恢复和正式领域服务接受边界。

---

## 1. 不变边界

- 正式规划链仍是 `Novel Project -> Story Bible -> Novel Plan -> Story Arc -> Chapter Plan`。
- Chapter Plan 仍只物理保存 `arc_id`；卷号和弧号由 Story Arc JOIN 派生。
- 编译、Director 路线和分批 LLM 生成在统一接受前不得创建正式 Arc/Chapter。
- 每个生成批次必须绑定 Blueprint Candidate revision 与冻结来源 revisions；候选变化后旧批次必须 stale。
- 最终接受必须复用现有 Story Bible、Novel Plan、Story Arc 和 Chapter Plan 领域服务，不增加绕过校验的批量 SQL。

---

## 2. 当前已实现：确定性 Full-book Compilation v1

`GET /api/v1/novels/{novel_id}/blueprints/runs/{run_id}/candidate/full-book-compilation` 对 fresh、ready、未开始正式接受的聚合候选执行只读预览；同路径 `POST` 使用 Run optimistic revision 编译并保存不可变候选工作区产物：

- 使用冻结 Book Brief 总字数与单章目标字数计算全书章节数；缺少单章偏好时使用受限 fallback。
- 优先使用 Novel Plan `volume_plans` 的数量和目标字数作为卷分配权重；未提供时按每约 12 万字一卷确定性估算。
- 按可配置的建议 Arc 章节数把每卷拆成唯一 `(volume_number, arc_number)` 坐标和连续章节范围。
- 每个章节获得精确 `target_word_count`，所有章节、Arc、Volume 的字数加总严格等于 Book Brief 目标字数，因此默认 `±5%` 门禁必然通过。
- 全书章节按 Roadmap 的八阶段路线分配 `setup / rise / first_failure / revelation / reversal / low_point / final_push / climax_resolution`。
- 每章获得 `quiet / build / tension / release / revelation / aftermath / climax` Narrative Rhythm；最后五章强制形成 `build -> tension -> climax -> aftermath -> release`，避免“每章都追求爆点”。
- 输出 Volume、Arc、Story Stage 和逐章可视化规格、Director focus 提示与验证消息。
- compilation 内嵌 `global_story_director_v1` 强类型初始控制路线：主线目标、核心冲突、中心问题、主题/结局约束、高潮窗口、Plot milestone、人物弧中点与终局里程碑、Narrative Question、伏笔 setup/reinforce/payoff 窗口，以及各阶段的情绪/节奏/必达节拍。
- Global Director contract 固定 `candidate_only=true`、`runtime_progress_initialized=false`；它是生成 Arc/Chapter 前的整书控制规格，不冒充已经写作后的动态 Story State。
- Pydantic 硬校验要求阶段坐标有序连续并覆盖全书，高潮、人物弧、悬念和伏笔窗口不得倒序或越界。

只读 GET 不写 `blueprint_runs.db`。POST 在 `blueprint_full_book_compilations` 追加绑定 Candidate revision 的不可变快照，并推进独立 Compilation revision 与 Run revision；它不推进 Candidate revision，也不创建正式 Story Arc / Chapter Plan。候选或来源变化后，当前 artifact 会明确 `is_stale=true`；重新编译产生下一 cN，旧行保留不覆盖。该产物只是 R2 后续可恢复分批生成的确定性坐标输入，不能描述成“完整章节大纲已生成”。

前端“大纲审核”可点击“编译并保存全书预算”，查看 cN、来源 Candidate vN、卷/弧/章数量、精确字数、故事阶段长度、Arc 坐标和逐章节奏图。刷新可恢复已保存结果；候选内容变化后旧产物保留并显示 stale 警告，必须基于新 Candidate revision 重新编译后才能作为下游批次输入。

### 2.1 可恢复 Story Arc 批次

`POST .../candidate/story-arcs/generate-batch` 从当前 fresh compilation 顺序领取最多 10 个（UI 默认 3 个）Arc 坐标，并通过 Planner 的内部 Blueprint candidate-context 生成结构化 Story Arc：

- 公开 `/planner/generate` 的正式 Novel Plan fresh 门禁不变；只有 Blueprint 内部调用可同时注入未接受 Story Bible + Novel Plan candidates。
- LLM 必须保留 `(volume_number, arc_number)` 和 compilation 冻结的章节起止；范围缺失或变化会让该尝试失败。
- 每个坐标的尝试按独立 rN 追加到 `blueprint_arc_candidates`；失败 r1 不覆盖，重试产生 r2。
- 批次使用 Run optimistic revision、operation lease 和 `building_arc_candidates` 状态阻止并发修改/接受；进程中断后租约到期可从失败坐标恢复。
- 每个结果继续保持 `persisted=false`，绑定 Blueprint Candidate/Compilation revision；候选或 compilation 变化后旧 Arc candidates 显式 stale。
- GET `.../candidate/story-arcs` 返回指定或当前 compilation 的每个坐标最新尝试。UI 展示 ready/failed、候选 revision、章节范围和失败原因，并可继续下一批或原位重试。
- 生成、失败和完成均写 workspace event；没有调用 Story Arc 正式接受 API，也没有写正式 Story Arc / Chapter Plan。

### 2.2 可恢复 Chapter Plan 批次

`POST .../candidate/chapters/generate-batch` 只领取所属 Story Arc candidate 已 ready 的章节坐标，UI 默认每批 5 章、API 上限 20 章：

- 为每个 Arc candidate 构造确定性的临时 `candidate_arc_id`；Chapter candidate 必须原样返回该 ID 和固定 `chapter_number`，统一接受前不会把它写入正式 `chapter_plans.arc_id`。
- Planner 内部 candidate-context 同时使用 Story Bible、Novel Plan、selected Story Arc 以及最多 12 个前序 Chapter candidates；公开 Planner API 的正式 Arc fresh 门禁保持不变。
- 章节必须精确保留 compilation `target_word_count`，至少包含两个 scene beats，并满足非空且不同的 `opening_state` / `closing_state`；否则本次尝试 fail closed。
- Story Stage 与 Narrative Rhythm 写入候选 metadata；每个章节按 rN 追加尝试、lease 恢复、失败原位重试和上游 Arc revision stale 规则与 Arc batch 一致。
- 没有 ready Arc 时返回 `claimed_count=0` 和 `blocked_by_arc_count`，不会推进 Run revision，也不会假装生成成功。
- GET `.../candidate/chapters` 与 UI 展示每章最新尝试、所属 V/A、阶段、节奏、字数、失败与 stale。
- 所有结果保持 `persisted=false`，没有创建正式 Chapter Plan。

### 2.3 Full-book Blueprint Validator v1

`GET .../candidate/full-book-validation` 对整个 candidate package 生成只读、可解释的硬门报告：

- 检查 Run/Compilation/Candidate/Arc revision stale、Global Director、字数容差和正式持久化边界。
- 要求 compilation 的每个 Arc 坐标都有 ready candidate，章节范围、start/end state、turning point 与临时结果类型有效。
- 要求每个连续 Chapter 坐标 ready，绑定当前 Arc candidate revision 和确定性 candidate_arc_id，并保持字数、Stage、Rhythm、至少两场与 start/end state 变化。
- 完整章节目标字数必须回收到 compilation 总预算；缺失坐标使用聚合 issue，避免长篇报告无界膨胀。
- coverage conflict 是硬错误；unresolved 是警告并设置 `requires_unresolved_confirmation=true`，不会被语义 advisory 静默改成 covered。
- 只有 `all_coordinates_ready=true` 且 `error_count=0` 才返回 `acceptance_allowed=true`。旧 `/accept` 仍只接受 Bible+Plan；新的 `/accept-full-book` 独立消费这份全书门禁报告。
- UI 展示 Arc/Chapter ready 数、ready 字数、错误/警告和定位到 path 的 issue。

### 2.4 Arc / Chapter 不可变审核历史

- 每个 Arc/Chapter 坐标可读取全部 rN 尝试、查看任意两版逐字段 diff，并把 ready 旧版恢复为新的最新修订；历史行永不覆盖。
- 作者可在 Blueprint Studio 打开单个 Arc/Chapter 的 JSON 审核器，编辑当前 ready 候选并保存新修订，所有 mutation 使用 Run optimistic revision 且仍只写 candidate workspace。
- Story Arc 修订变化会使绑定旧 `arc_candidate_revision` 的 Chapter candidates 明确 stale；后续批次会原坐标追加新 Chapter revision，不会静默沿用旧 Arc。
- Chapter 旧版只有仍绑定当前 ready Arc revision 时才允许恢复，否则要求重新生成。

### 2.5 可恢复的完整全书统一接受

`POST .../accept-full-book` 在 full-book validator 通过并完成 unresolved 人工确认后，依次复用现有 Story Bible、entity alignment、Novel Plan、Story Arc 与 Chapter Plan 领域接受服务：

- 临时人物/地点引用重绑定为已对齐的正式 `entity_id`，Chapter 的临时 `candidate_arc_id` 重绑定为新建正式 Story Arc 的稳定 `arc_id`。
- `blueprint_full_book_acceptance` 为每个 Arc/Chapter 保存 candidate digest、正式实体 ID 和 revision checkpoint；中断重试会核对正式实体 metadata 后继续，不重复创建。
- Run 使用 `accepting_full_book` lease 阻止并发接受；失败后回到可重试的 `accepted` 基础状态并保留错误、既有正式写入和 checkpoint。
- 完成后 Run 明确记录 `full_book_acceptance_complete` 及正式 Arc/Chapter 数量；重复请求幂等返回同一结果。
- UI 只有在全书硬门通过时显示“统一接受完整全书蓝图”。存在 compilation 时隐藏旧的 Bible/Plan-only 接受按钮，避免误操作形成无法继续生成的半包。

---

## 3. 当前验证

```text
Blueprint focused service/API tests: 31/31 PASS (in-memory SQLite)
Frontend tests: 44/44 PASS
App.vue SFC compile: PASS
BlueprintStudio.vue SFC compile: PASS
Fresh Vite production build: BLOCKED (esbuild spawn EPERM)
```

新增测试证明：

- 12 万字、单章 3000 字确定性得到 40 个连续章节。
- 默认每 Arc 8 章得到 5 个唯一 Arc 坐标。
- Chapter、Arc 和 Volume 字数均精确回收到 12 万字，偏差为 0。
- 首尾 Story Stage 正确，终局五章节奏顺序固定。
- Global Director 的八阶段控制、主问题回答窗口、人物弧里程碑和伏笔窗口均绑定同一全书章节坐标，高潮窗口覆盖终局 climax rhythm。
- GET 预览前后 Run revision、Story Bible revision 和 Novel Plan revision 不变。
- POST 保存只推进 Run/Compilation revision；Candidate 与正式 Story Bible/Novel Plan revision 不变。
- 两次保存留下两个 append-only artifact；候选修订后旧 artifact 明确 stale，重新编译后恢复 fresh。
- Arc 模型临时失败保留 r1 failed，下一批从相同固定坐标生成 r2 ready；两个尝试同时保留，正式 Story Bible/Novel Plan revision 不变。
- Arc 结果使用 candidate Bible/Plan 上下文，固定卷/弧/章节范围，并在上游候选修订后显式 stale。
- Chapter batch 在无 ready Arc 时零领取；Arc ready 后，临时失败的 Chapter r1 与重试成功的 r2 同时保留。
- Chapter candidate 固定临时 Arc ID、章节号、字数、阶段和节奏，至少两个场景且 start/end state 改变；正式 Story Bible/Novel Plan/Arc/Chapter 均零写入。
- 5 个 Arc + 40 个 Chapter candidates 完整覆盖后，validator 得到 120000 ready 字数、0 硬错误、1 个 unresolved 警告和 `acceptance_allowed=true`；正式 Arc/Chapter 列表仍为空。
- Arc/Chapter 作者编辑均追加新 revision；diff 可解释变化，恢复产生下一 revision。恢复 Arc 会使旧绑定 Chapter stale，重生成后才恢复可接受状态。
- 5 Arc/40 Chapter 全书接受会正式创建精确数量的实体，人物/地点/Arc 引用全部重绑定；模拟首个正式 Arc 已写入但 workspace checkpoint 失败后，重试得到 5/40 且无重复实体，重复完整接受保持幂等。
- OpenAPI 同时暴露有界 GET 预览与带 optimistic revision 的 POST 保存。

---

## 4. 下一步

1. 在依赖完整环境执行 Planner focused/full regression、真实磁盘恢复与更大章节包接受性能边界。
2. 进入 R3，先定义 planned state 与 occurred state 物理隔离的 Dynamic Story State / ChapterStateDelta schema 和 ADR。
3. 基于 accepted Manuscript 建立可重放 Snapshot/Delta 投影，不允许 LLM 直接写 Canon。

Sprint 11C 功能闭环已经达到“一次审核完整全书章节大纲”的工程边界；这不等于自动正文生产已经完成，后者仍依赖 R3-R6。
