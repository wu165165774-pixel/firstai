# NovelForge 自动优质成书 Roadmap 2.1

## 1. 文档状态

- 状态：已确认，当前产品与工程主路线
- 日期：2026-08-21
- 已发布基线：`v1.0.0`
- 当前开发基线：checkpoint `fa7e64a` 之后的本地未提交增强
- 当前实施阶段：R7 Book Review / Book Edition / 书级修订分支 / Edition-bound ZIP-DOCX-EPUB 首个纵切（R1/R2 功能闭环已实现；R3/R4 accepted-only Story State、Director/Scene Engine 纵切已接入；R5 已完成专项委员会、局部复评保护、跨章节质量指标、确定性章节重要度路由和 Story State obligation Grounding；R6 已加入 Production Authorization、fail-closed 自动接受、撤销、授予、轮换、Arc Review、Orchestration Recovery Assessment、受控恢复动作和只读基准报告；R7 已完成 Book Review finding ledger、书级修订分支影响分析和基础可配置冻结版式；真实模型人工校准、多题材稳定性、修订执行链、复杂出版模板和规模化恢复验证仍待补）
- 北极星目标：作者只需提供故事设想和目标字数，审核一次完整大纲；授权后系统可恢复、可审计地自动完成全书，并只在无法安全解决的问题上暂停等待作者。
- 2.1 修订：纳入 Director 分层、动态人物状态、Scene Engine、伏笔/问题栈、Narrative Rhythm、Critic Committee、Quality Judge 和 ChapterStateDelta。

本 Roadmap 取代“继续按历史 Sprint 逐项补模块”的产品优先级，但不删除历史文档，也不推翻已经发布的领域架构。

---

## 2. 目标产品体验

### 2.1 作者输入

必填项只有：

- 故事设想：主题、核心创意或一句话梗概。
- 目标字数。

可选项包括：

- 类型、题材与目标读者。
- 文风、叙事视角、节奏和章节长度偏好。
- 必须出现、禁止出现的内容。
- 角色、世界观、结局方向或参考作品特征。
- 自动写作模式与模型/成本策略。

### 2.2 审核一次完整大纲

系统生成的“大纲”不是一段简介，而是一份可编辑、可校验的完整全书蓝图：

```text
Book Brief
  -> Story Bible
  -> Novel Plan
  -> Volume Plans
  -> Story Arcs
  -> Chapter Plans
  -> Word Budget
  -> Character Arc Schedule
  -> Foreshadowing / Payoff Schedule
  -> Quality and Style Contract
```

作者可以在同一个审核界面查看摘要、人物、卷、故事弧、章节目录、每章目标和字数分配，也可以编辑任何候选内容。审核前，候选不得进入正式规划权威数据。

### 2.3 审核后自动成书

作者接受全书蓝图并明确选择“自动成书”后：

```text
冻结已接受蓝图 revisions
  -> Global / Arc / Chapter Director 编译当前任务
  -> Scene Planner 构建有状态变化的场景
  -> 分场景生成正文
  -> 确定性契约检查
  -> Critic Committee 多维评审
  -> Quality Judge 决策
  -> 定向重写与润色
  -> 一致性与故事状态检查
  -> 满足自动接受策略则进入正式正文
  -> 验证 ChapterStateDelta
  -> 回写事实、人物状态、伏笔、问题栈和剧情进度
  -> 自动推进下一章
  -> 每个 Story Arc 做阶段复盘
  -> 全书编辑检查
  -> Markdown / DOCX / EPUB 成书导出
```

自动模式不等于绕过门禁。任何硬冲突、连续失败、低置信度事实、规划过期或超出重试预算的章节都必须暂停并进入“需要作者处理”，不能静默写坏后继续。

### 2.4 两种生产模式

必须同时保留：

1. **监督模式**：沿用现有流程，每章由作者显式接受。
2. **自动成书模式**：作者接受完整蓝图时授予一次性生产授权；只有满足严格自动接受条件的章节才能自动成为 accepted Manuscript，否则暂停。

推荐默认使用监督模式，作者主动选择后才启用自动成书模式。每个自动接受事件都要记录授权 ID、蓝图 revisions、质量证据和使用的模型/Prompt revision。

### 2.5 Director 分层

在权威规划与正文生成之间增加四个逻辑导演层：

```text
Story Bible / Canon
  -> Global Story Director
  -> Arc Director
  -> Chapter Director
  -> Scene Planner / Scene Engine
  -> Grounding
  -> Writer
```

- **Global Story Director**：维护整本书的主线目标、核心冲突、故事阶段、人物弧进度、悬念/伏笔、情绪曲线、节奏、主题推进和预计高潮位置。
- **Arc Director**：把全书方向编译为当前 Story Arc 的开端、升级、反转、最低谷、高潮、收束和跨 Arc 交接契约。
- **Chapter Director**：决定当前章必须推进什么、暂时不能解决什么、情绪目标、节奏类型、POV 和章末状态变化。
- **Scene Planner / Scene Engine**：把 Chapter Plan 拆成有进入目标、阻力、冲突升级、揭露、转折和退出状态的场景。

Director 不直接写正文，也不是新的 Canon。它们读取冻结规划和上一章 accepted state，输出可校验的 director snapshot、contract 或候选修订建议。任何对正式规划的改变仍然经过现有 revision、stale 和接受边界。

---

## 3. “优质小说”的工程定义

文学质量不能仅靠一个模型自报的 `overall=80` 证明。NovelForge 将“优质”拆成可检查的多层契约。

### 3.1 硬门禁

- 不违背已接受 Story Bible、人物身份、世界规则和时间线。
- 不跳过 Chapter Plan 必需场景，不提前泄露未来场景。
- 正确承接上一章的结束状态，禁止复写上一章开头或大段正文。
- 角色位置、生死、关系、知识范围和关键物品状态合法。
- 字数、章节编号、POV、场景顺序与冻结蓝图一致。
- 不输出元话语、评审说明、JSON 或续写提示等非正文内容。

