# Sprint 11E — R4 Scene Engine 首个纵切

## 状态

```text
阶段：Roadmap 2.1 R4
状态：确定性 Scene Contract 编译、正文 validator、当前场景有界重试、append-only scene revision 持久化和 Review Committee 首个纵切已完成；跨 Workflow 局部恢复与真实专项 Critic 已分别在本 Sprint 和 Sprint 11F 完成
```

## 已完成

- `app.scene_engine.schemas` 定义 `SceneContract`、`ScenePlan` 和 `SceneStateChange`。
- `ScenePlanner` 读取 Chapter Plan 的 scene beats，拒绝空场景、超过 12 场、重复/不连续坐标，并生成稳定 source digest。
- 每场 contract 固定 POV、参与者、地点、时间、节奏、表面目标、冲突、揭露、turning point、opening/exit state、required state change 和字数预算。
- 字数预算按场景精确分配，余数确定性分配到前面的场景；下一场 opening state 自动承接上一场 exit state。
- `ChapterWorkflowGroundingService` 在规划 freshness 和 Story State gate 之后编译 Scene Plan，将章节级/分场景 contract 放入 grounding；Scene Engine 不直接写正文或 Canon。
- `SceneContractValidator` 对显式规划标记执行 required/forbidden/future 信息、POV、地点、时间、参与者、状态变化与 closing-state 检查，并返回稳定的违规码、证据和正文 hash。
- 长章节生成失败时只重试当前 scene；候选通过 validator 后才追加到已有正文，失败 scene 不会覆盖已经接受的前缀。
- `ChapterWorkflowRequest.scene_retry_attempts` 提供 0-3 次有界重试，Workflow step 记录 retry index、违规码和 candidate commit 状态。
- WorkflowStorage 新增 `workflow_scene_revisions` append-only 表，保存失败/成功候选、稳定 revision ID、正文 hash、验证结果和来源坐标；重复 finalize 通过 `(run_id, scene_id, retry_index)` 幂等。
- Workflow run detail 与 `/workflows/runs/{run_id}/scene-revisions` 只读返回场景候选审计；这些记录不属于 Manuscript revision，不触发 Canon、Memory、Temporal Graph 或 Story State 投影。
- `ReviewCommittee` 将模型 ReviewReport、Scene Contract 最新重试结果和确定性质量硬门合并为 append-only 风格的审计报告：包含 critic finding、Quality Vector、hard gate failures、targeted rewrite plan 和 `pass`/`targeted_rewrite`/`review_required` 决策；它不调用模型、不修改正文或 Canon。
- Committee 新增可回放的专项 Critic Panel 适配层：将 deterministic gate evidence 映射到 Continuity、Character、Plot、Emotion、Pacing、Prose、Originality 七个 critic，输出独立分数、证据 code、finding 和 rewrite scope；干净维度保持原 Review 分数，只有对应缺陷才降低 Quality Vector。
- Chapter Workflow 每轮 review 保存 `committee_report`/`committee_history`，Scene Contract 违规以 blocking finding 进入 Quality Gate，且只指向失败场景，不会把通过场景全部推倒重写。
- 委员会同时记录场景声明的 state-change 数量与 `story_state_proposal` 是否存在；缺少提议只产生 `proposal_missing_advisory`，不会绕过 accepted Manuscript 门禁写入 Story State。
- `WorkflowRunStorage.select_scene_checkpoint()` 沿 root/parent lineage 选择同一 Chapter Plan/source digest 下从第 1 场开始连续通过的最长 scene 前缀；兄弟 run 不会互相污染，缺口、未验证候选和 source digest 漂移会停止选择。
- `WorkflowRunService.resume()` 在父 run 于 segmented draft 阶段失败时自动采用上述前缀；也支持 `scene_checkpoint_scene_id` / `scene_checkpoint_scene_order` 请求 override。恢复 run 将前缀作为只读 checkpoint，从 `k+1` 场继续生成，保留完整 Review/Quality Gate；Review/Rewrite 阶段失败仍使用整章 checkpoint。
- 局部恢复通过 `scene_checkpoint` metadata 和 `scene_checkpoint` workflow step 留存 lineage、revision IDs、source digest 与 prefix hash；它仍不是 Manuscript revision，也不会提前投影 Canon、Memory、Temporal Graph 或 Story State。

## 验证

```text
Scene Engine + scene revision storage tests: 8/8 PASS
Scene/Workflow/Committee focused tests: 80/80 PASS
Backend full regression: 673/673 PASS
Python compileall: PASS
Frontend tests: 44/44 PASS
Frontend bundle verification: PASS (640861 bytes)
Compose config (main + worker merge): PASS
git diff --check: PASS
```

上述后端结果在 Compose backend 容器中执行，覆盖 scene checkpoint、source-digest 过滤和七维确定性 Critic Panel；宿主 Python 仍缺少 `loguru`/`httpx`，宿主 Vite fresh build 仍受 Node `spawn EPERM` 限制。

## 下一步

1. 将 Scene Contract validator 结果继续接入 Story State proposal，并把 Sprint 11F 的真实专项 Critic 证据接入富状态风险评分。
2. 将显式 marker 编译从作者 metadata 扩展为 Director/Planner 的结构化输出，同时继续保持 candidate-only。
3. 增加跨 Workflow resume 的 scene checkpoint 选择和局部恢复策略。**已完成**；后续只需补 UI 选择器和更细粒度的 checkpoint 可视化。
