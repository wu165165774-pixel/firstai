# Roadmap 2.1 完成验收

`roadmap-go-no-go` 用于核验当前产品目标是否完成。已发布 v1.0.0 的发布决策仍由原有 `go-no-go` 保留。新门禁只读，不创建验收记录、不改小说数据库、不打 tag，也不调用模型。

## 成书预检与可选真人反馈

在冻结和三种导出都完成后，可先运行以下命令。使用包含 `roadmap-readiness.json` 的仓库路径，证据目录按成书时的路径只读挂载。命令从 backend 目录执行。

```powershell
python -m app.release_engineering.cli roadmap-check-book --repo-root .. --evidence-root <隔离证据根目录> --book-run <根目录内的成书运行记录.json>
```

预检使用正式门禁的成书校验逻辑。程序重新核算正文、核对接受来源并从冻结版重建 ZIP、DOCX、EPUB 和读者包。读者包固定样本编号和压缩参数，须与同版程序重建的文件逐字节一致。即使重新计算包内清单和外部哈希，夹入内部批注或预填评分也会被拒绝。预检不写文件、不访问 GitHub、不调用模型。

成功时输出 `scope=book_only`、`book_run` 路径及 SHA-256、冻结快照摘要和读者包摘要。真人评分可以作为后续质量迭代的可选反馈。项目负责人已选择不将其列为本次完成门槛，正式清单会记录 `waived_by_user`，不生成或推断读者评分。成书运行记录仍在写作、已阻断或文件不一致时，命令以非零状态退出。正式门禁仍需完整清单并重新校验成书。

自动任务在编译前和恢复总纲时检查作者要求覆盖报告。存在待决或冲突项时，停止下游规划，不进行自动确认。全书审读前及交付重放时仍要核实原始要求均已覆盖。

恢复规划、生成分弧、调用全书审读和重放交付证据时，按冻结简报的顺序校验要求编号、来源、原文、计数和引文。普通引文重建命中内容所在的摘录，旧版 `intent_polarity_v3` 仅认可含目标文字的原始前缀。作者层委托的路径与引文还须和已验证的 DeepSeek 设定审读回复逐项对应。审读输入省略 `all_resolved` 时核对完整明细，若明确标为未解决，仍会拒绝。

简报明确要求小名持有人与亡夫、另一人的关系时，作者提案第 16 版在同一项作者答案中逐对核对。旧提案按原授权版本解析。生成、恢复和交付重放仍要复核设定中的关系对象。审读摘要里的断言不能替代设定原文。某人与亡夫的关系不能自动归给小名持有人，未写明也不能推断两人互不认识。

当简报规定个人记忆只能由本人听见，且明确委托了台上错叫小名的谜底时，分弧还会核对相邻两章明确标号的转折。若前章同一称呼只由具名当事人在旧忆中听见，转折后果却写成另一人物首次听到，后章才由当事人公开喊出，自动流程会指出冲突。公开转述、多种来源、假设和章号不明等情形交由全书审读。生成章纲时，若空间允许，会附带后续有效分弧中明确标注章号的交接动作与后果，供模型核对物品的持有人。此提示不证明剧情已经发生。

要求覆盖校验 `intent_polarity_v8` 先定位明确的引号署名和落款。若要求出现的名称仅是更长署名的前缀，这一处不能单独证明其出现。“没有撤回”修饰该署名时，也不能据此证明或否定场所存在。句中间出现的明确“必须”或禁止用语会按其极性解析，“并非”也作为否定语境处理。完整简报要求即使含逗号也可作为精确候选证据，但仅匹配其中一段时，带句中间极性词的复合要求仍保持未解决。仍须核对独立场景、明确否定与禁止要求。

若作者要求逐章推进，Novel Plan 还须覆盖预计章数内的每个目标章。每章至少有一个带 `target_chapter` 的主线节拍，并包含 `metadata.chapter_progression`，明确变化类型、对象、变化前状态、变化后状态和原因。状态字段必须逐字出现在该节拍的摘要或目的中，变化前后不能相同，重复转移不能重复计数。缺章、目标章顺序错误、无有效状态变化或只复述 Brief 原句均保持未解决并阻止下游自动规划。这个计划级检查为每章建立可审计入口，后续章纲、正文与全书机器审读仍要核实实际推进。旧候选按当前校验器显式重新校验，旧审读记录保留原始版本。