任何硬门禁失败都不能自动接受。

### 3.2 软质量门禁

- 连贯性。
- 人物一致性和人物弧推进。
- 世界观一致性。
- 情节因果与冲突升级。
- 叙事节奏和信息释放。
- 文笔、可读性和风格匹配。
- 场景目标、情绪变化和章节钩子。
- 新颖性、跨章重复和套话密度。

软质量需要独立评审证据、确定性指标和定向重写共同证明；不能仅依赖正文生成模型的自评。

### 3.3 Quality Vector 与评审委员会

质量门采用多维向量，不允许一个平均分掩盖致命短板：

```text
Continuity
Character
Plot
Emotion
Pacing
Prose
Originality
```

- Continuity Critic 检查身份、地点、时间、物品、伤势和知识范围。
- Character Critic 检查人物动机、人物声音、关系变化和 OOC。
- Plot Critic 检查因果、巧合、冲突真实性、揭露和解决方案来源。
- Emotion Critic 检查预期情绪、实际情绪、情绪转折和读者共情证据。
- Pacing Critic 检查水戏、重复信息、场景无变化、高潮密度和连续多章无推进。
- Prose Critic 检查套话、句式重复、空泛心理、过量比喻、总结式表达和元话语。
- Originality Critic 检查模板化桥段、可预测反应和高频 AI 写作模式。
- Quality Judge 只负责合并证据、应用硬门和决定定向重写范围，不重新发明事实。

`overall` 可以用于界面展示和趋势分析，但每个关键维度都有独立最低阈值。Canon contradiction、POV violation、identity confusion 和 timeline contradiction 等硬门必须为零。

### 3.4 Narrative Rhythm

系统不能要求每章都“更精彩、更紧张”。Global/Arc/Chapter Director 必须为章节安排可解释的节奏类型，例如：

```text
quiet -> build -> tension -> revelation -> aftermath -> release
                                      \-> climax
```

节奏检查关注一段章节序列，而不是孤立地惩罚安静章节。安静章也必须产生状态变化、关系变化、信息变化或决策变化，不能成为无推进的水戏。

### 3.5 书级质量

- 全书字数与目标字数的偏差可控。
- 主线节拍、人物弧、伏笔和承诺均有计划中的回收位置。
- 各卷/故事弧有明确开端、升级、高潮和结果。
- 连续章节在开场、冲突、场景结构和措辞上不过度重复。
- 结局回答中心问题，并完成已承诺的主要人物弧。
- 全书检查能定位问题章节，而不是只能整本重写。

最终仍需要真实作者评价作为质量基准。自动评分只能作为门禁证据，不能把主观文学质量伪装成数学保证。

---

## 4. 现有能力复盘

