# 完整书稿的隔离书修

## 从自动成书目录制作修订副本

对于 `run_r8_autobook.ps1` 产生的书，复制已停止写入的完整 `r8_book` 到隔离目录，保留包括 `authorization.json`、`blueprint.json`、`edition.json`、带时间戳的蓝图库、其他数据库和索引在内的原始文件。在容器内仍挂载到原记录绑定的路径。在副本中单独创建 `revision_origin.json`，写入父记录的 `parent_sha256` 和 `purpose=isolated_book_revision`。原成书授权只用于核实出处，不授予改稿权。

若完整编排因书审字数问题停止，在副本中运行 `scripts.r8_book_revision` 时使用 `--autobook --checkpoint edition.json`，仍须通过现有适用范围和候选审批检查。已冻结的长篇需要局部修订时，按下文使用 `scripts.r8_revised_edition`。两条路径都会核对规划审读输入、实际接受的规划及各阶段 DeepSeek 来源。原有 `evidence/` 布局保持兼容。

## 先在写作时检查跨章衔接

当章纲要求沿用已登记的同一场次，或明确承接前章唯一一次播放时，单章质量门和整书审核共用时段核对规则。单章失败原因会给出前章、原文段号、本章段号和两处时间。只比较已接受稿中的可核实信息。备选时间、已明确改期的活动、与活动无关的时钟描写仍由评审结合上下文判断。

## 处理自动书审未发现的编辑问题

整书审核通过后，若编辑核实两个章节存在具体矛盾，可通过现有 `POST /{novel_id}/book-review/revision-branches` 提交 `BookEditorialRevisionRequest`。请求带当前 `snapshot_token`、`expected_project_revision`、目标 `chapter_number`、核实后的 `observation`、修订要求 `instruction`、`idempotency_key` 和 `citations`。每个引用包含章号 `chapter_number`、从 1 起算的非空段号 `paragraph` 和 8 至 240 字的连续原句 `quote`。在章内须能唯一定位，按章和段升序排列，至少包含目标章与另一章。模型提出的推断需要复核说话人、时间、材料和语境，不能把片段索引当成段号。

分支保留引文、来源修订和摘要，类型为 `editorial_cross_chapter`。原书审结论不变。原有的 `finding_ids` 请求仍须引用当前书审的真实发现，两种请求分开使用。进入工作流时沿用下文的局部修订设置。省略 `book_revision_passages` 时，系统按目标章的引文自动选段并采用各段原长度作为建议预算。其他章节只用于核对。手工指定范围也只能逐段覆盖相同的段号。任务生成、导入和接受时均核对引文来源及范围。接受前仍需核实整章评审和原文接缝。

## 从已冻结版本复核多次修订

使用 `scripts.r8_revised_edition` 检查在独立副本中完成的局部修订。保持父版路径和存储绑定，保留父版封存 JSON、已接受蓝图、所有数据库和索引，另存 `revision_origin.json`，字段为父文件的 `parent_sha256` 和 `purpose=isolated_book_revision`。每次采纳记录按同一前缀保存工作流结果 `_record.json`、复核决定 `_decision.json` 和实际接受修订 `_accepted.json`，格式见脚本的 `decisions`。同一轮每章只允许一次接受，多轮修订各自绑定上一冻结版。

在隔离容器的 /app 下执行，`--accepted` 后按实际接受顺序列出前缀。先运行 `check`，再以返回的 `verified_sha256` 运行 `freeze`。

```sh
python -m scripts.r8_revised_edition check --parent "$parent" --sha256 "$parent_sha" --accepted "$first" "$second"
python -m scripts.r8_revised_edition freeze --parent "$parent" --sha256 "$parent_sha" --accepted "$first" "$second" --verified-sha256 "$verified_sha"
```

检查会重放各次实际使用的上下章来源，复算全书每章的评审、事实与故事状态投影，并要求每个修订分支的下游检查覆盖到末章且快照一致。冻结命令再次核验同一摘要，通过 Edition 服务生成新版及独立的三种导出和读者包。不会重开原编排。最后运行 [成书预检](ROADMAP_2_1_ACCEPTANCE.md)。新版本须重新盲读，已有机器审读或前版评分均不能代替。

## 已接受章节的局部连续性修订

当书审发现已登记时段冲突等连续性问题，在隔离副本用 `BookRevisionBranchService.create` 和 `execution_plan` 取得可执行的候选任务。保留旧版、既有失败记录、全书审核发现与下游影响清单。通过 `prepare_workflow_request` 校验任务绑定，调用 `enqueue_task` 提交候选。任务指令、用户、章纲及其版本必须与分支一致。使用配置的 DeepSeek，设置 `auto_rewrite=false`、`max_revision_rounds=0`、`require_all_issues_resolved=true`，总分和单项门槛至少为 80 和 70。只做一次局部改稿，禁止回退到整章重写。

使用 `metadata.book_revision_passages` 指定编辑范围。以下片段只展示字段结构，示例段号和预算需按实际稿件确定。

