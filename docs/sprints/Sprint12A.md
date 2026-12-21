# Sprint 12A — R8 跨题材只读章节质量基准

## 目标

在不改变正式生成链或权威数据的前提下，把可重复章节基准从悬疑/言情扩展到幻想/现实，并用真实 Qwen 失败证据加固候选恢复、定向重写和审计报告；同时建立悬疑、幻想、现实主义三套固定 Book Brief，为人工盲评与 Brief-to-Edition 长篇基准提供稳定输入边界。

## 边界

- 基准仍是 candidate-only、read-only 实验工具，不接入正式 Orchestrator。
- 不写 Novel、Canon、Manuscript、Story State、Memory、Temporal Graph 或 Orchestration。
- 确定性单测不调用真实 Provider，不把 fake-provider 结果描述为文学质量证明。
- 保持 `BenchmarkReport`、机器评分、人工评分或 calibration delta 的既有语义；只向 `machine_quality`/metadata 增加向后兼容的候选恢复审计字段。
- 本 Sprint 小切片不宣称完成 R8；章节级真实模型证据和固定 Book Brief 已形成，OpenAI 悬疑/幻想 short v2 已完成人工盲评，但更广的跨长度校准和完整 Brief-to-Edition 基准仍需后续完成。

## 已完成

- 新增共享 `SUPPORTED_FIXTURE_PROFILES`，由直接调用与 CLI 共同使用，避免两处支持列表漂移。
- 保留既有 `mystery` 与 `romance` 行为，新增确定性 `fantasy`、`realism` profile。
- 四个 profile 均生成稳定的 `short`、`medium`、`long` 三档场景坐标。
- 幻想夹具覆盖角色、地点、跨场推进、必需词、状态变化和后续信息保留边界。
- 现实夹具覆盖医院/社区听证情境、证据推进、必需词、状态变化和后续信息保留边界。
- 每个 profile 使用独立规划坐标和 fixture digest；混合报告可审计地区分输入来源。
- 未知 profile 在直接调用和 CLI 两条入口都 fail closed。
- 根据首轮现实题材真实样本，将“承诺”加入第三场 knowledge transition 的同义替代证据；原有“证词/隐瞒”继续保留，长度、重复、未来信息和其他场景门禁均未放宽。
- 候选侧 continuation 会在追加前检测“后一次出现位于新增文本”的 80 字符精确重复；命中时整次补写不进入正文，下一提示记录有界字符数与哈希指纹并轮换推进策略，最终重复硬门继续保留。
- 正常每场仍最多 3 次调用；只有重复拒绝才按次增加补偿，且每场最多 2 次，持续回抄最多 5 次后 fail closed。报告在 `machine_quality` 中保留拒绝坐标、字符数、指纹与补偿审计。
- continuation 只看既有正文最后 400 个原始字符与完整正文 SHA-256，不再把整场正文反复锚定到模型输入；完整正文仍用于追加前检测和最终门禁。
- Writer 可见的 Chapter/Scene 上下文递归剔除任何包含当前场景 `reserved_terms` 的值，避免计划标题、closing state、hook 或深层 required change 间接泄露未来词；fixture digest 与 Validator 均未修改。
- Benchmark 重写现在复用 Committee 的 `rewrite_scope`：只有全部 finding 都安全落在已知受影响场景时才只改对应场景；任何 chapter/review scope、未知场景或混合边界均保守回退整章，未受影响场景保持原文。
- 重写后重新执行所有 Scene Contract validator；仍无效的场景只允许一次有界 contract-repair 重写，然后重新评审。报告记录实际重写场景、修复场景与次数，无法修复时继续 fail closed。
- 80 字符精确重复检查已覆盖 continuation 和首次返回的完整场景候选；重复候选在进入正文前拒绝并有界重试，最终整章/单场硬门仍保留。
- Rewrite/contract-repair 若返回与输入忽略空白后完全相同的正文，会以 `unchanged_rewrite` 拒绝并有界重试；全部候选无变化时保留原正文并让最终验证/委员会决定，不把无操作冒充修复。
- 新增 `mystery`、`fantasy`、`realism` 三套 `book_brief_fixture_v1` 固定 Book Brief；均复用生产 `BookBriefUpdate` schema，包含完整题材、受众、风格、POV、约束和结局契约，目标 80,000 字、单章 4,000 字，对应生产 readiness 的 20 章估算。
- 固定 Book Brief 的内容 digest 不包含运行时 `expected_project_revision`；同一内容可安全绑定调用方当前 Project revision，内容身份不随并发坐标改变。fixture version、profile、digest、`persisted=false` 和 `writes_performed=false` 均 fail closed 校验。
- CLI 新增离线 `--book-brief-profile` / `--book-brief-output` 导出模式；该路径在初始化 Settings 或 Provider 前完成，且与章节运行、盲评导出、评分合并参数互斥，不新增数据库表或权威写入。
- 只读章节基准 CLI 新增显式 `--provider openai`；历史命令仍默认 `qwen_local`，OpenAI 模式读取运行时 `OPENAI_MODEL`，`--model` 仅作为本次探针覆盖。两条路径继续共享同一 candidate-only 门禁、报告和零权威写入边界。
- 场景级 Writer/Rewrite 新增最多 400 字的前一场景结尾 handoff，明确只继承已发生的时间、地点、人物位置、决定和未决动作，并禁止重演、总结或改写前场事件；未来场景计划仍不可见。该改动来自 OpenAI Terra 首次真实探针中第二、第三场重复北门盘查的失败证据。
- 幻想题材首轮 OpenAI 探针进一步发现，递归未来词过滤会把含保留词的整个 `surface_objective`、`turning_point`、`exit_state` 删除，导致第一场不知道停止边界并用同义词提前入塔。过滤现只替换保留词本身，保留字段其余语义；Writer/Rewrite 到达脱敏 `exit_state` 后必须立即停笔，不得进入下一地点、障碍或揭示。