| 能力 | 当前状态 | 可复用部分 | 与目标的差距 |
| --- | --- | --- | --- |
| 设想与字数输入 | 部分完成 | Quick Create 已支持主题、特色、类型、文风和目标字数 | 输入仍主要拼进自由文本 Prompt，缺少稳定 Book Brief 契约和需求覆盖检查 |
| Story Bible | 基本完成 | 候选生成、结构校验、显式接受、角色/地点实体对齐 | 与完整大纲审核仍是分开的步骤 |
| Novel Plan | 基本完成 | candidate-only、显式接受、revision/stale gate | 只到卷级概述，不能直接代表可生产的全书章节蓝图 |
| Story Arc / Chapter Plan | 部分完成 | 稳定实体、固定坐标、逐个候选生成和接受 | 当前向导一次只规划一个 Arc 和少量章节，仍需作者输入卷号、弧号、章节数、每章字数 |
| 全书字数规划 | 未完成 | Project、Volume、Chapter 都已有目标字数字段 | 缺少从总字数推导卷/弧/章数量、分配预算并校验总和的编译器 |
| 全书蓝图审核 | 基本完成 | 全书 compilation、Global Director、Arc/Chapter batches、版本 diff/编辑/恢复、validator 与可恢复统一接受 | POV/承诺/伏笔覆盖报告需随 R3 注册表继续深化 |
| Director 分层 | 未完成 | Novel Plan、Story Arc、Chapter Plan 已提供分层规划实体 | 缺少持续读取当前状态并控制全书、Arc、章节和场景目标的导演服务 |
| Scene Engine | 部分完成 | `ScenePlanner` 已把 accepted Chapter Plan beats 编译为带 POV、参与者、地点、时间、节奏、目标、冲突、揭露、turning point、opening/exit state 和 required state change 的 contract，并注入 Grounding；`SceneContractValidator`、当前 scene 有界重试、append-only scene revision、跨 Workflow lineage checkpoint 局部恢复、Story State obligation report 汇合、七维 Critic Panel 和 `ReviewCommittee`/Quality Vector 审计层已接入 | 尚需 Story State proposal 与 Critic 证据的更深汇合、真实 Qwen 长章节校准、checkpoint 前端可视化和完整自动成书授权 |
| 章节质量闭环 | 基本完成 | Review、Rewrite、Re-review、分数阈值、问题追踪、Consistency Engine | 当前主要由一个 Review Agent 同时评价多个维度，缺少独立 Critics、Judge、校准基准和按问题局部重写 |
| 动态人物状态 | 部分完成 | Review JSON 已能提议 CharacterState/RelationshipState，accepted-only ledger 会补 before、校验正文证据、Canon 实体、视角和变化幅度并 replay | 尚缺更细的风险评分、相关性筛选和完整依赖环境验收 |
| Temporal / Knowledge Perspective | 基本完成 | Graph 已支持 `valid_from/valid_to`；已有 WORLD_TRUTH、CHARACTER_KNOWLEDGE、CHARACTER_BELIEF、READER_KNOWLEDGE | 仍需扩展 Rumor、Hypothesis、Lie 语义和更严格的 POV/读者信息释放策略 |
| State Delta | 部分完成 | schema v2 已有 accepted-only outbox、validated Delta、immutable Snapshot、幂等 replay、revision replacement/revalidation 与 API/Grounding；verified facts 与 Review 富 proposal 均可进入受控 adapter | 尚需资源/伤势/Arc 进度的更完整 proposal 类型、风险评分和完整回归 |
| 伏笔系统 | 部分完成 | accepted Global Director 会持久化独立 Foreshadow Registry，Review proposal 可在计划窗口内提议状态变化；到期报告可识别 setup/payoff due/overdue | 尚需更多状态转换的模型校准、风险评分和完整回归 |
| 悬念问题栈 | 部分完成 | accepted Global Director 会持久化 Narrative Question Registry，Review proposal 可在计划窗口内提议状态变化；到期报告可识别 open/resolution due/overdue | 尚需部分回答质量评估、模型校准和完整回归 |
| 章节生成 | 基本完成 | Grounding、分场景生成、长度补偿、重复清理 | 场景硬契约失败后缺少定向重生成；写作策略仍偏单章局部 |
| 长篇连续性 | 基本完成 | accepted-only 上章正文、Memory、FAISS、Temporal Graph、事实投影，以及独立 Story State plan/Delta/Snapshot ledger 和 Grounding | 富叙事承诺/伏笔/悬念/人物弧状态提取和持续 Director snapshot 尚未完成 |
| Narrative Rhythm | 未完成 | Arc/Chapter 已有目标、高潮、hook 等局部字段 | 缺少全书/Arc 级 quiet、build、tension、release、revelation、aftermath、climax 排程与漂移检查 |
| 模型角色路由 | 部分完成 | Planner、Chapter、Review、Rewrite 已是不同逻辑 Agent，且可选择 Provider/Model | 单个 Workflow 仍主要共享一个 Provider/Model，缺少按 Planner/Writer/Critic/Judge、章节重要度和成本预算路由 |
| 自动生产 | 部分完成 | Orchestrator、Worker、队列、重试、暂停、恢复、幂等；监督模式与显式 `authorized_auto` 授权策略；严格自动接受证据和审计事件；授权撤销、授予和递增 revision 轮换；Arc Review 只读报告 | 尚缺跨章自动推进的完整恢复协议和真实 Qwen 长篇验证 |
| 书级编辑 | 部分完成 | Book Review finding ledger 与 candidate-only Book Revision Branch 已冻结问题快照和 accepted 来源、计算直接/下游影响；ready task 已接入既有异步 Workflow，UI 可追踪最新运行、展示 accepted 基线差异并显式导入 Manuscript candidate；接受后动作支持精确 branch/assessment/plan/actions/expiry 专用授权；schema v8 跨请求协调器已支持持久化 lease、单步推进、失败重试、请求内长动作 heartbeat、刷新恢复和 opt-in 独立 worker 调度，且不会误推进不相关的全书任务 | 尚缺人工/授权 accept 的完整分支化操作和更大规模恢复压力验证 |
| 成书导出 | 基本完成 | Edition-bound ZIP、DOCX、EPUB、accepted Markdown、逐章 Markdown、raw hash manifest、文本出版元数据、确定性标题页/版权页、冻结 PNG/JPEG 封面二进制与三格式内嵌；支持 A4/A5/Letter、字体/字号、边距、行距、首行缩进、对齐、章节换页和可选目录页，并以 v3 seal 冻结 | 复杂模板、页眉页脚和高级分页控制 |
| 工程与运维 | 基本完成 | 鉴权、备份、迁移、发布、插件、监控 | 当前发布后增强仍在脏工作区，尚未形成独立版本、验收记录和最新文档 |

结论：现有系统不是推倒重做，而是已经完成约七成技术底座；真正缺少的是把已有领域能力编译成“一次审核、自动生产、书级验收”的产品闭环。

---

## 5. 对新增建议的采纳结论

### 5.1 直接采纳

- 增加 Global Story Director、Arc Director、Chapter Director 和 Scene Engine。
- 增加动态 CharacterState、RelationshipState 和可回放的 Novel State Snapshot。
- 增加独立 Foreshadow Registry 和 Narrative Question Registry。
- 增加 Narrative Rhythm Controller，避免每章都追求爆点。
- 将单一 Reviewer 演进为专项 Critics + Quality Judge。
- 采用 `ChapterState(N) + validated Delta(N+1) = ChapterState(N+1)` 的增量状态模型。
- 为 Planner、Writer、Critic 和 Judge 增加独立模型路由与预算策略。

### 5.2 在现有底座上扩展，而不是重做

- Temporal Graph 已支持 `valid_from_chapter` / `valid_to_chapter` 和按章节查询，继续扩展，不新建第二套时态事实库。
- Knowledge Perspective 已有 WORLD_TRUTH、CHARACTER_KNOWLEDGE、CHARACTER_BELIEF 和 READER_KNOWLEDGE；Rumor、Hypothesis、Lie 作为带来源、持有者和置信度的扩展语义加入，不能把同一命题重复写成冲突的世界真相。
- 当前 Workflow 已由 Review 产生 candidate facts，Consistency 校验后，只有 accepted Manuscript 才投影 Memory/Vector/Temporal Graph。这正是 State Delta 的安全基础，应扩展 fact/state 类型而不是允许 LLM 直接写 Canon。
- 当前 Chapter Plan scene beats 和分场景生成是 Scene Engine 的起点，应升级结构和状态检查，不另建一套不相容的章节规划表。
- 当前质量门已有维度分数、最低阈值、硬冲突和 targeted rewrite 雏形，应拆分评审职责而不是废弃现有 Workflow。

### 5.3 不直接照搬的部分

