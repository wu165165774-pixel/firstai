# Sprint 11F — R5 真实专项 Critic 与 Story State Grounding 汇合

## 状态

```text
阶段：Roadmap 2.1 R5
状态：R5 第四个纵切已完成，尚未发布
```

## 已完成

- 新增七个按职责独立路由的 Critic Agent：Continuity、Character、Plot、Emotion、Pacing、Prose、Originality。
- Critic 输出使用严格 JSON 契约，要求 specialist identity、0-100 分数、证据、严重度、置信度、scene ID 和 rewrite scope。
- `ChapterWorkflowRequest.critic_mode` 默认为 `deterministic`，保持现有工作流行为；显式设置 `hybrid` 后才并发调用所选 Critic。
- Critic 可独立配置 provider、model、reasoning effort、temperature、token 上限和超时；每个调用都作为 `critic` Workflow step 保存。
- Hybrid Critic 支持可选的 Workflow 级 token 硬预算（`critic_budget_tokens=0` 表示不限制）；预算不足会在发起模型调用前 fail closed 为 `review_required`，并记录已用/剩余 token、调用数和延迟。
- `ReviewCommittee` 合并模型 Critic 与确定性硬门，保留 source、provider/model、prompt revision/hash、token usage、延迟和摘要审计。
- 委员会报告现在输出确定性的 `rewrite_scope`：`none`、`scene`、`chapter` 或 `review`，同时列出受影响场景、finding 和 critic；Rewrite 只按该边界修改，并保护未受影响场景。
- Critic JSON 解析、身份不匹配、缺少证据、超时和调用异常全部 fail closed；hybrid 委员会进入 `review_required`，不得降低阈值或写入 Canon。
- LLM Critic 分数只会压低对应 Quality Vector 维度；确定性 Canon、POV、时间线、Scene Contract 和 Story State 边界仍拥有更高优先级。
- `qwen_local` 对 Critic 请求启用 JSON object 解码约束；其他 Provider 仍由严格 parser 和委员会门禁保护。
- Scene-scoped targeted rewrite 后只重跑上一轮受影响的专项 Critic；未受影响质量维度以此前通过向量作为保护基线，跌破阈值时 fail closed 为 `review_required`。
- Novel Orchestration 导入候选时累计跨章节评审调用、失败、token、延迟和输入/输出单价估算，并通过摘要 API/UI 显示 `quality_metrics`。
- Full-book Orchestration 支持 `critic_routing=importance`：普通章节使用 `core_critic_names`，首尾章、Story Arc 边界和 `workflow_metadata.full_committee_chapters` 中显式列出的章节使用完整委员会；默认 `configured` 保持原行为。
- Chapter Grounding 汇合当前 Story State obligation report：将伏笔兑现窗口、叙事问题和线程到期状态以只读 `story_state_obligations` 注入整章与分场景 context，并记录 plan revision、due/overdue 计数；无计划项目明确返回 `no_plan`，不阻塞旧工作流。
- Review Committee 对逾期 Story State obligation 生成确定性 hard gate：高重要度 question/thread 收束逾期直接 `review_required`，普通逾期进入 chapter targeted rewrite；窗口内 `due` 仅计数和提示，不阻断生成。

## 验证

```text
Review Committee + specialized Critic tests: 15/15 PASS
Chapter Workflow + Story State + Grounding focused tests: 85/85 PASS
Novel Orchestration focused tests: 24/24 PASS
Backend full regression: 689/689 PASS
Frontend tests: 47/47 PASS
Frontend bundle verification: PASS (653582 bytes)
Python compileall: PASS
Compose config: PASS
git diff --check: PASS
```

宿主环境缺少项目锁定的 `loguru` 等依赖；以上依赖型回归在 Compose backend 容器中执行。此次只完成代码纵切，没有声明新版本发布。

## 尚未完成

1. Critic 证据与 CharacterState、RelationshipState、Foreshadow 和 Question proposal 的更深汇合。
2. 真实 Qwen 长章节基准与人工质量校准。
3. R6 Production Authorization 与严格自动接受。

## 第四个纵切增量说明

- targeted rewrite 后的 scene 级重评只选择上一轮受影响的 Critic；其他已通过维度作为保护基线。
- 保护维度在重写后跌破门槛时确定性转为 `review_required`，并记录 `quality_regressions`、评审 Critic 集合和受保护维度。
- Novel Orchestration 在导入每个候选时累计记录跨章节 Critic 调用、失败、token、延迟和按输入/输出单价计算的估算费用；汇总通过 `quality_metrics` 出现在全书任务摘要中。
- 本增量不接受正文、不写 Canon，也不把估算费用当作真实账单；单价由编排策略显式配置，默认 0。

## R6 基准纵切（当前增量）

新增 `backend/app/benchmarks/` 只读基准包：