## 验证

- `python -m py_compile backend/app/benchmarks/fixtures.py backend/app/benchmarks/cli.py backend/app/benchmarks/__init__.py`：通过。
- `docker exec -w /app novelforge-backend python -m unittest tests.test_benchmarks -v`：31/31 通过（0.809s）。
- 最终 `docker exec -w /app novelforge-backend python -m unittest discover -s tests -v`：817/817 通过（338.682s）。
- `npm test`：Frontend 76/76 通过。
- `npm run verify:bundle`：通过（820,232 bytes）。
- 宿主机 `npm run build` 被 Windows 沙箱以 `spawn EPERM` 拒绝启动 esbuild；同一源码的 `docker-compose build --no-cache frontend` 通过（20 modules，1.37s），因此不把宿主权限错误描述为源码失败。
- `python -m compileall -q backend`：通过。
- `python -m app.benchmarks.cli --help`：CLI 暴露 `{mystery,romance,fantasy,realism}` 共享选择集合。
- 基础 Compose、Worker overlay、带唯一隔离卷名的 book-revision drill overlay 配置均通过。

## 固定 Book Brief 输入

- `data/r8_book_brief_mystery_v1.json`：fixture digest `5e69087786275cb86e535d4b705f567ded044bf9016fc3234e0fa4cbfcab1e7e`；新增既有物证非侵入式调查约束。
- `data/r8_book_brief_fantasy_v1.json`：fixture digest `7e8ca5f60559e98653e9e7734b7430c4d7aa16ea688465c07683ba88d9dbe009`。
- `data/r8_book_brief_realism_v1.json`：fixture digest `cd24ae347bca80f45c40cc3ede7a155928a711838a37536fc9b5657f6891e910`。
- 三份文件均由离线 CLI 确定性导出并通过生产 `NovelProjectService` round-trip；保存后 `ready_for_outline=true`、无 blocking/advisory fields、`estimated_chapter_count=20`。它们是固定输入，不是已生成小说或文学质量验收。