- `trust=0.42`、`anger=0.63` 等数字不能被当作客观真相。允许保存归一化值，但必须同时保存证据、来源 revision、置信度和变化原因，并限制单章无铺垫的大幅跳变。
- CharacterState 中的秘密、误解、谎言和真实目标必须使用 Knowledge Perspective 隔离；不能把人物认知写进 WORLD_TRUTH。
- 不使用一个 `Novel Quality Score` 决定一切。采用 Quality Vector + 每维最低阈值 + 零容忍硬门；总分只用于展示。
- Critic Committee 不必永远发起七次昂贵调用。确定性检查始终执行；专项 Critic 可按章节重要度、风险和前一轮失败维度自适应启用，关键章节执行完整评审。
- Director 是可测试的决策服务和结构化状态机，不等于再增加几个自由聊天 Agent。能由确定性规则完成的字数、窗口、状态和节奏检查不得交给 LLM 猜测。

---

## 6. 目标架构

```text
Author Intent
  -> Revisioned Book Brief
  -> Blueprint Generation Run (non-authoritative candidate workspace)
  -> Full-book Blueprint Validator
  -> Author Review / Edit / Accept
  -> Existing authoritative domains
       Novel Project
       Story Bible
       Novel Plan
       Story Arc
       Chapter Plan
  -> Frozen Production Authorization
  -> Autonomous Book Orchestrator
       Global Story Director
         -> Arc Director
           -> Chapter Director
             -> Scene Planner / Scene Engine
               -> Grounding Engine
                 Canon > Director Contract > Plan > State > Memory/RAG
               -> Writer
               -> Deterministic Contract Checker
               -> Critic Committee
               -> Quality Judge
               -> Targeted Rewrite / Polish
               -> Acceptance Policy
  -> Accepted Manuscript
  -> Candidate ChapterStateDelta
  -> Consistency / State Validator
  -> Fact Projection + Story State Ledger + Novel State Snapshot
  -> Arc Review
  -> Book-level Editorial Pass
  -> Edition + Reader Export
```

### 6.1 保留的架构边界

- `Novel Project -> Story Bible -> Novel Plan -> Story Arc -> Chapter Plan` 继续是权威规划链。
- Story Arc 继续使用稳定 `arc_id`。
- Chapter Plan 继续独立持久化并只保存 `arc_id`，卷号和弧号继续通过 JOIN 推导。
- Planner 单目标生成接口继续 candidate-only，不自动写入领域表。
- Manuscript 继续 append-only revision；事实只从 accepted revision 投影。
- SQLite 继续承担权威业务数据，FAISS 只负责语义召回。

### 6.2 新增但不重复权威数据的概念

- **Book Brief**：把作者输入变成明确、可版本化的创作契约。
- **Blueprint Generation Run**：保存长时间、分批次的大纲候选生成进度；它是可丢弃的候选工作区，不替代五层规划领域。
- **Blueprint Validator**：确定性校验字数、坐标、引用、覆盖、顺序、伏笔和人物弧。
- **Production Authorization**：记录作者批准了哪些精确 revisions、选择了哪种生产模式和自动接受阈值。
- **Director Snapshot**：Global/Arc/Chapter Director 对当前阶段目标、节奏、风险和下一步约束的可重建决策快照，不替代正式 Plan。
- **CharacterState / RelationshipState**：记录人物动态目标、欲望、恐惧、误解、情绪、压力、资源和关系状态；所有状态都有章节有效性、证据、知识范围和来源 revision。
- **Foreshadow Registry**：记录 planned、seeded、reinforced、misdirected、partially_revealed、paid_off、abandoned 状态及允许兑现窗口。
- **Narrative Question Registry**：记录问题打开章节、重要度、读者兴趣、部分答案、预计解答窗口和状态。
- **Narrative Rhythm Plan**：记录全书、Arc 和章节的 quiet、build、tension、release、revelation、aftermath、climax 节奏合同。
- **Story State Ledger**：聚合叙事线程、伏笔、问题、角色弧阶段和计划回收点；它与事实图谱互补，不把“计划发生”误当成“已经发生”。
- **ChapterStateDelta**：由 LLM 提议、由确定性/一致性验证器校验，只有对应 Manuscript 被接受后才原子投影的章节状态变化集合。
- **Novel State Snapshot**：由上一快照与已验证 Delta 确定性重建，供下一章 Director 和 Grounding 使用。
- **Book Edition**：冻结一次全书编辑后的 accepted Manuscript revision 集合，用于稳定导出。

是否新增表、扩展现有表或先放在 revision metadata 中，必须在对应阶段通过 ADR 和迁移测试决定；Roadmap 不预先把实现锁死。

---

## 7. 实施路线

### R0 — 当前基线收口

目标：先把现有发布后增强整理成可信开发基线，不继续以临时测试小说驱动架构。

范围：

- 梳理 Quick Create、Story Bible generation、自动规划、Orchestrator 恢复、分场景写作和连续性契约改动。
- 补齐正式 Sprint/变更说明，更新过期的 `CURRENT_IMPLEMENTATION` 和旧 Roadmap 状态。
- 将历史 Release 操作说明与当前开发文档分开。
- 保留现有生产数据库和失败运行，不通过删数据制造验收成功。
- 通过 focused、full regression、Frontend build、Compose validation 和 `git diff --check`。

完成定义：

- 工作范围清楚，所有新增源码和测试均被版本控制识别。
- 当前自动化回归稳定通过。
- 无需当前测试小说“写出满意第二章”才允许完成 R0；R0 证明工程基线，不证明文学质量。

### R1 — Book Brief 与大纲包候选

目标：把“设想 + 字数要求”变成稳定输入，并在一个界面中生成、查看和编辑大纲包。

范围：

