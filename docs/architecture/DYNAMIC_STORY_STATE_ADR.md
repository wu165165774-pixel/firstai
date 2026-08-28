# Dynamic Story State / ChapterStateDelta ADR

## 状态

- 决策：接受
- Roadmap：R3
- 日期：2026-08-24
- 首个端到端纵切：schema v2、accepted-only outbox、validated Delta、可重放 Snapshot、Grounding 与 Director plan registry

## 背景

NovelForge 已经有两类可靠数据：

1. Story Bible、Novel Plan、Story Arc、Chapter Plan 表示作者接受的 Canon 和计划。
2. accepted Manuscript 的 candidate facts 经 Consistency 再校验后，以可恢复 outbox 投影到 Memory、Vector 和 Temporal Graph。

它仍缺少“当前人物在想什么、关系如何变化、哪些伏笔已铺设、哪些问题仍未回答”的专门状态层。如果把这些内容直接塞入 Canon 或把 Chapter Plan 当作已经发生的事实，会让悬疑、误会、谎言和未兑现承诺互相污染。

## 决策

### 1. 计划与已发生状态分离

`StoryStatePlan` 只保存计划中的 Narrative Thread、Foreshadow 和 Narrative Question。它的来源只能是 full-book Blueprint、Story Arc 或 Chapter Plan，不得使用 accepted Manuscript，也不得被检索器描述为“已经发生”。

`ChapterStateDelta` 只描述正文中已经发生的变化。它必须精确绑定一个 accepted Manuscript chapter ID、revision 和 chapter number；未接受正文、Workflow candidate、Review 输出和 Blueprint candidate 都不能成为 occurred-state 来源。

持久化纵切使用不同表保存 plan registry、delta ledger/outbox 和 derived snapshot，不复用 Story Bible/Plan 表，也不让 LLM 直接 UPDATE Temporal Graph 或 Canon。

### 2. Delta 是提议，Validator 才能授权投影

Writer/Reviewer 后续可以提议 ChapterStateDelta，但进入权威 Story State 前必须完成：

- Manuscript revision 仍是该章当前 accepted revision。
- 实体 ID 可在当前 Novel 的 Canonical Entity Registry 解析。
- 正文 evidence excerpt 存在且能在 accepted content 中定位。
- 变化前值与上一 Snapshot 一致。
- 心理/关系数值变化幅度合法；单章超过 0.35 的变化必须有显式重大事件理由。
- Knowledge Perspective、holder 和 POV 信息释放合法。
- Foreshadow、Question、Thread 状态机转换合法且没有越过计划窗口。

只有 validator 通过的 Delta 才能进入 `validated` checkpoint。投影器使用稳定 delta ID 幂等应用；失败保持可重试，不通过降低门槛继续。

### 3. Knowledge Perspective 不共享一个事实槽

采用以下受控视角：

- `WORLD_TRUTH`
- `CHARACTER_KNOWLEDGE`
- `CHARACTER_BELIEF`
- `READER_KNOWLEDGE`
- `RUMOR`
- `HYPOTHESIS`
- `LIE`

除 `WORLD_TRUTH` 和 `READER_KNOWLEDGE` 外，命题必须带 knowledge holder。相同 statement 可以在不同 holder/perspective 下并存；人物信念、谣言和谎言不能覆盖世界真相。

现有 Consistency `KnowledgeScope` 暂不直接扩枚举。R3 投影适配器会显式映射已有四种 scope；Rumor/Hypothesis/Lie 在 Consistency 与 Writer grounding 都支持前，不得降级写成 `WORLD_TRUTH`。

### 4. RelationshipState 有方向

`A -> B` 与 `B -> A` 是两个状态键。trust、affection、hostility、dependence、fear 和 respect 使用 `[0, 1]` 归一化值仅作为导演与趋势信号，不冒充客观心理测量。每次变化同时保存：

- before / after
- 正文证据
- 变化原因
- 置信度
- 来源 accepted revision
- 大幅变化的特别授权理由

### 5. Snapshot 是派生读模型

`NovelStateSnapshot(N)` 只能由有序的 validated deltas 重放产生：

```text
Snapshot(N - 1) + ValidatedDelta(N) = Snapshot(N)
```

Snapshot 不接受任意 PATCH，不是新的 Canon。稳定重放顺序为 `chapter_number ASC, manuscript_chapter_id ASC, manuscript_revision ASC, delta_id ASC`。

如果某章接受版本被替换：

1. 旧 revision 的 Delta 进入 retract。
2. 新 revision 的 Delta 完成验证。
3. 从最早受影响章节之前的 checkpoint 开始，重放该章及其后的全部 accepted deltas。
4. 旧 Snapshot 作为审计历史保留，当前指针原子切换到新 Snapshot。

这避免早期章节变更后留下“幽灵心理状态”或已撤回伏笔。

### 6. 与现有 Fact Projection 的关系

现有 accepted fact outbox 继续负责 Memory、Vector、Temporal Graph，不被 R3 重写。Story State 首个适配器可把已经通过 Consistency 的 relationship、life_state、location、identity 和 event facts 转成 ChapterStateDelta 的一部分，但必须满足两个条件：

- 复用同一 accepted revision 和 evidence；
- Story State checkpoint 不能伪造 Fact Projection 已完成。

未来事务边界采用同库 outbox：Manuscript accept 原子登记 fact projection 和 state-delta validation 两类工作，外部 Memory/Vector/Graph 与 Snapshot 投影均可独立重试。

## 不采纳方案

- 不让 LLM 直接写 Story Bible、Temporal Graph、Snapshot 或当前状态表。
- 不把计划中的伏笔/问题写成已发生事实。
- 不使用单一 `Novel Quality Score` 决定状态是否可信。
- 不为每个心理描述建立互相冲突的第二套 Canon。
- 不在替换 accepted revision 时原地修改旧 Delta/Snapshot。

## 实现进度

1. 已完成：强类型 planned/occurred schemas、知识视角、关系幅度和注册表状态机。
2. 已完成：novels SQLite schema v2、plan registry、state projection outbox、validated Delta 和 immutable Snapshot。
3. 已完成：基于 accepted candidate facts 的第一版确定性 Delta adapter、Canon 实体解析和正文 evidence locator。
4. 已完成：幂等 replay、accepted revision 替换后的 retract/后续 revalidation、失败恢复与旧 Snapshot 失效。
5. 已完成：Grounding 只读取目标章之前的 current validated Snapshot，并阻断不完整的较早状态投影。
6. 已完成：accepted Global Director 到 planned Thread/Foreshadow/Question registries 的不可变映射，以及确定性到期报告。
7. 已完成首版：Review JSON 可提议富 Character/Relationship/Registry Delta；accepted 投影补齐 before 值并执行实体、证据、状态机和计划窗口授权。
8. 待完成：更细的 Review/Consistency 风险评分、相关性预算和完整依赖环境回归。

## 验收边界

首个纵切已具备 accepted-only outbox、validator、replay、replacement/retraction、Grounding、planned registries，以及从 Review JSON 到 accepted 富 Character/Relationship/Registry Delta 的受控路径。R3 仍需更细的质量/风险评分、相关性预算和完整依赖环境回归，才能宣称完整实现。