## 真实 Qwen 只读样本

- `data/qwen_chapter_benchmark_fantasy_short_v1.json`：机器 `pass`，3/3 场景，1237/1200 非空白字符，overall 82，7007 tokens，约 49.8s；无 Provider/解析错误或权威写入。
- `data/qwen_chapter_benchmark_realism_short_v1.json`：`review_required`，2/3 场景，1434/1200 字符，overall 85，15,769 tokens，约 90.4s；第三场因只识别“证词/隐瞒”而缺少状态变化字面证据。该报告作为失败证据保留。
- 同一 knowledge transition 增加“承诺”替代证据后，`data/qwen_chapter_benchmark_realism_short_v2.json` 为机器 `pass`：3/3 场景，1552/1200 字符，overall 85，7294 tokens，约 45.8s；无 Provider/解析错误或权威写入。
- 三份报告均 `persisted=false`、`writes_performed=false`、无人工评分。机器 `pass` 只表示当前确定性门禁通过，不等同于人工质量接受或 R8 发布 PASS。
- 已离线导出 `data/qwen_chapter_benchmark_fantasy_short_v1_blind.json` 与 `data/qwen_chapter_benchmark_realism_short_v2_blind.json`；包内不含 provider、model、机器分数、Committee 或 token，可直接进入人工盲评。
- `data/qwen_chapter_benchmark_fantasy_medium_v1.json`：机器 `pass`，3/3 场景，2224/2400 非空白字符（0.9267，高于 0.9 长度硬门），overall 85，8748 tokens，约 62.3s；无 Provider/解析错误，重复门通过，无权威写入。
- `data/qwen_chapter_benchmark_realism_medium_v1.json`：`review_required`，3/3 场景契约有效，2978/2400 字符，overall 70，29,274 tokens，约 159.5s；Draft/Rewrite 后仍出现 170 字符场景内和整章精确重复，并保留 `PACING-001`，因此重复硬门正确阻断。该结果不是契约误判，不修改门禁也不以重跑覆盖。
- 中篇两份报告同样 `persisted=false`、`writes_performed=false`、无人工评分；已导出对应 `*_blind.json`，其中现实失败样本也保留给人工校准机器硬门。
- `data/qwen_chapter_benchmark_fantasy_long_v1.json`：`review_required`，3/3 场景与长度门通过，4665/4800 字符，overall 76，43,101 tokens，约 224.8s；整章检测到 183 字符重复，arrival/reveal 场景分别检测到 180/161 字符重复。
- `data/qwen_chapter_benchmark_realism_long_v1.json`：`review_required`，3/3 场景与长度门通过，5581/4800 字符，overall 64，42,427 tokens，约 215.9s；整章重复 301 字符，arrival/crossing/reveal 场景分别重复 301/189/122 字符。
- 两个长档均无 Provider/解析错误，且在 Draft/Rewrite/Re-review 后仍被精确重复硬门阻断；这证明当前共同瓶颈是长输出的补写/改写重复，而不是长度不足或 fixture 缺词。原始失败报告不以随机重跑覆盖，对应脱敏盲评包也已导出。
- 重复拒绝首个真实探针 `data/qwen_chapter_benchmark_fantasy_long_v2.json` 命中 5 次补写重复并让最终重复门通过，但固定 3 次调用不足以补回长度；加入有界补偿后、仍暴露完整场景的 v3 命中 10 次重复和 6 次分场补偿，仍因持续回抄而长度不足。这两个中间失败样本均保留，证明不能靠无限加调用解决锚定问题。
- 收窄 continuation 为 400 字符结尾上下文后，`data/qwen_chapter_benchmark_fantasy_long_v4.json` 为机器 `pass`：3/3 场景、5263/4800 字符、overall 84、18,851 tokens、约 112.8s，仅 6 次 Draft + 1 次 Review，长度/重复门通过且无拒绝补偿或权威写入。
- 同一收窄在 `data/qwen_chapter_benchmark_realism_long_v2.json` 消除了重复，但当时仍因第一场提前出现由章节 closing/hook 暴露的“录音”而阻断；递归移除保留词来源后的 `realism_long_v3` 不再有未来词或精确重复，达到 5698/4800、overall 85，但重写后缺少第一场“欠款”状态证据，并保留 `PLOT_001`/`CHAR_002`，因此仍为诚实的 `review_required`。
- `data/qwen_chapter_benchmark_realism_long_v4.json` 暴露重写侧缺口：虽然 3/3 场景有效、9454/4800、overall 84，但整章改写后的候选仍有 4974 字符精确重复，最终硬门正确阻断；7 次 Draft、4 次 Rewrite、Review/Re-review 各 1 次共 54,594 tokens，失败报告保留。
- 加入 scene-scope 重写与单次 contract repair 后，`realism_long_v5` 只定向处理 arrival，但两次 Rewrite 均与原输入相同；最终为 2/3 场景、5076/4800、overall 82、32,197 tokens 的 `review_required`。该证据直接推动 `unchanged_rewrite` 拒绝，未以随机重跑覆盖。
- 完整场景重复与无变化改写拒绝接入后，`data/qwen_chapter_benchmark_realism_long_v6.json` 为机器 `pass`：3/3 场景、5684/4800、overall 85、34,175 tokens、累计调用延迟约 249.1s；11 次 Draft 中有 4 次 continuation 和 1 次完整场景重复候选被拒绝，1 次 Review 后长度/重复/Committee 门全部通过，无 Rewrite。该真实运行验证了完整候选重复恢复；无变化 Rewrite 因本轮未进入重写路径，由确定性回归覆盖，不能扩大声称为真实模型验证。
- 最新现实 v6 已导出 `data/qwen_chapter_benchmark_realism_long_v6_blind.json`；盲评包样本坐标一致且不含 machine score、Committee、stage metrics、Provider 或 token 元数据。所有新样本仍 `persisted=false`、`writes_performed=false`、无人工评分。