- 定义 Book Brief schema：核心创意、目标字数、类型、读者、风格、POV、内容约束、章节偏好和结局约束。
- Quick Create 不再只拼自由文本；每项作者要求都有结构字段和覆盖状态。
- 新增 Blueprint candidate read model，聚合 Story Bible 与 Novel Plan 候选。
- 生成仍不写正式 Story Bible、Novel Plan、Arc 或 Chapter Plan。
- UI 使用表单、卡片、目录和差异视图审核；高级用户仍可查看 JSON。
- 支持修改 Brief 后重生成，并明确显示哪些旧候选失效。

完成定义：

- 只输入故事设想和目标字数即可得到完整 Story Bible + Novel Plan 候选。
- 候选可编辑、可重试、可取消，Backend 重启后长任务状态可恢复。
- 接受前权威规划表无变化。
- 所有作者硬约束在候选中有可追踪的覆盖证据或明确冲突。

### R2 — 全书蓝图编译器

目标：自动把已生成的大纲展开成覆盖全书的 Volume、Story Arc 和 Chapter Plan 候选集合。

范围：

- 根据总字数、建议每章字数和类型节奏计算卷、弧、章数量与字数预算。
- 生成 Global Story Director 初始路线：故事阶段、核心冲突升级、人物弧里程碑、主要悬念、伏笔窗口、情绪曲线和预计高潮位置。
- 为每个 Story Arc 编译 Arc Director contract，并为章节序列安排 Narrative Rhythm，而不是默认每章升级冲突。
- 分批生成 Story Arc 和 Chapter Plan，避免一次超长 Prompt。
- 每一批使用冻结的上游候选和前一批摘要，生成过程可恢复、可重试。
- 建立全书坐标、实体引用、章节连续性、字数总和、人物弧、主线节拍、伏笔/回收覆盖校验。
- 提供全书目录、卷/弧折叠视图、章节摘要、字数分布、POV 分布和问题列表。
- 作者一次确认后，通过现有领域服务写入正式 Story Bible、Novel Plan、Story Arc 和 Chapter Plan，并冻结精确 revisions。

完成定义：

- 目标字数分配总和在作者配置的容差内，默认允许 `±5%`。
- 所有章节编号连续且唯一；Arc 坐标唯一；所有实体引用可解析。
- 每个主线节拍、主要人物弧和关键伏笔至少有一个计划承载章节。
- 全书阶段、Arc 和章节节奏能相互追踪；关键高潮之前存在足够的 build/tension，之后存在 aftermath/release。
- 不存在无目标章节、没有结果的 Story Arc 或没有计划回收点的硬性剧情承诺。
- 接受操作中断后可安全重试，不产生重复 Arc 或 Chapter Plan。

### R3 — Dynamic Story State 与 ChapterStateDelta

目标：让系统知道“故事现在发生了什么、还欠读者什么、下一章必须推进什么”。

范围：

- 建立 Narrative Thread：主线、支线、承诺、人物目标和关系弧，区分 planned、introduced、advanced、resolved、abandoned。
- 建立 CharacterState：长期/短期目标、当前欲望、恐惧、秘密、误解、情绪、立场、资源、压力、最近刺激和当前决策。
- 建立 RelationshipState：双方信任、感情、敌意、依赖、公开关系、隐藏意图和各自认知；关系必须是有方向的，不能默认对称。
- 建立 Foreshadow Registry：铺垫章节、读者/人物知识、预期兑现、最早/最晚窗口、重要度和状态机。
- 建立 Narrative Question Registry：打开章节、重要度、读者兴趣、部分答案、解答窗口和状态。
- 扩展 Knowledge Perspective：WORLD_TRUTH、CHARACTER_KNOWLEDGE、CHARACTER_BELIEF、READER_KNOWLEDGE，以及受控的 Rumor、Hypothesis、Lie 语义。
- 定义 ChapterStateDelta：人物、关系、世界、知识、资源、位置、伤势、伏笔、问题栈、Arc 进度和时间线变化。
- LLM 只能提议 Delta；State Validator 校验实体、证据、知识范围、变化幅度、有效时间和 Plan 授权后，accepted Manuscript 才能触发投影。
- 使用 `Snapshot(N) + Delta(N+1) = Snapshot(N+1)` 确定性构建 Novel State Snapshot，并支持从 accepted revisions 重放恢复。
- 增加 Style Profile：句式、视角、语气、对话比例、禁用套话、节奏偏好和样章特征。

完成定义：

- 任意章节都能解释它承接了哪些状态、推进了哪些线程、产生了哪些新状态。
- 计划内容和已发生事实物理或逻辑隔离。
- 同一个命题在客观真相、人物知识、人物信念和读者知识中不会互相覆盖。
- CharacterState/RelationshipState 的每次变化都有正文证据、来源 revision 和合理幅度；无铺垫的大幅跳变会被阻断。
- 伏笔过期未兑现、问题长期不推进、突然揭露无铺垫和连续开坑不回收都能被确定性报告。
- Snapshot 可从 accepted Manuscript 与 Delta 全量重建，损坏或撤回某个 revision 后不会残留幽灵状态。
- 规划更新会使受影响的下游契约 stale，但不会篡改历史 accepted 正文。
- 检索预算内优先注入当前章节真正相关的线程和状态。

### R4 — Director Chain 与 Scene Engine 2.0

目标：让全书方向逐层编译到每一场戏，并保证每个场景产生可验证的状态变化。

当前已完成 R4 首个垂直切片：`app.scene_engine.ScenePlanner` 对每个 Chapter Plan scene beat 生成稳定 source digest 和 `SceneContract`，精确分配章节字数，保证场景顺序连续、场景间状态衔接且每场至少声明一个状态变化；Chapter Grounding 将完整 contract 与分场景 contract 一并提供给 Writer。`SceneContractValidator` 对显式规划标记检查必需/禁止项、未来信息、POV、地点、参与者、状态变化和收束状态；长章节只对失败 scene 做有界重生成，并在通过后才提交正文前缀。该层仍只读 accepted planning，不直接写正文或 Canon。

