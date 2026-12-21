# R8 长篇质量验收协议 v1

本协议在新的 DeepSeek 长篇正文生成前固定，适用于 Roadmap 2.1 的完整 Brief→Edition 发布基准。真人盲读评分曾是基准的一部分，现已由项目负责人豁免，完成验收不要求安排读者或收集评分。历史单章评分、短篇 Edition、单元测试或虚拟主管意见均不能替代本协议其余证据。题材、原始目标字数与必答中心问题由运行前冻结的 Book Brief 确定，不能在失败后缩短作品来取得长篇通过。

## 三类结果分别记录

1. 流程结果：冻结 Brief、完整蓝图、授权、逐章候选与修订、接受、投影、Book Review、Edition 和导出之间的 revision/hash 链完整。由既有领域 API 接受，保留失败和重试，不直接修补数据库或手工改写模型正文。
2. 自动评分结果：全部章节通过现有质量门；Book Review 为 pass，无 blocking 连续性、stale 来源、未完成投影或到期未兑现义务。按运行前目标记录全书字数偏差、硬门失败率、重试率、逐章质量分布、跨章重复及线程回收情况。某项分数较高不能抵消另一硬问题。
3. 人工质量结果：Roadmap 2.1 原包含独立真人盲读评分。项目负责人已豁免本次评分，不要求安排读者或组织者评分核验，正式清单明确记录 `waived_by_user`。后续收到的真人意见可用于质量迭代。模型、项目主管和自动脚本不能代填真人评分。

## 盲读范围与隔离

若之后主动收集真人盲读反馈，读者应未参与该书生成、规划批准和模型评审，并完整阅读冻结 Edition。读者包只含正文、必要的阅读说明和不透明样本标识，不附模型名、机器分数、主管结论、推理答案、大纲或其他读者评分。组织者另存 Edition ID、accepted revisions、正文 hash、导出 hash、协议版本及读者包 hash 的映射。本次项目验收只核对这些材料与 Edition 的来源和内容绑定，不要求实际分发读者包。

完整阅读后才能给全书因果、连续性和阅读意愿评分。只读开篇或抽查章节的意见单独记为局部反馈，不推断全书通过。发现可能阻断的问题须指出章节、可识别原文和读者所见冲突；组织者用冻结正文核对来源，不能直接删除问题或修改原评分。

### 冻结 Edition 盲评工具

`backend/scripts/r8_edition_human_review.py` 提供离线 `export` 与 `merge` 两个子命令，不初始化 Provider、不调用任何模型，也不写小说数据库。所有输入/输出路径必须位于显式 `--data-root` 之下；导出时数据库以 SQLite read-only/query-only 打开，只接受 Book Review `pass` 的 frozen Edition，并校验章节连续坐标和每章正文 hash。

在拥有完整、已接受且 Book Review 通过的隔离 Edition 后执行：

```powershell
docker-compose exec -T -w /app backend python -m scripts.r8_edition_human_review export `
  --data-root /app/data/<isolated-root> `
  --database /app/data/<isolated-root>/novels.db `
  --novel-id <novel-id> `
  --edition-id <edition-id> `
  --output-dir /app/data/<isolated-root>/human-review/r1
```

### 离线阅读与评分

作品资料只交付通过预检的 `reader/reader_packet.zip`。组织者单独保管 `organizer/organizer_mapping.json`。读者可填写包内的 `rating_template.json`，也可用不含书稿的通用 [离线阅读页](reader.html)。阅读页单独保存，无需将它放进读者包。不要改动压缩包。

1. 解压读者包。用新版 Edge 或 Chrome 从本地打开 `reader.html`，选择直接包含 `packet_manifest.json` 的目录。页面逐个检查文件和空白评分模板，无需启动服务或登录。文件清单校验只能说明所选文件彼此匹配，原包来源仍由组织者核对。
2. 在目录中切换章节。可选中正文后点击“记录问题”，填入发生冲突的原因。返回阅读时会保留本页记录。页面关闭或刷新会丢失未导出的内容。
3. 分次阅读时可在页首选择“保存笔记”。把 `notes-*.json` 保存在读者目录之外，自行保管其中的原文和意见。下次打开同一读者包后选择“载入笔记”，可回到上次的章节，继续填写问题和感受。只允许载入同一样本、相同清单的笔记，页面已有填写内容时不会覆盖。笔记不含读者代号、评分或声明，不能用于合并评分。
4. 完整读完后，独立填写总分和七项分数。符合条件的读者自行勾选两项声明。点击“保存评分文件”下载 `rating-*.json`，再将原件交给组织者。页面不会上传文件、推断评分或代替组织者裁定。

### 组织者合并

组织者将评分文件放回同一隔离根，在下列命令的 `--rating` 参数中使用实际文件名。

```powershell
docker-compose exec -T -w /app backend python -m scripts.r8_edition_human_review merge `
  --data-root /app/data/<isolated-root> `
  --packet /app/data/<isolated-root>/human-review/r1/reader/reader_packet.zip `
  --mapping /app/data/<isolated-root>/human-review/r1/organizer/organizer_mapping.json `
  --rating /app/data/<isolated-root>/human-review/r1/reviewer-rating.json `
  --output /app/data/<isolated-root>/human-review/r1/merged-review.json
```

合并器核对 packet/mapping/Edition hashes、样本编号、七项评分范围与阻断问题引文是否确实存在于所指章节；输出为 create-only 的独立审计文件，不覆盖原始评分或绑定文件。工具仅标注数值阈值结果；读者独立性与阻断问题仍待组织者核验，`release_decision` 固定为 `pending`，不能凭评分 JSON 自动放行。