## 真实 OpenAI-compatible 只读样本

- `data/openai_chapter_benchmark_mystery_short_20260917.json` 使用 Wanapis `gpt-5.6-sol`。接口健康检查和 16-token Chat Completions 均成功，但章节第二次草稿调用超过 Cloudflare 120 秒代理读超时，报告诚实保留为 `provider_error`：1 次成功、1 次失败、5,921 tokens、约 125.7 秒累计成功调用延迟。没有权威写入。
- `data/openai_chapter_benchmark_mystery_short_terra_20260917.json` 显式覆盖为 `gpt-5.6-terra` 后 8/8 调用成功，3/3 场景契约及长度/重复门通过；但第二、第三场重复北门盘查，重写后仍有位置和事件冲突，overall 42，最终 `review_required`。该失败证据推动前一场景有界 handoff，未放宽评分或门禁。
- `data/openai_chapter_benchmark_mystery_short_terra_v2_20260917.json` 只增加前场 handoff 后取得机器 `pass`：4/4 调用成功，3/3 场景有效，1,831/1,200 非空白字符，overall 84，7,609 tokens，累计调用延迟约 54.5 秒；无 Rewrite、Provider/解析错误或权威写入。对应 blind 包不含 Provider、model、机器分数、Committee 或 token。
- `data/openai_chapter_benchmark_fantasy_short_terra_v1_20260917.json` 使用已启用 handoff 的默认 Terra 路径，但因第一场缺少被整字段过滤的停止边界而提前独自入塔，第二场又按计划过桥，最终 3/3 场景契约和长度/重复门通过、overall 42、22,765 tokens，仍诚实为 `review_required`。
- 词级脱敏和显式 stop boundary 接入后，`data/openai_chapter_benchmark_fantasy_short_terra_v2_20260917.json` 为机器 `pass`：4/4 调用成功，3/3 场景有效，1,973/1,200 字符，overall 86，8,759 tokens，累计调用延迟约 61.8 秒；第一场止于取得后续禁地线索，第二场才进入云桥，第三场再揭示龙印，无 Rewrite/Provider/解析错误或权威写入。
- 基于同一端点的直接对照，运行时默认 `OPENAI_MODEL` 改为 `gpt-5.6-terra`；`gpt-5.6-sol` 仍保留为显式可选模型。机器 PASS 只代表当前确定性和模型评审门禁通过，不等同于人工文学质量验收。
- 2026-09-17 作者完成两份 v2 blind 包人工评审：悬疑 80 分、幻想 85 分，均判定“通过”。离线 rated 报告分别记录机器 overall 84/86、machine-minus-human calibration delta `+4`/`+1`；评分合并不调用 Provider，也不写权威数据。
- OpenAI medium 首轮证据已保留：悬疑 v1 为机器 `pass`（3/3、3,118/2,400 字符、overall 86、43,622 tokens、约 159.2 秒）；幻想 v1 为 `review_required`（3/3、3,204/2,400、overall 84、61,586 tokens、约 319.0 秒）。幻想评审给出一个低置信度、非 blocking 的 `CH7-001` 节奏 finding，但省略 `scene_id`，使安全边界回退整章并执行 3 次 Rewrite，复评后问题仍在；失败报告不以重跑覆盖。
- Benchmark 现只在 scene-scope finding 的非空证据至少 12 个非空白字符、且完整证据在所有场景中恰好命中一个场景时回填 `scene_id`。短证据、歧义命中、未知坐标和 chapter/review scope 继续整章 fail closed；报告只审计 finding ID、stage、scene ID 和证据 SHA-256。唯一命中与歧义回退专项均通过，完整 benchmark 回归为 36/36。
- 幻想 medium v2 在第三个 Draft 调用遭遇第三方 `503 Service temporarily unavailable`，诚实保留为 `provider_error`（前两次成功、13,397 tokens、约 57.4 秒成功调用延迟）。唯一一次有界恢复 v3 完成全部调用，但仍为真实 `review_required`：3/3 场景、3,635/2,400 字符、overall 74、65,348 tokens、约 388.7 秒；复评指出“继承者”无来源的 major 连续性断裂、高潮后机制复述和祁夜过早点名。major finding 正确保持 chapter scope，故本轮 `finding_scene_localizations=[]`，不能宣称真实模型已验证局部定位。
- 前一增量工程门禁为 Benchmark 36/36、Backend 896/896；加入人工反馈驱动的文风契约后，当前数字更新为 Benchmark 37/37（0.869s）和 Docker Backend full 897/897（350.525s）。Frontend 本轮未修改；此前 80/80 与 bundle 证据仍有效，但不是本轮重跑结果。
- 2026-09-18 作者完成 medium 人工校准：悬疑 v1 为 81 分，机器 86 与人工差 `+5`；幻想 v3 为 72 分，机器 74 与人工差 `+2`。共同反馈是心理描写和环境氛围渲染略薄。评分已写入独立 rated 报告，原始报告和 blind 包不覆盖；悬疑达到 80 分人工线，幻想未达到。
- Writer/Continuation/Rewrite 新增 `PROSE_BALANCE_CONTRACT`：每场至少一处把外部事件转为行动的简短 POV 即时心理反应，以及一处与冲突互动的具体感官环境细节；二者必须改变注意、判断、动作或风险，禁止独立抒情、重复信息或填字数。Review 同步检查该因果作用，但不得因装饰性抒情少而机械扣分，issue evidence 必须是连续正文原句。
- 修复后的首个幻想 medium v4 探针未得到文学结论：第二个 Draft 调用遭遇 Wanapis/Cloudflare 524（120 秒 origin read timeout），第一调用成功，报告保留为 `provider_error`（14,980 tokens、约 50.5 秒成功调用延迟），无正文或权威写入。按单次验证边界停止，不再自动重试。
- 端点短连接探针恢复后执行一次有界幻想 medium v5：机器 `pass`，3/3 场景、3,570/2,400 非空白字符、overall 88、prose 92、emotion 91，8/8 Provider 调用成功，共 50,312 tokens、约 422.0 秒。初评后发生 3 次整章 Rewrite，再评无 finding；最终正文中的冷雾、桥面裂响、锁令、疼痛和心跳均会改变藏身、救人、结盟或追查决策，而非独立氛围段落。报告与脱敏 blind 包保持 `persisted=false`、`writes_performed=false`。这证明新契约至少能产出机器通过样本，但 1.49 倍目标长度和整章重写成本仍需保留，人工尚未验收。
- 作者随后完成 v5 盲评：80 分，达到人工通过线但指出两类具体问题：如“守桥人的掌心冷得像浸过河水”的搭配/比喻不够自然，以及“锁令”首次出现时缺少功能或后果上下文。评分已离线合并到独立 rated 报告，machine-minus-human `+8`；原始报告和 blind 包不覆盖。
- 已将句子搭配/比喻自然度和陌生世界观/机制/组织/器物名词的邻句解释加入 Draft、Continuation、Rewrite 与 Review 共同契约；不使用固定词表强行判错，仍由模型评审提供连续正文证据。
- v6 复测已完成且机器通过：3/3 场景、3,740/2,400 字符、overall 85、prose 89、emotion 90，4 次 Draft + 1 次 Review、14,938 tokens、约 301.5 秒，无 Rewrite。正文改用“掌心发冷”等直接表达，并在首次出现黑铜令牌时说明其通行/封桥凭证作用；报告与 blind 包保持零权威写入。作者人工评分 82 分并确认已经通顺，machine-minus-human 为 `+3`，达到 80 分人工线。