- `build_chapter_fixture()` 生成固定三场 Chapter Plan/Scene Contract，fixture digest 稳定，不读取或写入任何 Novel、Canon、Manuscript、Story State、Orchestration 数据。
- `BenchmarkService` 按 `draft -> review -> rewrite -> re_review` 记录每阶段调用数、成功/失败、prompt/completion/total tokens、延迟、正文长度、Scene Validator 结果、Committee/Quality Vector、review-required 原因和配置单价下的估算费用。
- 每个场景最多执行 3 次生成/补写；补写提示携带剩余非空白字符数、必需原文短语和状态变化证据，并以抽象边界提醒不得提前揭露后续场景。后续场景的 `reserved_terms` 只留在 Validator 侧，不向 Writer 暴露具体词值。`target_word_count` 的 90% 是确定性长度硬门，未达到时即使模型 Review 自报通过也会进入 `review_required`。
- 每个候选额外执行 80 个非空白字符的精确重复硬门，分别检查整章和单场景；确定性重复会进入 `review_required`，但语义相似和疑似套话仍留给人工校准，不用启发式相似度制造假失败。
- `BenchmarkReport` 和 `BenchmarkSampleReport` 强制 `persisted=false`、`writes_performed=false`；人工评分使用独立 `HumanRating`，校准只计算 machine-minus-human `calibration_delta`，不会伪造人工分数。
- 新增离线盲评链：`BenchmarkReport.to_blind_review_packet()` 和 CLI `--blind-from-report <report.json> --blind-output <blind.json>` 只导出正文与稳定样本 ID，不暴露 provider、model、Quality Vector、Committee 或 token；`--merge-report <report.json> --ratings <ratings.json> --output <merged.json>` 直接离线合并人工分数，不重新调用模型。未知 `sample_id` 会 fail closed。
- `backend/app/benchmarks/cli.py` 提供可选的短/中/长场景与 JSON 报告输出；输出文件是实验报告，不是领域持久化。
- 基准 fixture 现在显式支持 `mystery` 与 opt-in `romance` profile；短/中/长坐标保持 `short/medium/long`，不会因题材切换改变调用方式。空场景选择不再静默回退到默认套件。

确定性 fake-provider 测试覆盖 fixture 可重复性、跨题材 profile、盲评脱敏与离线合并、CLI 冲突校验、Writer 提示词未来信息边界、干净样本 pass、精确重复硬门、失败评审的定向重写闭环、长度硬门、空选择和人工校准字段（15/15）。Backend full regression 最终为 724/724；真实 `qwen3:8b` 样本必须在 Compose 环境单独运行并如实记录 provider/模型可用性、token、延迟、质量向量和人工评分状态；未提供人工评分时不得宣称质量校准完成。

### 真实 Qwen 运行证据（2026-08-25）

- Compose 中 `qwen_local/qwen3:8b` 可用；两个样本均无 Provider 或 JSON 解析错误，报告均保持 `persisted=false`、`writes_performed=false`，且没有人工评分。
- 中章节（2400 目标非空白字符）：Draft/Review/Rewrite/Re-review 共 22,755 tokens、131.3 秒；最终 1818 字符（目标比 0.7575），3 场通过 2 场，因 `required_state_change_missing` 与 `PACING-001` 为 `review_required`；Quality Vector overall=78。
- 长章节（4800 目标非空白字符）：共 26,665 tokens、140.4 秒；最终 2902 字符（目标比 0.6046），3 场通过 1 场，因首场 `future_information_leakage` 和第二场 `required_state_change_missing` 为 `review_required`；Quality Vector overall=84。
- 短章节（1200 目标非空白字符）：共 17,623 tokens、92.9 秒；最终 593 字符（目标比 0.4942），3 场通过 1 场，因前两场 `required_state_change_missing` 与 `minor_001` 为 `review_required`；Quality Vector overall=75。
- 这些结果是机器基准事实，不是质量 PASS，也不是人工接受；它们暴露出长章节长度达成、跨场景边界和状态变化证据仍需改进。原始实验报告保存在 `data/qwen_chapter_benchmark_medium.json` 与 `data/qwen_chapter_benchmark_long.json`，不属于权威小说数据。

### 基准第二轮真实短样本（2026-08-25）

在加入有界补写、90% 场景长度硬门并将“选择/决定”定义为同一决策状态的替代证据后，新的 `qwen3:8b` 短章节样本 `data/qwen_chapter_benchmark_short_v3.json` 达到机器 `pass`：3/3 场景通过，最终 1396/1200 非空白字符（1.1633），Quality Vector overall=85，11,751 tokens，60.7 秒；无 Provider/解析错误，仍无人工评分。上一轮短样本为 1/3 场景、593/1200 字符、overall=75、`review_required`。该改善只证明机器门禁链路和提示修复有效，不等同于人工质量接受或长篇稳定性证明。