自动流程在原有四次规划阶段尝试后，最多再给 Novel Plan 一次生成机会，且仅用于已保存 Story Bible 后至少两次生成候选并由 `BlueprintCandidateValidationError` 拒绝的情形。恢复的运行状态、失败类型、失败记录及每个被拒候选的摘要必须一致；余额不足、手动停止、无法恢复当前 revision、缺少可核验候选、非质量校验异常或状态不一致时不重试。额外机会仍经过同一完整校验器，失败后保持 `pending_novel_plan` 并停止下游生成，不接受候选、不放宽质量门，也不增加 Story Bible 以外的接受或写入权限。

R8 生成、断点恢复和自动规划验收使用同一分卷判定。未给章长时按 4,000 字计算。卷内事件与主线节拍的标题或人物名加标题完全匹配、能唯一定位到该卷和该节拍，且节拍已指定章号时，章号必须落在本卷的含首尾章范围内。恢复时先读冻结简报与保存的候选核对，冲突时不启动后续生成。已保存的审读通过结论也须重新核对分卷。重名、跨卷共用的条目和仅有片段相似的情形留给全书审读。

核对 `ending_constraint` 和 `style_guide.ending` 中要求的后续互动。若简报指定单一限知人物并明确要求该人物与师父此后相处，人物关系明确指向唯一的师父，而身份或初始状态又标明其已故，系统会在生成、接受、恢复和交付复核时拦截。涉及多位师父、回忆、假设或作者明确允许死者重新在场等情形，由语义审读判断。历史通过报告不能覆盖已查实的身份矛盾。

故事圣经审读的格式纠正不得消除同份候选中有逐字证据的 `major` 或 `critical` 问题。系统分别核对每条意见的候选引文和所引简报原文。其余字段或覆盖编号错误时，原报告依然无效，能独立核实的问题足以阻止放行。不能将其余有效片段拼成通过报告。恢复前和全书规划复核阶段会重读原始审读记录。

对明确委托作者层答案或简报已触发证据敏感审读的自动任务，恢复、全书规划复核和交付重放都须保留原始故事设定审读。有审读记录时核实一次原始回复及最多一次格式纠正，逐次检查顺序、DeepSeek 模型、简报与候选摘要、回复内容与摘要。仅第一份回复格式或引文无效且无已核实的实质问题时允许纠正。复用生成时的解析与引文校验，最终结论、摘要、发现和委托覆盖必须与保存的报告一致。缺失记录、空尝试、改变输入或只保留通过标记均不能作为凭据。无需设定审读的普通简报不补造报告。

对于包含 `author_design_version` 的原始授权，须保留规划检查点的 `author_design_calls` 和故事圣经生成结果中的 `author_design_sha256`。程序按当时的简报重建请求，逐项核对模型、输出摘要和调用顺序。自第 2 版起还要核对截断历史与对应的推理设置。第 4 版起另核对故事圣经生成记录的 `initial_reasoning_effort` 为 `none`。第 5 版按每次调用之前的提案重建重试提醒，逐次核对提示摘要。第 6 版对带有明确台下发声条件的个人记忆委托增加原话归属检查，复核最后一份提案时须使用同一规则。不得改用新协议重算旧授权。只有结构完整且与该次生成输入一致的最后一份提案可以参与成书复核。提案本身不能证明委托已履行，覆盖报告仍需逐字引用简报及最终候选。

作者层第 7 版在涉及个人记忆的误称委托中区分公开姓名、私下称呼和误认缘由。新规划的弧纲、章纲提示也要求核对人物平日所知。没有新增禁止姓名与小名重合的规则。作者指定的姓名和原定揭晓时点仍须保留。历史任务按原授权的提示版本重放。

第 8 版在作者明确委托署名问题、结尾又要求决定署谁时，另由 DeepSeek 生成 `credit_timeline`。其中 `past` 交代旧作实际落款，`opening` 说明开篇的知情范围，`ending` 写出最终决定、代价及简报指定的后续关系。重放时三项须齐全，不能用完全相同的文字重复填充。核对原始回复和提示摘要后，故事设定仍须通过独立语义审读。字段齐全不能证明人物选择合理，提案也不能作为简报证据。旧版仍按原协议重放。

新自定义自动任务在生成故事圣经时核对重复地点。缺少登记的候选保留在失败记录中，重试仍由 DeepSeek 生成。此项检查只作用于生成阶段，不追溯改写旧候选。验收仍须核对分场中的地点、时序、人物选择及其后果。自动验收与章纲生成共用同章出资归属和存款差额核查。模型写出通过结论后仍会复算可唯一识别的金额，遇到明确矛盾即停止。