范围：

- Global Story Director 每章生成当前全书阶段、主线、人物弧、线程、节奏和高潮距离摘要。
- Arc Director 把全局目标收敛成当前 Arc 的推进量、不能提前解决的内容和跨章交接。
- Chapter Director 为当前章编译 objective、POV、emotion target、rhythm type、must include、must avoid、opening/closing state 和 State Delta 预算。
- Scene Planner 为每个场景生成 POV、地点、时间、参与人物、表面/真实目标、阻力、冲突升级、信息揭露、情绪变化、turning point 和 exit state。
- 确定性检查要求 `Scene end state != Scene start state`；变化可以是行动、认知、关系、情绪、资源或决策，而不强制每场都有爆点。
- 场景级 Writer 按 Scene contract 逐段生成，并只接收当前场景必需的状态和前一场 exit state。
- 场景契约失败时，把精确违规反馈给模型，只重生成当前场景，使用有上限的重试预算。
- Director snapshot 和 Scene contract 全部记录来源 revisions、Prompt provenance 和决定依据。

完成定义：

- 缺失必需场景、命中禁止项、重复旧开场或提前进入未来场景时绝不通过。
- 同一场景重试不会重复写入正文，达到预算后安全暂停。
- 每个场景至少有一个可证明的 exit-state 变化，并与下一场 start state 连续。
- Global -> Arc -> Chapter -> Scene 的目标可追踪，低层输出不能静默修改高层方向。

### R5 — Critic Committee 与 Novel Quality Gate

目标：使用专项评审、确定性硬门和 Quality Judge 形成可定位、可校准的自动质量闭环。

范围：

- 将现有 Review 拆为 Continuity、Character、Plot、Emotion、Pacing、Prose 和 Originality Critic。
- Critic 返回维度分数、正文证据、问题位置、严重度、建议修改范围和置信度，不直接改正文。
- 确定性检查负责 Canon、POV、身份、时间线、长度、重复、Scene contract 和 State Delta 合法性。
- Quality Judge 合并去重问题、应用硬门和每维阈值，生成 Quality Vector、问题依赖和 targeted rewrite plan。
- 只重写失败的段落/场景和关联状态；结构性问题才允许整章重写，并重新检查受影响范围。
- 增加按章节重要度和风险的评审策略：普通章节运行核心 Critics，高潮/揭露/关系转折章节运行完整委员会。
- 增加模型角色路由：Planner、Writer、Critic、Judge 可配置不同 Provider/Model、推理强度、token 和超时预算。
- 保存每一轮 Critic/Judge 证据、模型身份、Prompt revision、分数变化和修订差异。

完成定义：

- 任一硬门失败都不能被高 overall 抵消。
- 任一关键质量维度低于阈值都不能自动接受。
- targeted rewrite 后只复评受影响维度与必要硬门，并证明未破坏已通过维度。
- Critic 与 Judge 输出可校准：固定缺陷样本应稳定命中对应专项评审。
- 达到修订/成本/时间预算仍不合格时进入 `review_required`，不能无限循环或降低阈值。

### R6 — Autonomous Book Orchestrator

目标：作者接受一次全书蓝图后，系统可无人值守推进，只有真正需要人处理的问题才暂停。

当前状态：授权生命周期、Arc Review、Orchestration Recovery Assessment 与受控恢复动作首个纵切已完成。`supervised` 仍是默认；`authorized_auto` 已持久化授权契约，并在候选导入后执行严格 fail-closed 自动接受。授权可被撤销，也可通过未来 expiry 和严格递增 revision 授予/轮换；已排队 Workflow 绑定授权快照，变化不会追认旧候选。Arc Review 只读汇总 Arc/Chapter Plan stale、accepted-only 覆盖、字数、质量委员会证据和 Story State 义务，并以 Arc revision 乐观门禁防止旧快照误判。Orchestration Recovery Assessment 只读汇总当前章节、Workflow/Committee 阻断、规划绑定、前置 accepted checkpoint、受影响章节和建议动作，并以 Orchestration revision 乐观门禁防止旧快照误导恢复。受控动作只接受评估明确允许的 retry/advance/resume，并追加恢复审计事件；未满足证据门时不进入 accepted Manuscript。

范围：

- 在现有 Orchestrator 上增加 Production Authorization 和生产模式。
- 支持监督任务授予授权、自动任务续期/轮换，并以乐观 revision 与审计事件保护生命周期。
- 监督模式继续等待逐章人工接受。
- 自动成书模式在严格质量门全部通过后，以策略授权接受 Manuscript，并记录完整审计证据。
- 任何 blocking consistency conflict、低置信度关键事实、规划 stale、连续重试失败或成本/时间超限都进入 `review_required`。
- 每个 Story Arc 结束后执行 Arc Review：线程、人物弧、节奏、字数和伏笔复盘。
- Arc Review 首个只读报告已落地：输出 `pass`、`review_required`、`not_ready`、章节级统计和 path 级 findings；当前不创建修订建议、不改写冻结蓝图、不写 Canon。
- `GET /api/v1/novels/{novel_id}/orchestrations/{orchestration_id}/recovery` 已落地：只读返回 `ready_to_retry`、`blocked_by_review`、`blocked_by_stale_plan`、`blocked_by_prior_chapter`、`arc_review_required`、`in_progress`、`paused` 或 `completed`，并给出 `retry/advance/accept_candidate/review_arc/refresh_plan/resume` 建议、阻断章节和可复用 accepted checkpoint；不执行 retry、accept、enqueue 或任何 Canon/Story State 写入。`POST` 同路径只接受评估明确允许的 `retry`、`advance`、`resume`，所有其他动作 fail closed，并追加 recovery 审计事件。
- Arc Review 可生成后续 Chapter Plan 修订建议，但不得未经授权静默改写冻结蓝图。
- 支持撤销授权、暂停、恢复、取消后续排队、单章重试和从最近安全 checkpoint 恢复。

