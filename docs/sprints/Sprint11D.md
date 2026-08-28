# Sprint 11D — R3 Dynamic Story State

## 状态

```text
阶段：Roadmap 2.1 R3
状态：第一个端到端纵切已完成；富状态提取仍在进行
发布基线：v1.0.0
当前 HEAD：5c452db + 本地未提交增强
```

## 目标

在不改写现有 Canon、Planner 和 accepted fact projection 的前提下，建立 planned Story State、accepted-only ChapterStateDelta 与可重放 NovelStateSnapshot，使 Director 能可靠回答“当前发生了什么、还欠读者什么、下一章必须推进什么”。

## 已完成

- `docs/architecture/DYNAMIC_STORY_STATE_ADR.md` 明确计划/已发生状态隔离、accepted-only 来源、Delta validation、Knowledge Perspective、方向性 RelationshipState、重放和 replacement/retraction 边界。
- `app.story_state.schemas` 定义 StoryStatePlan、CharacterState、RelationshipState、KnowledgeState、Foreshadow/Question/Thread 状态变化、ChapterStateDelta 和 NovelStateSnapshot。
- Schema v2 在 novels 数据库增加 `story_state_plans`、`chapter_state_deltas`、`novel_state_snapshots` 与可恢复的 `manuscript_story_state_projections` outbox；v1 -> v2 使用迁移 ledger 和 checksum。
- Manuscript acceptance 与 Story State projection job 在同一事务登记；投影失败不撤销已经提交的正文接受，任务可恢复重试。
- 第一版确定性 adapter 从 accepted、Consistency 已验证的 candidate facts 生成 world/knowledge Delta；Review JSON 现在也能冻结富 Character/Relationship/Registry proposal。实体必须解析到 Canon，evidence 必须是 accepted 正文的精确子串并保存偏移。
- 富 proposal 在 accepted 投影时由上一 Snapshot 补齐 before 值，并检查主观知识持有者、关系方向与跳变幅度、注册表 ID、状态机和计划章节窗口；失败会让 Story State projection job 可重试失败，不污染 Snapshot。
- Snapshot 只由 validated Delta 按章节顺序重放生成。替换 accepted revision 会撤回旧 Delta，并把后续 Delta 标为 `needs_revalidation`；更早章节未完成时禁止越序验证。
- Story State API 已提供 current snapshot、delta ledger、projection jobs、current plan 和 obligation report。
- Chapter Grounding 只注入目标章之前的 current validated Snapshot；较早投影处于 pending/processing/failed 或需要重新验证时 fail closed，不把 planned state 伪装成 occurred state。
- 完整蓝图验收后，Global Director 会被规范化为不可变 StoryStatePlan：主线/人物目标线程、Foreshadow Registry 和 Narrative Question Registry 均绑定 full-book run 与 compilation revision。
- deadline report 可确定性报告线程引入/收束逾期、伏笔铺设逾期/进入兑现窗口/兑现逾期、问题打开逾期/进入解答窗口/解答逾期。
- Relationship 数值单章跳变默认限制为 0.35；超过时必须显式给出重大变化理由和正文证据。Foreshadow、Narrative Question 与 Thread 使用受控状态机，终态不能任意重新打开。

## 当前验证

```text
Blueprint service/API tests（内存 SQLite）：31/31 PASS
其中 full-book acceptance + StoryStatePlan 持久化/幂等：1/1 PASS
Story State schema/storage/service/API/Grounding/migration tests：17/17 PASS
```

宿主 Python 缺少 `httpx`、`faiss` 等锁定依赖，因此 Manuscript API 与完整 schema migration/full unittest discovery 尚不能在本宿主环境宣称通过；真实 Compose runtime 也受 Docker pipe 权限限制。以上聚焦结果不替代完整回归。

## 下一步

1. 在依赖完整环境执行 Review prompt/parser 与 Manuscript API 回归，并补齐模型输出降级/重试证据。
2. 将富 Delta proposal 接入更细的 Review/Consistency 风险评分，继续由 Manuscript acceptance outbox 才能授权投影。
3. 增加 Style Profile 与章节相关状态的预算/筛选策略。
4. 在依赖完整环境执行 Backend full regression、真实磁盘恢复、Compose runtime 与发布门禁。

R3 尚未完成：目前的 occurred-state adapter 只覆盖既有事实可以安全映射的 world/knowledge 变化，不应把它描述为已经具备完整人物心理和关系演进提取。