对于自动成书入口产生的记录，预检和正式门禁还会读取同目录的 `authorization.json`、`blueprint.json` 和带时间戳的规划数据库。必须按成书时的原始路径只读挂载。检查会复算授权绑定、审读输入、模型及逐章引文，按原始模型回复重放已发生的局部修订，并核对最终接受版本。核验历史记录不产生新的授权。第 6 版全书审读保留第 5 版的输入、推理配置和预算要求，仍需逐弧、逐章引文与明确通过的结论。第 6 版单次修订按字段路径核对原始回复，重复键、缺少必改项或影响范围超限时均不可接受。

第 12 版全书审读明确根对象及分组的嵌套关系。不得从总评推断缺失的上游一致性结论。即使审读给出了通过结论，仍要逐章复核同一人物是否在新的分场中再次首次获知同一条消息。措辞不同和指代不明的情况须由全书审读核实。

作者提案和全书审读各有独立版本。作者提案第 10 版起，仅对简报指定个人记忆且有台下误叫小名的委托，核对 `memory_scene.mistake_cue` 与 `recognition_cue`。两段依据须不同，且都能从同一项包含人物、地点和两句原话的作者层答案中逐字找到。第 11 版按先答案、后索引的顺序请求提案。引文未核对、来源不符或语义审读未通过时不能自动接受。旧任务继续按原始版本和调用历史验证。

第 13 版在冻结章纲上按分场顺序重建跨章相同引语的对照表，绑定系统提示和审读输入摘要，保留旧版重放。通过结论须有逐章连续原文和理由。程序还会检查后章专属台词提前出现、视角人物回想起明确没听到的原话等直接冲突。审读模型的结论不能覆盖这些问题。

第 14 版在完整输入中加入可选的逐章引文索引，按对应版本重建输入和系统提示并校验各自的 SHA-256。通过时每章必须由模型给出理由和至少八字的连续原文。引文仅可取自本章的 `summary`、`opening_state`、`closing_state` 或分场的 `summary`、`purpose`。逐章核验时另查同章内多次收存同一物品而缺乏取出依据的明确情形。授权允许的一次引文复审只适用于原始未改稿、其余校验均通过的情况，保留并重放两份完整报告。不得复用其他任务的报告、修改摘录或合并不同报告的结论。

全书规划审读第 15 版要求核对人物亲历和认知来源，逐弧与逐章分别检查引文。第 16 版起，自定义自动任务生成总纲时，每条人物线的 midpoint_shift 应以“第N章”起头，使用全书范围内单一明确的阿拉伯数字章号，其他转折写入 key_turning_points。生成、断点恢复、接受和交付重放共用编译器的章号识别规则。旧授权保留原处理。章号有效不能证明情节成立。审读仍须逐人对照主线与分场，核对每个节拍是否同时落在指定故事阶段和分弧范围，弧首、弧末所在的阶段可不同。有关署名的故事还要区分落款与不同人群对署名者的认知。

第 9 版起，全书审读按每条发现的 `chapter_actions` 确定必须修改的章节，保留各处原文证据。第 10 版要求逐场核实限知视角的见闻来源，综合人物表和时间线判断作者层答案是否完整。第 11 版将每项发现归入上游或首次实际冲突的章节，逐组核查顺序、完整性和重复项。上游组非空、截断或待决均停止自动接受和修订。即使每组为空也须核实逐弧和逐章引文。重放通过结论时还会核查明确指定的单一视角及可确定的具名人物要求。第 7 版自动修订复核从原始审读重新生成逐章任务，核对请求摘要和实际变更，拒绝版本降级、漏章、越界及仅改空白的交付。任务完整性仍需独立的全书复审确认。旧记录继续使用原来的提示、修订范围和版本。

请同时保留冻结版对应的 `workflow_runs.db` 和 `novels.db`，包括各自的历史修订。初版从运行记录的存储路径读取，书级修订版从修订记录所在目录读取。预检和正式门禁均在只读事务中按冻结章节的工作流和正文版本编号逐章查询，核对作品、用户、章纲版本、实际正文、DeepSeek 模型、主审结果和委员会历史。修订版还须与各章保留的结果摘要和评分一致。缺库、缺少终版证据或任一章未达原有门槛都会停止验收。

所有使用 `authorized_auto` 的初版都会复核全书编排、逐章步骤及每章唯一的 `chapter_auto_accepted` 事件，包括使用单独 Edition 命令启动的书。复核在读取评分的同一只读事务中执行。每章最后入队的工作流必须与终稿一致。核对接受当时的授权期限、工作流、章纲和故事弧版本、终稿、九项评分与两类投影状态。过期授权按接受时间核验，不续期。请保留原始 `workflow_runs.db` 中的编排表。