完成定义：

- 自动模式不要求每章点击“接受”，但每次策略接受均可追溯到作者授权和精确蓝图 revisions。
- Backend/Worker 重启、超时和临时 Provider 故障不会重复生成或跳章。
- 一个章节失败不会污染下一章的事实、Memory、Graph 或 Story State。
- 达到异常条件时自动暂停，而不是降低质量阈值继续。

### R7 — 全书编辑、版本与读者导出

目标：章节全部完成后，不只是导出文件，而是形成经过书级检查的稳定版本。

当前增量：已接入只读 `GET /api/v1/novels/{novel_id}/book-review`，并完成首个 append-only `Book Edition` 冻结与 `BookRevisionBranch` 修订分支影响分析纵切。Book Review 聚合当前规划修订、accepted-only 正文、Workflow/Committee 质量、字数、跨章精确重复、stale 和 Story State 义务，提供 `pass`、`review_required`、`not_ready`、逐路径 findings 与稳定 `snapshot_token`；finding 另有独立处理 ledger、快照绑定稳定 ID、乐观 handling revision、追加事件和 stale 读模型；修订分支冻结精确快照、Project/规划/accepted Manuscript 来源 revisions 和 findings，并确定性计算直接/下游章节及连续性、事实投影、Story State replay 影响范围；只有通过 token 精确匹配、且章节全部 accepted 的显式冻结动作，才能创建 Edition。

范围：

- Book Review：检查结构比例、人物弧、线程回收、时间线、节奏、重复、术语和风格漂移。
- 生成可定位到章节/段落的编辑问题，不让模型无差别重写整本书。
- 支持创建 candidate-only 修订分支并计算下游影响；ready task 已能按需读取并复用既有异步 Workflow 入队，Grounding 与 Manuscript import 均执行来源/hash 门禁。新增只读 post-acceptance assessment，接受后可比较当前 accepted 来源、显示 projection/replay 状态并给出连续性复查和 Story State replay 范围；专用连续性报告已接入 `.../post-acceptance-assessment/continuity-recheck`，按分支受影响章节筛选 findings，生成稳定 `report_digest`，并在前端分支面板显示检查范围、问题数与重试入口。受控动作纵切已接入 `assessment_digest`、append-only action ledger、跨请求逐章 checkpoint 和 15 分钟 processing 租约；单动作及批量 checkpoint 会刷新隐藏租约心跳，旧 ledger 继续兼容 `created_at`。新增只读 action-plan 按依赖顺序展示章节范围与历史 attempt，前端可显式执行刷新审核、事实投影重试、Story State 投影重试、连续性复查与 Story State replay，失败/中断后以确定性 `retry:N` 新 attempt 只续跑未完成章节，并在刷新后展示最近动作及多章完成/失败摘要。新增有限批量执行接口，要求 plan digest、排序动作白名单和 `confirm_plan=true`，逐步刷新计划并在失败/处理中停止。Schema v7 进一步加入书级修订专用授权 scope，精确绑定 branch、assessment digest、plan digest、有序动作白名单、revision 与最长 24 小时 expiry；Schema v8 在该 scope 上加入跨请求协调器，启动时冻结来源指纹和动作白名单，每次最多推进一个动作，持久化 lease、attempt、checkpoint 与 blocker，并支持刷新恢复；长耗时嵌套动作由请求内异步 heartbeat 续租，opt-in `book-revision-worker` 已按 `updated_at + coordinator_id` keyset cursor 公平分页调度 ready/过期协调器，单轮最多扫描 5000 条，真实 SQLite cursor 与 503 条 active waiting 跨页压力已验证，授权执行每步复核状态并固定不授权 Manuscript acceptance。跨节点协调和更大 backlog 压力仍待补。
- 冻结 Book Edition：记录每章 accepted revision、规划 revisions、质量报告和生成来源；同一快照幂等，写入受 Project revision 二次校验保护。
- 在现有可验证 ZIP/Markdown 基础上增加 Edition-bound DOCX、EPUB；当前三种格式均从冻结 Edition 读取，ZIP 另含单文件 Markdown、章节 Markdown 和 raw hash 对账文件。
- 导出目录、书名、作者、简介、封面、版权页、章节标题和基础排版元数据（当前已有 Edition-bound ZIP/DOCX/EPUB、Markdown、raw hash manifest、文本出版元数据、由冻结元数据生成的标题页/版权页，以及最大 5 MB 的 PNG/JPEG 冻结封面；封面 bytes 不进入 API，三格式交付前按描述符/hash/v2 seal 对账；版式支持 A4/A5/Letter、字体/字号、边距、行距、首行缩进、对齐、章节换页和可选目录页，并以 v3 seal 冻结；复杂模板、页眉页脚和高级分页控制仍待补）。

完成定义：

- Edition-bound 导出的内容只来自冻结 Edition，不混入候选或 superseded revision；每章同时提供阅读 Markdown 与可按 `content_sha256` 对账的原始正文文件；旧 `/export` 保持当前权威状态导出兼容。
- 重复导出相同 Edition 内容确定性一致。
- DOCX、EPUB 和 Markdown 的章节数、顺序、标题和正文 hash 与 Edition 一致；当前三种格式均已从冻结 Edition 生成并携带 manifest/raw 对账信息。新 Edition 保存不出现在 API 的全载荷 seal，旧 Edition 回退到冻结 Book Review 坐标对账；24 章约 70 万字符、大型正文、删除章节和损坏 JSON 的 ZIP/DOCX/EPUB 回归已覆盖，损坏载荷不会交付文件。
- 可选封面只在冻结请求中接收 PNG/JPEG base64，解码后不得超过 5 MB；公开 Edition 只返回描述符。ZIP、DOCX、EPUB 分别交付原始资源、DrawingML 图片关系和 EPUB cover-image，任何 bytes/hash/media type/v2 seal 不一致都在返回文件前 fail closed。
- 书级问题有明确处理状态，处理状态不会篡改机器证据；硬问题未解决时不能标记全书完成，必须重新生成 Book Review 后才能确认问题是否真正消失。

