# 已有正文的故事状态重评

`POST /api/v1/workflows/runs/{run_id}/state-reassessment` 用于成功章节漏提注册表状态时，根据同一正文生成新的审核候选。不修改旧 Workflow、Manuscript、事实或已发生状态，也不自动导入、接受、投影或恢复编排。

请求绑定源 Manuscript chapter ID、正文 revision、聚合 revision、正文 SHA-256，以及当前 Story State plan ID/revision/digest。源正文必须精确等于成功的原始 `chapter_production` 工作流最终正文，全部规划来源必须仍 fresh。字段定义见 `WorkflowStateReassessmentRequest`；不能传入新正文、质量阈值或其他请求覆盖。

- 新子工作流类型为 `state_reassessment`，保留原 parent/root lineage。原成功任务的 `resume` 限制不变；新重评任务也不能用普通 `resume` 重新写作。
- 使用检查点注入原正文，只允许 Review 和原有专项 Critic。保留源事实、人物/关系/世界变化和原注册表提案；仅添加模型提出、有精确正文证据且通过现有校验的注册表变化。新事实及非注册表提案不接入，原始输出及丢弃审计保留。
- 保留原质量标准和委员会；关闭正文重写，单次 Review 不重试，整个重评限时180秒。结构化 Review 固定 `reasoning=none`、8000 token上限：真实 `low` 请求曾耗尽6000 token且不返回正文，不能沿用该配置盲试。模型沿用 DeepSeek-only，读取 `DEEPSEEK_MODEL`。
- 同一 root/attempt 原子幂等；同一 root 不允许并发不同尝试。原生产和队列已用尝试计入累计最多3次，重评 attempt 只能为1或2。失败不会清零预算。
- 生成后再次检查来源；导入、接受前检查正文/事实、规划、前章接受版本及状态来源。导入和接受的写事务内另复核当前状态计划及原接受快照，避免服务层检查后发生来源漂移。

重评通过后仍走既有 Manuscript import/accept API。若源章已绑定在成书编排中，**不能直接接受新 revision 后继续旧 runner**：必须先完成并验证编排接受快照重绑定及显式终态恢复，否则会触发 `prior_chapter_not_accepted`。当前接口只补齐重评候选通路，不代表恢复链、完整成书或 Roadmap 2.1 已通过。

编排已新增两阶段 `state-reassessment-rebind` 入口，详见 [编排重绑定操作说明](ORCHESTRATION_STATE_REBIND.md)。它持久化 prepare 意图、暂停编排，apply 时串行化授权并走既有导入/接受；接受后进程中断可按精确候选续接。旧终态 Edition checkpoint 仍不得直接重开，runner 派生恢复证据仍待收口。

该同步重评入口本身仍不提供模型执行进程崩溃后的租约接管；发现遗留 `running` 记录时不得凭等待超时再启动同一模型尝试，须先核实原执行者状态并通过受控恢复处理。