局部修订以当时已经接受的正文为底稿，第一步可以是 `rewrite`。此时按历史内容哈希取回底稿和相邻前章，按任务范围重放 DeepSeek 原始替换回复、保留片段和可能的一次补写。拼回的章节必须与工作流终稿和冻结正文完全相同，仍须通过完整章节的主审和委员会审核。某个前章后来再次修订时，应保留旧版本供复核。缺失底稿、历史上下文、原始替换或审读证据时不能交付。

交付复核会重读每章主审的原始回复，将正文 SHA-256、原始评分及审读历史与冻结终稿逐项核对。主审后又改过正文、引用了旧稿评分、缺少原始回复、分数不符或实质性问题未解决时，不能交付。工作流明确记录的可选事实字段修复仍按原解析规则重放，截断的回复不能充当通过证据。

`machine_review.chapter_scores` 保留每章九项机器评分。`word_count_delta` 为冻结正文的非空白字符数减去原始 Brief 目标。`story_state` 取自冻结全书审读，检查截至终章的到期和逾期义务。若末尾章节均为 `no_change`，状态快照可停在最后一次发生变化的章节。终章本身仍须纳入义务检查。

核验程序按冻结版的 `plan_revision` 和 `snapshot_revision` 读取叙事计划及状态快照，逐章核对正文、投影、状态变更和引文位置，重建快照并重算到期义务。后续修订替换旧稿时，旧版仍须能从原始记录重建。带规划审读的全书还会从当时的全书导演规划重建叙事线、问题和伏笔。人物首次出场依据该版故事圣经、总纲和章纲的视角人物与分场角色核对。已有历史记录缺少规划审读时，`plan_reconstructed=false`，无法证明自动规划。当前只接受直接来自全书蓝图的叙事计划，另行修复过人物排程的计划须保留原记录，不能用改写来源的方式通过。

| `machine_review` 字段 | 统计口径 |
| --- | --- |
| `planning_coverage` | 从规划审读输入逐条复算要求覆盖数和总数。缺少审读时整项为 `null`。 |
| `narrative_closure` | 分开列出叙事线、问题与伏笔的计划总数、已解决或已兑现数、主动放弃数及剩余数。兑现率分母含尚未开始的项目，主动放弃不计为兑现。 |
| `compared_chapter_pairs` 与 `duplicate_chapter_pair_rate` | 按不同章节的无序组合数统计。20 章共 190 对。命中相同长段落的章节对占全部章节对的比例，任何命中仍会阻止交付。 |

比率范围为 0 到 1。分母为零时返回 `null`，例如没有规划伏笔的作品没有伏笔兑现率。登记事项完成只代表所核实的状态和原文证据一致，自动质量报告也不等同于真人评价。

自动初版的 `automatic_attempts` 从编排事件和实际工作流重算。`chapter_retry_rate` 是启动过多次工作流的章节占比，额度中断单列为 `balance_stops`。同一工作流内的改稿不计为另起一次工作流。`hard_gate_failure_rate` 是记录有硬门失败的委员会轮次占比，分母为所有已记录的委员会轮次。两项均取 0 到 1 的比值。非自动初版显示 `null`，不能据此推算零重试或零失败。

`machine_review.planning_origin` 报告规划来源。`automatic` 表示自动规划，`automatic_recovered` 包括章纲超时、HTTP 402 补足额度后恢复规划，以及第 4 版首次审读用尽推理预算且无回复后重新授权审读。`supervisor_branch` 表示另经主管授权的分支，`not_verified` 表示缺少可重放的自动规划授权。主管分支会重放原始退回意见、可能存在的首次空回复、自动修订和分组调用。每组的输入、提示、改动范围与完整合并结果均须一致。

### 怎样判断自动成书证据是否齐全

`roadmap-check-book` 可以单独核对受监督的作品和读者反馈。请另看 `automation.verified` 和 `automation.blockers`。只有自动规划的初版可直接提供完整自动成书证明。其冻结 Brief 目标和章数须与规划审读输入一致，运行记录的封存摘要、授权范围、版本和工作流绑定须相符，`verified_auto_acceptances` 必须覆盖每章。主管分支、无法核验规划来源、另行决定的重写及书级修订均单列。编排事件里的重写决定计入 `automatic_attempts.reviewed_redrafts`，删除运行摘要中的决定不会改变核验结果。允许经核验的技术恢复，`automation.recovery_recorded=true` 时不可声称一次连续跑完。