### R8 — 质量基准与正式发布

目标：用可重复基准证明系统在不同题材和长度上不仅“能跑完”，而且质量稳定改善。

范围：

- 建立悬疑、幻想、现实题材至少三套固定 Book Brief。
- 建立短篇开发基准、中篇回归基准和长篇发布基准。
- 记录规划覆盖率、字数偏差、硬门禁失败率、重试率、章节质量分布、跨章重复率、线程回收率和人工评分。
- 先以 `backend/app/benchmarks` 的固定 fixture 建立短/中/长章节报告契约；报告必须区分 machine quality vector、human rating 和 calibration delta，并保留 provider/model/token/latency/validator/Committee provenance。
- 对 Qwen 本地模型和可选云模型分别标注已验收能力，不能用一个 Provider 的结果代表所有 Provider。
- 建立盲评表：开篇吸引力、人物可信度、因果、节奏、文笔、连续性和阅读意愿。
- 完成备份、恢复、迁移、升级、回滚、生产镜像和 Hosted Release 门禁。

完成定义：

- 自动化技术门禁全部通过。
- 至少一部长篇基准从 Brief 到 Edition 无数据修补地完成。
- 人工盲评达到预先定义的最低标准，且不存在 blocking 连续性问题。
- 发布证据区分“流程完成”“自动评分通过”和“人工质量接受”。

---

当前补充：书级修订 Worker 已支持可配置节点身份，并以 SQLite compare-and-swap lease 完成双节点抢占回归；真实多进程/多容器恢复压测和更大 backlog 压力仍待补。

## 8. 优先级与依赖

```text
P0：R0 -> R1 -> R2
    先实现正确的作者入口和完整全书蓝图审核。

P1：R3 -> R4 -> R5
    再实现动态故事状态、Director/Scene Engine 和专项质量委员会。

P2：R6 -> R7 -> R8
    最后完成一次授权后的自动成书、全书编辑、质量基准和正式发布。
```

关键依赖：

- R2 依赖 R1 的结构化 Book Brief。
- R3 扩展现有 Temporal Graph、Knowledge Scope 和 accepted fact projection，不新建冲突的 Canon。
- R4 依赖 R3 的 CharacterState、叙事线程、Snapshot 和 Delta 契约。
- R5 依赖 R4 产出的 Director/Scene contract，才能判断正文是否真正完成计划。
- R6 的自动接受必须依赖 R5 的严格 Quality Gate，不能先做“一键连续生成”。
- R7 的书级修订必须建立在稳定的 accepted Manuscript、Delta 重放和投影回滚能力上；当前接受后多章动作已保留逐章成功/失败/阻断结果，支持跨请求 checkpoint、显式 retry 断点续跑、checkpoint 租约续期、只读依赖动作计划、精确专用授权和 schema v8 跨请求单步协调器；协调器单步已具备请求内长动作 heartbeat，opt-in 独立 worker 调度已接入，后续继续补大规模恢复验证和人工质量校准。
- R8 只能以 R1-R7 的真实端到端数据作为发布证据。
- 当前基准纵切只证明报告结构和质量闭环可重复，不构成真实 Qwen 质量 PASS；真实模型不可用、输出解析失败或人工评分缺失都必须在报告中保持原始状态。

---

## 9. 每阶段统一工程门禁

每个阶段在提交和标记完成前必须满足：

1. focused tests 实际通过。
2. Backend full regression 实际通过。
3. Frontend tests、build 和 bundle verification 实际通过。
4. 两套 `docker-compose` 配置校验通过。
5. `git diff --check` 通过。
6. 新 API 的 OpenAPI、鉴权和用户/小说隔离通过。
7. candidate、accepted、事实投影和自动接受边界有负向测试。
8. 重启、幂等、超时、重试和失败恢复有实际证明。
9. 涉及 LLM 的阶段必须用目标模型完成真实验收，但不得删除数据库记录制造成功。
10. 文档、迁移、备份/恢复和版本身份同步。

---

## 10. 当前明确不做

- 不用增加上下文长度代替结构化规划和检索预算。
- 不为了“全自动”取消质量门、stale gate 或失败暂停。
- 不让未接受候选污染 Memory、FAISS、Temporal Graph 或正式导出。
- 不让 Director、Critic、Judge 或 LLM State Delta 直接写 Canon；正式状态仍以接受门禁和验证器为准。
- 不把人物心理小数、模型评分或 Reader Knowledge 当成无证据的客观事实。
- 不先扩展插件市场、社交功能或大量云 Provider，再解决自动成书主链。
- 不把训练自有大模型作为近期前置条件；先把可替换 Provider 之上的工作流和质量系统做好。
- 不承诺仅凭本地 `qwen3:8b` 自动生成的任何题材都达到出版级质量；必须以真实基准和人工评价逐步证明。

---

## 11. 审核后立即启动的工作

Roadmap 获得确认后，按以下顺序开始：

1. 完成 R0：整理当前未提交增强、拆清历史文档和现行代码，建立新的干净开发基线。
2. 为 R1 写正式 Sprint 范围、Book Brief schema 和 API/UI 验收用例。
3. 实现 `设想 + 目标字数 -> Story Bible + Novel Plan 聚合候选`，保持接受前不污染权威规划。
4. 进入 R2，实现自动计算全书结构与完整章节蓝图。

产品默认决策建议：保留监督模式作为默认；作者在接受完整蓝图时可以主动选择“自动成书”，系统只在严格质量门全部通过时策略式接受章节，异常统一暂停等待处理。