### Writer 信息边界修复与复测（2026-08-25）

- `data/qwen_chapter_benchmark_short_v4.json` 保留为失败证据：虽然完整未来 `scene_beats` 已隐藏，但 Writer 仍能看到当前契约中的具体 `reserved_terms`，首场出现 `future_information_leakage`，因此不能将该运行视为通过。
- 随后将 `reserved_terms` 从 Writer 可见的 `SCENE_CONTRACT` 副本和显式提示字段中移除，只保留 Validator 的完整契约检查；新增回归断言确保必需词/状态标记仍存在且未来保留词不进入提示。
- `data/qwen_chapter_benchmark_short_v5.json`：`pass`，3/3 场景通过，最终 1340/1200（1.1167），Quality Vector overall=85，6,996 tokens，48.5 秒；无 `future_information_leakage`、Provider/解析错误，且 `persisted=false`、`writes_performed=false`。
- `data/qwen_chapter_benchmark_medium_v3.json`：`pass`，3/3 场景通过，最终 2548/2400（1.0617），Quality Vector overall=84，30,314 tokens，171.4 秒；同样无 Provider/解析错误和未来信息硬门失败。
- `data/qwen_chapter_benchmark_long_v3.json`：`pass`，3/3 场景通过，最终 5613/4800（1.1694），Quality Vector overall=84，22,606 tokens，130.2 秒；无 Provider/解析错误、未来信息硬门失败或权威写入。

短/中/长样本的机器 `pass` 仍不是人工接受：中、长样本正文均出现重复段落和过度推进，下一步必须通过人工盲评及更强的重复/叙事边界指标校准自动门槛。

### 精确重复硬门复测（2026-08-25）

- `data/qwen_chapter_benchmark_short_v6.json`：`pass`，3/3 场景通过，最终 1213/1200（1.0108），Quality Vector overall=82，7,026 tokens，51.3 秒；`repetition_gate_passed=true`，无 Provider/解析错误或权威写入。
- 对既有长样本 `data/qwen_chapter_benchmark_long_v3.json` 的同一确定性检测发现 441 个非空白字符的精确重复片段；后续长样本运行必须因此进入 `review_required`，而不是被模型 Review 的高分掩盖。短/中既有报告未发现 80 字符以上精确重复，但仍需人工检查语义重复和过度推进。

### 跨题材 profile 复测（2026-08-25）

- `data/qwen_chapter_benchmark_romance_short_v2.json` 使用 `romance` fixture profile 和 `qwen3:8b`，结果为 `review_required`：1/3 场景通过，1461/1200 非空白字符（1.2175），overall=82，18,558 tokens，约 104.0 秒。
- 长度门与精确重复门均通过；第 2、3 场缺少 `required_state_change` 证据，因此没有被模型 Review 的高分放行。无 Provider/解析错误，`persisted=false`、`writes_performed=false`，没有人工评分。
- 该结果只证明跨题材机器门禁可以工作，并暴露言情 profile 仍需状态变化提示/人工盲评校准；不代表人工质量接受。

### 言情状态证据校准复测（2026-08-25）

- 将言情关系转移的状态证据从过窄的“选择/决定”调整为同一关系变化的“相信/信任”，将日期揭露从“日期”调整为正文更自然的“刻痕/改写”；没有放宽长度、未来信息或重复硬门。
- `data/qwen_chapter_benchmark_romance_short_v3.json` 达到机器 `pass`：3/3 场景通过，1581/1200 非空白字符（1.3175），overall=85，9469 tokens，约 63.7 秒；长度门和重复门均通过，`persisted=false`、`writes_performed=false`，没有人工评分。
- v2 仍保留为原始失败证据；v3 只证明状态证据契约校准有效，不代表人工质量接受或跨长度稳定性已经完成。
- `data/qwen_chapter_benchmark_romance_medium_v1.json` 同样达到机器 `pass`：3/3 场景通过，2769/2400 非空白字符（1.1538），overall=84，27,190 tokens，约 157.0 秒；长度门和重复门均通过，无 Provider/解析错误、无权威写入、无人工评分。言情长篇和人工盲评仍待完成。

### 离线盲评包（2026-08-26）

- 已从 `data/qwen_chapter_benchmark_romance_short_v3.json` 导出 `data/qwen_chapter_benchmark_romance_short_v3_blind.json`。盲评包只含 `sample_id`、题材/长度标签和 `final_content`，明确标记 `machine_scores_included=false`、`provider_included=false`、`model_included=false`。
- 人工完成评分后，可使用 `--merge-report` 与 `--ratings` 生成带 `human_rating` 和 `calibration_delta` 的新实验报告；该过程不触发 Qwen，不写入任何权威小说状态。