若反馈针对自动初版的后续修订，保留同一目录中的各版封存记录、导出文件、工作流库，以及每项修订的 `*_decision.json`、`*_record.json` 和 `*_accepted.json`。程序沿 `revision_origin` 逐版核对文件摘要、同书授权、修订批准与下游连续性，并复核各版成书结果。初版的证明单列在 `automatic_baseline`。修订版的 `verified_auto_acceptances` 保持为 0。正式组装和最终验收要求 `automation.verified` 或同书初版的 `automatic_baseline.verified` 为真。两者均缺失时，已通过的导出检查和机器评分仍可查看。

对从整章检查点续跑的自动任务，核验还会沿数据库中的父子关系检查原稿、原始审读回复和退回意见。修订用尽后，若主审拒绝且问题有正文原句支持，原稿仅靠重新打分不能通过，改动空白也无效。中间发生调用失败不会清除同稿退回记录。发生这种情况时保留原稿和审读历史，对修订后的正文重新审读。只有模型调用或格式解析失败，没有有效退回意见时，允许从原稿重新审读。

输出的 `machine_review` 列明核验章数、九项机器分均值、最低章节总分、最低单项分和重复段落检查结果。门槛判断使用原始分数，全书均分沿用书审的四位小数精度。跨章重复检查按书审规则核对去空白后至少 80 字符的相同段落。若没有真人反馈，正式结果会明确列出豁免，不会伪称有人类评分。

## 可选的真人反馈

本次完成验收已由项目负责人豁免真人盲读评分，不要求安排读者、提交评分或组织者评分核验。下列工具仅适用于未来主动收集的反馈。

若项目之后决定收集真人反馈，组织者可按 [全书盲读流程](R8_QUALITY_ACCEPTANCE.md) 将读者提交的原始评分与本版读者包和内部映射合并，再离线核验。该反馈可用于后续迭代，不影响当前豁免记录，也不能覆盖自动质量门或正文中的阻断问题。

```powershell
python -m app.release_engineering.cli roadmap-check-book --repo-root .. --evidence-root <隔离证据根目录> --book-run <成书记录相对路径> --merged-review human/merged-review.json
```

程序重新核验成书和读者包，再用原始评分重做合并，核对章节引文、版本绑定、阅读声明和既有数值门槛。若提供反馈，已有评分和组织者核验门仍完整生效。

若将真人反馈作为后续正式证据，组织者需独立核实读者身份、独立性、全书阅读情况及所有阻断问题，并保留原始评分与裁定依据。预检不会生成声明或代签。

| 字段 | 来源 |
| --- | --- |
| `format`、`format_version`、`roadmap` | 分别为 `novelforge-roadmap-human-review-verification`、整数 `1`、字符串 `2.1` |
| `source_commit` | 本次发布提交的完整 SHA |
| `edition_id`、`edition_snapshot_sha256`、`reader_packet_sha256` | 本次预检输出的同名字段 |
| `human_rating_sha256` | 预检输出中 `human_review.human_rating_sha256`，区别于合并文件摘要 `merged_review.sha256` |
| `independent_reader_confirmed`、`full_book_read_confirmed`、`blocking_findings_adjudicated_clear` | 组织者核实后逐项作出的布尔声明。三项均须为真才能通过 |
| `result` | 组织者最终结论。只有 `PASS` 可进入正式验收 |

## 证据根目录与清单

所有完成证据必须位于显式指定的隔离根目录下。R8 运行记录含 `/app/data/...` 路径时，校验容器应使用相同的挂载路径。根目录须包含以下结构的 `roadmap-2.1-acceptance.json`：

```json
{
  "format": "novelforge-roadmap-completion-evidence",
  "format_version": 2,
  "roadmap": "2.1",
  "source_commit": "<full 40-character commit SHA>",
  "book_run": {"path": "r8/run.json", "sha256": "<64 lowercase hex>"},
  "human_review": {"status": "waived_by_user", "waiver": "project_owner_opt_out"},
  "engineering": {
    "migration": {"path": "engineering/migration.json", "sha256": "<64 lowercase hex>"},
    "rollback": {"path": "engineering/rollback.json", "sha256": "<64 lowercase hex>"},
    "recovery": {"path": "engineering/result.json", "sha256": "<64 lowercase hex>"}
  },
  "release": {"path": "release/acceptance.json", "sha256": "<64 lowercase hex>"}
}
```

产物路径可以相对证据根目录，也可以是解析后仍位于该目录内的绝对路径。校验会读取清单、核对每个引用产物的哈希。哈希不符、文件缺失、路径或符号链接越界、重复 JSON 键，以及发布源码未提交，均阻断完成结论。