收到评分后，可用 [成书及盲读预检](ROADMAP_2_1_ACCEPTANCE.md#收到真人反馈后先核对评分) 中的 `--merged-review` 对照本次冻结版离线复核。该步骤无需准备发布清单，组织者仍须独立核验。

R8 隔离 Brief-to-Edition runner 在完整流程通过 Book Review、冻结 Edition 并完成 ZIP/DOCX/EPUB 格式导出后，会先按 runner checkpoint 逐项核验三种导出文件仍存在且 SHA-256 一致，再生成并核验同版读者包和 organizer mapping。这些文件用于冻结 Edition 的来源与内容绑定，不表示已经完成真人评分，也不要求实际安排读者。输出采用原子目录发布；如果进程在冻结后中断，恢复时会用既有 sample ID 重算并逐字节核验，只有内容完全一致才复用，导出缺失/漂移、读者包冲突或损坏均 fail closed。包状态可记为 `pending_reader`，不阻止本项目已豁免评分后的自动验收，也不会改变 Edition 内容或 runner 的流程/自动质量结论。

## 可选的整书连续性复核

在成书预检通过后，可对同一冻结版额外调用一次配置的 DeepSeek 进行辅助审读。该审读是可选质量反馈，不能代替自动质量门，也不构成真人评分。经授权使用文本服务的隔离运行可从 backend 目录执行以下命令。保持运行时原有挂载路径，确保 `--root` 是 `--data-parent` 下的绝对 `r8_` 子目录。

```powershell
python -m scripts.audit_edition_continuity_deepseek --repo-root .. --data-parent /app/data --root /app/data/r8_example --book-run run.json
```

已有报告可在只读、断网环境复核。多份不同的报告可重复指定 `--continuity-audit`。命令从已核验的读者包重建所有片段编号，核对成书记录、冻结快照、文本输入、提示版本、DeepSeek 原始回复、覆盖次序和每处引文。模型没有看到章纲、分数或既有裁定。审读和写作可使用同一模型，独立性仅指单独请求及仅提供正文。重放只能证明保存的记录与引文一致，不能证明模型的推论正确，也不能为真人评分或发布背书。

```powershell
python -m app.release_engineering.cli roadmap-check-book --repo-root .. --evidence-root /app/data/r8_example --book-run run.json --continuity-audit continuity_audit/<报告文件名>.json
```

输出的 `continuity_audits` 只包含记录引用、摘要及数量。重复回复、未知提示、未验证报告、错误片段、改动的回复或引文均会被拒绝。审读意见另行对照前后文复核，保留复核结果和漏判。详见[冻结稿复核记录](R8_LAMP_ITERATION_REVIEW.md)。

命令会先运行与 `roadmap-check-book` 相同的只读预检，只发送章节号及正文。审读重点包括时间线、收支、权限、因果与场面重复。对关键物件，需区分原件、旧稿与副本，核对存放地点、保管人及中间的移动和交接。省略常规取放本身不构成冲突。每章必须返回一条可唯一定位的连续原文，每个跨章问题至少引用两章。程序验证逐字匹配、顺序和模型返回状态，不能据此证明模型理解了全部情节。

原始回复和证据摘要单独写在隔离根目录下的 `continuity_audit`，禁止混入读者包。若返回 `unverified`，保留失败结果并退出，不自动重试。若返回 `findings_for_review`，需回到冻结正文核对上下文和可能的反证。`no_findings_reported` 只表示此次模型未提出问题。三种结果均不修改书稿、审批、真人评分或发布决定。

## 预先固定的最低标准

以下数值仅用于将来主动提交的真人反馈。本次 Roadmap 2.1 完成验收已豁免真人评分，不要求读者或组织者完成评分流程。

使用 0—100 分，沿用既有人工质量校准的总分 80 分线。以下七项均须评分：开篇吸引力、人物可信度、因果、节奏、文笔、连续性、阅读意愿。总分由读者独立给出，不由机器评分推算。

- 每名有效独立读者的全书总分至少 80；七项各至少 70，不以平均数掩盖不合格维度。
- 没有经冻结正文核验成立的 blocking 连续性问题，亦无以未展示线索解答核心谜题、无来源能力解决危机等违反 Brief 硬约束的问题。
- 正文来自本次 DeepSeek 长篇运行；较早的模型、短篇或单章人工分数不能转移到本 Edition。

读者按以下统一锚点理解分值：90—100 为稳定出色且愿意推荐；80—89 为整体有效、愿意读完且瑕疵有限；70—79 为可读但问题明显；60—69 为多次影响阅读；低于 60 为难以持续阅读或核心叙事失效。

## 失败、修订与证据

若以后主动提交真人反馈，低于阈值或存在 blocking 问题时应保留原评分、引文、版本映射与机器结果，再通过既有候选修订和接受流程产生新 Edition。只有确有后续真人盲读时，才为新版本另行安排阅读；不能把已看过答案或修订说明的旧反馈冒充新版本盲评。本次完成验收不依赖该反馈。

报告必须分别列出流程、自动质量和发布/恢复结果。Roadmap 2.1 本次真人评分状态应明确为 `waived_by_user`，不能把豁免写成已完成人工评分。若后续选择提供评分，再单独列出人工反馈状态。隔离恢复演练可以证明迁移/回滚范围，历史 v1.0.0 Hosted Release 可以证明旧版本分发范围，两者均不能替代当前 Roadmap 的长篇或新发布证据。