```json
{
  "task_id": "<task.task_id>",
  "sha256": "<task.source_content_hash>",
  "supplement_once": true,
  "spans": [
    {"start": 7, "end": 8, "aim": 160, "objective": "核对已登记的时间与到场人，保留原有授权范围", "reconstruct": true}
  ]
}
```

段号按接受稿非空行从 1 起算，闭区间须有序且互不重叠。至少一半原文按非空白字符计须保留，其他段落连同分隔符逐字保留。`aim` 是每处替换后的建议字数。只根据前文和任务重建明确有误的段落时可设 `reconstruct=true`，否则向写作模型展示该段原文。可用 `excluded` 指定各段不得重复的错误表述。生成内容只能来自模型。程序校验回复的唯一键、范围、正文和拼合后长度，不能通过调整原稿哈希或删除历史任务重试。

`supplement_once` 默认为关闭。明确打开后，只有结构完整而合计字数不足时才补写一轮。程序按篇幅缺口选取少数低于目标的段落。补写不能更改其他键，不能缩短任何被选段落。任一步未通过都保留原始回复，不进入自动重写。成功拼回后对完整正文重新执行章审与委员会检查。导入及接受阶段分别用原稿、相邻接受稿摘要和模型原始回复重放。局部修订不授予采纳权限。采纳后须重查受影响的全部后文、事实和故事状态投影，重新书审，再决定是否创建新版。原冻结版不得替换。

如果已过工作流质量门的候选经复核仍有个别问题，可在新请求的 `book_revision_passages` 内提供 `retain`，包含旧工作流 `run_id`、完整结果的 `result_sha256` 和要保留的首段号数组 `starts`。只允许引用同一任务、同一原稿、同一模型下直接生成的一份候选。保留段的整个范围和要求须逐项相同，段号升序、不重复，至少留一处重新生成。不接受调用方提交的正文。系统从工作流库取回原回复并重放，相邻稿件有变化、已失败的候选、嵌套引用、输出试图覆盖保留段时都会拒绝。复核意见和最终采纳决定应另行与对应候选摘要一起留档。

## 全书超长章节的隔离精简

仅用于全部章节已经接受、编排已完成、整书因超长章节停在 `terminal_book_review_not_pass` 的 R8 样本。使用已有的书修分支、工作流、Manuscript、接受后行动和 Edition 服务。它不会修改原书、解除原编排的冻结条件、变更章节规划或向外发布。

## 准备和生成

PowerShell 在仓库根目录运行。通过参数传入已验证的终态文件名和 SHA-256。书目录相对于仓库的 `data`。默认使用固定的隔离镜像。模型取自 `backend/.env` 的 `DEEPSEEK_MODEL`，并须与原样本一致。

```powershell
$parameters = @{
    BookDirectory = $relativeBookDirectory
    Checkpoint = $terminalFileName
    TerminalSha256 = $verifiedTerminalSha256
}
& ./scripts/run_r8_isolated_book_revision.ps1 -Mode prepare @parameters
& ./scripts/run_r8_isolated_book_revision.ps1 -Mode generate @parameters
```

准备阶段在新的 `data/r8_book_revision_<终态摘要>` 中核实数据库、索引和证据副本，容器断网。仅当以原有接受记录、投影、审核和尝试账本重建的书审与原报告一致，且所有任务都是超长精简时，才允许生成。遇到其他问题要保留报告，不能只挑字数项通过验收。

每项任务使用一个幂等键，限一次队列领取。生成仅产生候选。重复调用同一命令复查已记录任务，不会替换失败的任务。正文以接受稿为准，手稿和原审的事实、状态引文逐字保护。模型重新审读完整候选。主审与委员会各项不得低于原稿。导入和接受时均重算非空白字数，校验已接受基线、评分、引文与版本。任一项未通过时，保留 `revision_review_required` 和原文，不能执行接受。

## 采纳、重查与冻结

由获得授权的决策者复核 `revision_candidates_ready` 对应的候选正文、依据和结果。精确绑定书修日志的文件 SHA-256，不能使用原终态摘要代替。原始编排的授权不覆盖书修接受，接受后行动也没有采纳正文的权限。

```powershell
& ./scripts/run_r8_isolated_book_revision.ps1 -Mode accept @parameters -ApproveCandidatesSha256 $reviewedSnapshotSha256
```

同一份批准快照用于中断恢复。书修接受记录单独保存，原编排接受历史保存在 `book_revision.original_acceptances`。每次重新评估后的执行动作单独绑定当前分支、计划与摘要。逐章核对事实和状态投影，检查从最早修订章到末章的连续性，重做全书审核。达到 8 万非空白字符且通过全部检查后才能冻结。导出 ZIP、DOCX、EPUB 并校验内容后，才在隔离目录中生成读者包与组织者文件。

读者包仅用于独立真人盲读。组织者映射不得交给盲读者。书稿通过不代表已取得读者评分、主机 CI 或发布证据。