## 校验范围

- Brief 原始目标与已接受 Edition 均不少于 80,000 字；完整规划章节均已接受，Book Review 为 pass 且无 blocking findings，Edition 已冻结。冻结正文的非空白字符计数须与报告一致。
- 文本提供方与模型为 DeepSeek。已接受 Blueprint 与冻结 Brief 的来源一致。先核对 ZIP、DOCX、EPUB 的字节数和 SHA-256，再从 ZIP 的 `edition.json` 读取冻结版本，核对审核快照、逐章正文哈希、稿件版本、工作流来源和双投影。离线重新渲染并逐个比对包内文件，允许压缩率和文件时间戳不同。DOCX 与 EPUB 还须通过包结构校验。
- 真人盲读评分已由项目负责人豁免。清单必须明确记录 `status=waived_by_user` 与 `waiver=project_owner_opt_out`。若选择提交反馈，则必须同时提供可重放的合并评分和组织者核验，仍按既有完整阅读、分数、引文和问题裁定门槛验证。豁免只影响真人评分证据，不影响自动书级审读、自动接受记录、连续性硬门、导出、迁移、回滚、恢复或发布校验。
- 迁移证据须实际升级到当前 schema、保留既有行且重复升级幂等。迁移、回滚、恢复均绑定同一发布提交，声明 `production_written=false` 且源文件未变。回滚须实际恢复、清单哈希一致、备份复核有效；恢复不得调用文本模型，临时服务须停止。
- 预演和正式门禁逐库比对升级前、升级后和重复执行后的状态，检查数据库清单、目标版本、结构约束和迁移日志。回滚须与升级使用同一备份，复核文件数与恢复数量必须一致，回滚后的各库状态须恢复到升级前。当前备份须包含规划库，重启后应读到恢复的规划运行编号。组织者三项见证须使用 JSON 布尔值。
- 当前应用版本的发布记录须为 PASS，包含 Hosted CI/Release 的运行编号、发布地址及源码、镜像、校验和资产。`roadmap-go-no-go` 会对仓库 `origin` 对应的公开 GitHub API 做只读现场核验：tag 必须解析到指定提交；独立的 CI 与 tag-push Release workflow runs 必须成功且提交一致；Release URL、三项上传资产的 SHA-256/大小/下载地址必须匹配 GitHub；下载的 `SHA256SUMS` 必须匹配源码包和镜像。仅填写 PASS、run ID、HTTPS URL 或资产名不足以放行。当前远端仓库为公开仓库，无需发送凭据；私有仓库尚不支持该校验。网络不可用/API 限流/证据不符均 fail closed。CI 与 release tag 均须绑定指定提交；该提交必须是干净的当前 HEAD，具有对应 `v{version}` tag。

现有 v1.0.0 tag 和 Hosted Release 是不可变的历史记录。因此 Roadmap 收口需要另行规划新发布版本/tag；本门禁不自动选择或修改版本号。当前真人评分豁免已由版本 2 的 readiness contract 明确记录。

门禁会从已核验的读者包、组织者映射和原始评分字段重新运行合并器，核对每一条阻断引文对应的章节和原文，以及整份合并结果。请保留合并器输出的全部字段，包含小说 ID、版本号、独立性与裁定状态。修改摘要无法代替原文核对。

## 隔离恢复和版本核对

在独立的 `r8_` 工作目录中准备已停止写入的副本和旧版备份。使用 `python -m scripts.r8_isolated_recovery_drill`，提供绝对路径 `--data-parent`、`--root`、`--blueprint-db`、`--legacy-backup`、`--output`，以及这份规划的 `--novel-id`、`--run-id`、`--user-id`。输出目录必须尚不存在。运行环境应断网，允许容器内本机回环。临时服务只读取健康状态、提供方配置和恢复后的规划。

实际还原、重启、升级和回滚都通过，且源库与源码指纹均未变化后，才生成 `migration.json`、`rollback.json` 和 `result.json`。三者必须绑定同一 `source_snapshot_sha256`、`backend_source_sha256` 和 `release_backend_sha256`。前一个源码指纹覆盖工作区内全部后端应用与工具脚本，后一个按发布包范围筛选，供核对源码与交付镜像。两者都包含实际用于安装依赖的 `requirements.lock`、Dockerfile 和构建排除规则。

只挂载 backend、Git 不可用或工作树有未提交改动时，输出包含 `rehearsal_only=true` 和 `source_commit=null`。正式验收需在同一干净发布提交的完整仓库里从 backend 目录运行，设置 `GIT_OPTIONAL_LOCKS=0` 并将输出写到独立数据卷。不能将预演结果手工补写为正式发布证据。

