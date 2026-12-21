# 同文状态重评的编排重绑定

`POST /api/v1/novels/{novel_id}/orchestrations/{orchestration_id}/state-reassessment-rebind`
把正式 `state_reassessment` 工作流接回原编排。只复用已成功候选，不调用模型、不改正文，
不重置 root、idempotency key 或累计尝试预算，不覆盖旧接受事件及 Story State Delta。

请求必须包含 `expected_revision`、`sequence_no`、`workflow_run_id`、`confirm=true`，
以及 `action=prepare` 或 `action=apply`。额外正文、分数覆盖和重试预算覆盖均被拒绝。

1. `prepare` 校验原候选/接受快照、来源、完整质量门和有效自动接受授权，记录原 step、
   正文哈希、工作流指纹、授权及编排 revision，然后持久化暂停。不会导入或接受正文。
2. 用返回的 revision 调用 `apply`。在 Workflow/Orchestrator 数据库持有写锁，
   串行化同章应用与授权撤销；重新校验来源并走既有 Manuscript import/accept。
   对已接受章生成同文新 revision 和新的真实自动接受审计；对当前未接受章只替换候选，
   后续仍走原自动接受。两种情形均保持暂停，不提前移动 current_sequence 或 accepted_count。
3. 通过既有投影服务结算新接受版本的事实与 Story State。普通 resume 在 prepared 阶段拒绝；
   applied 后仍要求接受快照精确相符、事实投影 completed、Story State completed/no_change，
   且旧事实撤回无遗留。成功后才能显式 resume。

跨数据库不是原子事务。若在导入后、接受后或编排写入前中断，Workflow 事务回滚，
先前已提交的 prepared 意图保留。以该意图的当前 revision 重试 apply，可复用已导入候选；
若接受已完成，只承认同一正式工作流、完整同文/事实/提案及 fresh 来源的精确接受版本，
再补编排绑定和审计，不再接受或生成一次。相同操作丢失响应后的重放不新增事件。
授权撤销、来源变化或出现后续已接受章均 fail closed；不得直接改库或伪造审核来恢复。

运行中的章节、未来已接受章、其他 owner/novel/root/坐标、失败审核、累计超过3次的 root
都不能使用此入口。无新表或 schema 迁移。API 不启动 Worker。

Edition runner 的历史 terminal evidence 不会被本接口重开或覆盖。复接 runner 仍需创建
显式派生的恢复证据，绑定原终态哈希、重绑定审计及同一编排/累计预算；不能删除旧 JSON 的
terminal 字段伪装普通续跑。该接口本身不代表 Brief→Edition 或发布验收完成。