## 下一步

- Brief-to-Edition 隔离运行新增 clean52/clean53 证据：clean52 在首个 Draft 后因 SQLite/Windows bind-mount `disk I/O error` 使 embedded worker poll 停止并卡在 `retry_wait`；修复后 clean53 同一 root run 完成 3 次队列尝试、2 次重试调度并最终 `dead_letter`。三次首场 Draft 均为 Wanapis/Cloudflare 524，0 章接受、0 Edition；没有成功场景，因此没有可验证的 child scene lineage，也没有放宽质量门。
- `AsyncWorkflowExecutor` 现在对单轮 poll 异常记录 bounded 日志并继续下一轮；新增 transient heartbeat failure 回归。异步/队列专项 23/23 和 Docker backend full regression 900/900（343.275s）均通过。
- v6 人工盲评已完成并通过；下一步启动隔离 Brief-to-Edition 长篇运行。运行前必须确认使用 OpenAI-compatible provider，不复用旧 Qwen 运行器配置。
- 唯一证据定位仍待下一次真实出现同类无坐标 scene finding 时验证；不为制造该案例而随机重跑。
- 继续对既有 Qwen 跨题材盲评包进行人工评分；优先比较幻想长档 v1/v4 与现实长档 v3/v4/v5/v6，确认机器 PASS 是否对应实际可读性改善。
- 在下一次真实出现 Rewrite 的样本中核对 `unchanged_rewrite` 拒绝审计；在此之前只声明确定性契约已验证。
- 从三套固定 Book Brief 中选择一套，先分阶段完成至少一部长篇 Brief-to-Edition 无数据修补运行并保留每层接受、质量门禁和 Edition 证据，再评估正式发布条件。