### 完成顺序

收口需要先有干净来源提交，因为正式 10E 旅程必须绑定该提交；旅程通过后，使用 `promote-10e-acceptance` 将隔离运行记录登记到 `data/sprint10e_acceptance.json`，并建立只包含这项验收记录变化的后续版本提交。然后在该后续提交上运行稳定版本地 `go-no-go`，并从同一提交实际执行正式隔离迁移、恢复与回滚演练。该提交通过本地门禁后，获授权推送以运行 Hosted CI，再创建对应版本 tag 触发 Hosted Release；收集可验证的远端证据、组装清单，最后运行 `roadmap-go-no-go`。本地 `go-no-go` 的 `local_decision=go` 与 `distribution_decision=pending_hosted_release` 只表示可进入远端发布阶段，不表示 Roadmap 2.1 已完成。

项目负责人已更新 `AGENTS.md`，明确授权为正式 10E 和 Hosted CI 建立分阶段的本地来源提交。该授权只覆盖文档规定的本地来源提交与验收证据登记提交。两项本地提交均通过本地门禁前，不 push、不打 tag、不创建或发布 Hosted Release。现有断网书级验收、回归和隔离演练不能替代这两项提交及最终提交上的正式证据。

任何推送、创建远端 tag 或正式 Release 都属于外部发布动作，须按项目负责人的明确授权执行。不得将本地预演或隔离 10E 记录改写为正式证据。

## 从成书中断处继续

使用 `scripts/run_r8_isolated_edition.ps1` 时始终指定 `-DataDirectoryName`、必要的 `-DataSubdirectory` 和 `-BlueprintEvidencePath`。加 `-PreflightOnly` 只检查宿主路径和参数。指定 `-RunnerImage` 可在一次性容器内运行，源码只读，只挂载所选工作目录作为可写业务数据卷。

- 普通中断用 `-ResumeEvidencePath` 指向原来的非终态 JSON，保留完整相对路径、授权、规划、幂等键、章节范围和推理设置。
- 已封存的阻断终态通过 `-RecoverySourcePath`、`-RecoverySourceSha256`、`-RecoveryExpectedRevision`、`-ConfirmTerminalRecovery` 派生新的检查点。这一步不调用模型。原终态保持不变，新的路径为 `evidence/edition_recovered_<父文件哈希>.json`。普通状态修复要求编排已按领域流程回到 ready。
- 明确驳回重写时，另行保存与原稿、引用、根任务、次数和授权绑定的决定 `evidence/redraft_<决定哈希>.json`，格式由 `app.orchestrator.redraft` 定义。准备和首次恢复均须提供相同的 `-RedraftDecisionSha256` 和 `-ConfirmRedraft`。入队后再恢复无需重复消费决定。审稿时的人物字段合并异常仅允许独立审核过的一次空死信恢复，必须核对出错任务和修复后的源码哈希。两类决定均不授予正文通过资格，也不能作为独立读者盲评。

### 尝试额度尚未用完时的退稿

若工作流因专项审读要求人工裁决而停止，普通重试仍会被拒绝。在自动接受授权有效、编排已失败且原额度尚有剩余时，获授权的编辑可用 `reject_review_within_budget_once` 明确退稿。决定须绑定终态文件、原稿、完整工作流结果摘要 `rejected_result_sha256` 和审读中的主要或严重问题原句。完整结果使用 `app.workflows.length_edit.result_digest` 计算。主审必须明确退回，委员会必须要求复核，原句须能在保留稿逐字找到。无法定位的引文不能作为此次退稿依据。

使用上面的终态派生和首次恢复步骤。决定仅授权同一章纲下一次重新生成，沿用原工作流根任务和累计额度。它不能增加额度、改判原审读、直接通过正文或重复授权。同一决定再次提交只识别已入队任务。原额度耗尽后的决定仍走各自的校验。审核事件和派生记录均保留，成书预检会将此类运行列为 `reviewed_redraft`，不能作为无人干预的自动初版。

## 准备有 Git 的核验环境

运行镜像中没有 Git。需要检查提交、标签和工作树时，在仓库根目录使用含 Git 的隔离测试镜像，并直接加载只读检出的源码。先用 `docker-compose -f docker-compose.test-isolated.yml build backend` 准备本地镜像，已具备与当前依赖一致的测试镜像时可以复用。证据目录须独立于跟踪的源码。以下 PowerShell 变量由后续三个命令共用。

```powershell
$commit = (git rev-parse HEAD).Trim()
$image = 'novelforge-backend-test:local'
$hostEvidence = (Resolve-Path -LiteralPath 'data/<隔离证据目录>').Path
$root = '/app/data/<成书时的容器内目录>'
$shared = @('--repo-root', '/workspace', '--evidence-root', $root)
$proof = @(
  'run', '--rm', '--read-only', '--tmpfs', '/tmp', '--tmpfs', '/app/logs',
  '--tmpfs', '/app/data', '--tmpfs', '/workspace/backend/logs', '--tmpfs', '/workspace/backend/data',
  '--mount', "type=bind,source=$PWD,target=/workspace,readonly",
  '-w', '/workspace/backend', '-e', 'PYTHONPATH=/workspace/backend',
  '-e', 'PYTHONDONTWRITEBYTECODE=1', '-e', 'GIT_OPTIONAL_LOCKS=0',
  '-e', 'GIT_CONFIG_COUNT=1', '-e', 'GIT_CONFIG_KEY_0=safe.directory',
  '-e', 'GIT_CONFIG_VALUE_0=/workspace'
)
$writeEvidence = @('-v', "${hostEvidence}:${root}")
$readEvidence = @('-v', "${hostEvidence}:${root}:ro")
docker @proof --network none $image git rev-parse HEAD
```

宿主目录名与历史挂载路径可能不同。修订版若继承了原书的绝对路径，`$root` 必须使用成书记录中的原始路径。先核对容器输出的提交与 `$commit` 相同。仓库保持只读。下列命令只在需要创建新证据时单独开放证据目录写入，不向容器传递生产凭据。

## 收集 Hosted Release 证据

当前版本的干净 tag checkout 已有成功的 CI 与 tag-push Release 后，可用 `roadmap-collect-release` 从公开 GitHub API 收集并写出 `release/acceptance.json`。命令会核对本地 HEAD/tag、两个 workflow run、远端 release、资产 SHA-256/大小/下载地址和下载后的 `SHA256SUMS`；任一事实无法核验即失败，不覆盖已有文件，也不改仓库或小说数据库。它不创建 tag、不触发 workflow、不替代最终 `roadmap-go-no-go`。

```powershell
docker @proof @writeEvidence $image python -B -m app.release_engineering.cli roadmap-collect-release `
  @shared --commit $commit `
  --ci-run-id <successful-ci-run-id> `
  --release-run-id <successful-tag-release-run-id>
```

CI 与 Release run ID 必须分别来自该提交的 `.github/workflows/ci.yml` push run 和对应 `v{version}` tag 的 `.github/workflows/release.yml` push run。不要手工把失败或尚未完成的 run 标为 PASS。

当前真人评分已按项目负责人决定豁免。自动质量门和所有工程、发布证据仍必须通过。若后续补充真人反馈，组织者核验属于人工见证，不能由模型代填。

## 自动整理正式清单

使用同一干净的发布提交和证据挂载。此步骤需要联网核实 GitHub 发布。

```powershell
docker @proof @writeEvidence $image python -B -m app.release_engineering.cli roadmap-assemble `
  @shared --commit $commit `
  --book-run <成书记录相对路径> --drill-dir <正式演练输出目录相对路径>
```

`--drill-dir` 直接取演练输出的 `migration.json`、`rollback.json` 和 `result.json`。后者对应清单中的 `recovery`。默认记录真人评分豁免并读取 `release/acceptance.json`。如果选择提交有效真人反馈，同时提供 `--merged-review` 和 `--organizer-verification`，两者缺一都会拒绝。

命令会一次列出缺少或越界的输入，证据齐备后先在内存中运行正式验收，再复核七个文件的摘要。只有全部通过才以独占方式创建 `roadmap-2.1-acceptance.json`，已有清单不会被替换。输出 `assembled` 及文件摘要。随后用只读门禁独立重验，最终决定以该命令的 `decision` 为准。

```powershell
docker @proof @readEvidence $image python -B -m app.release_engineering.cli roadmap-go-no-go @shared
```

该一次性命令以只读方式挂载仓库和证据，不启动依赖服务，不调用文本模型。收集、组装和最终核验都会检查应用、包和锁文件版本一致，并在访问 GitHub 前后各核对一次 HEAD、标签和工作树。所有证据定稿后再执行。

阈值固定在 `roadmap-readiness.json`，由 `backend/app/release_engineering/roadmap_readiness.py` 执行。本门不替代全量回归、Compose 校验、`git diff --check`、原有发布 Go/No-Go，以及真实迁移/回滚/Hosted Release 演练。
