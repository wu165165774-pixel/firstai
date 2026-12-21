# NovelForge 当前实现状态

## 1. 快照信息

- 项目：NovelForge
- 快照日期：2026-12-20
- 已发布版本：`v1.0.0`
- 当前 HEAD：`5cf701d`（仍是版本 `1.0.0`、schema v8 的 checkpoint commit）
- 工作区候选版本：`1.1.0`、schema v9，尚未提交或发布
- 当前阶段：Roadmap 2.1 R8 — 跨题材质量基准与正式发布证据（尚未发布）
- 当前主路线：[自动优质成书 Roadmap 2.1](AUTONOMOUS_NOVEL_ROADMAP.md)

`v1.0.0` 已完成本地 Go/No-Go、Hosted CI 和 Hosted Release。当前工作区包含一批尚未提交、尚未形成新版本的发布后增强；它们不能被描述为已发布功能。

本文只记录当前真实实现，不再重复拼接早期 Sprint 快照。历史演进保存在 `docs/sprints/`、`docs/CHANGELOG.md` 和 Git 历史中。

### 2026-12-20 Roadmap 2.1 验收状态

冻结 Edition `edition_0945622026c04e07b3d3ec7ae36213d7` 的断网只读书级检查通过：20 章、84,698 个非空白字符，机器均分 85.35，最低章节总分 82。自动流程核实章节接受、完整规划覆盖、状态投影和章节两两比较。ZIP、DOCX、EPUB 重建一致，故事问题、线程和伏笔无遗留。项目负责人已豁免真人评分。

2026-12-18 的隔离 10E 单章产品旅程通过，正文 3,778 个非空白字符，质量综合分 88，节奏分 84。该记录为 `rehearsal_only=true`，不能登记为正式版本 10E。已增加 `promote-10e-acceptance` 登记命令，要求干净来源提交、当前版本/脚本身份、质量和字数门、DeepSeek、事实投影、确定性导出、当前 schema 迁移及生产库摘要全部有效；它只允许替换与 HEAD 一致且版本更旧的历史 10E PASS。

之后针对 Hosted CI 干净运行环境修复了测试 helper 导入路径和 Logger 文件目录初始化。当前源码的 Backend 全量回归在 Linux 断网隔离测试容器中为 2,194 passed、13 skipped、1,612 subtests passed。Frontend 最近有 95 项通过，生产构建与 bundle 核验通过。新的 Hosted CI 尚未绑定到发行提交。

当前 HEAD 的版本和 schema 仍为 `1.0.0`/v8，工作区候选为 `1.1.0`/v9。工作树约有 1,097 项更改或未跟踪路径，其中当前版本校验可见的发行输入有 212 项未提交，另有 24 个被忽略的无关旧版验收工件不再阻断洁净度检查。只读本地 release validate 当前仍因上述 212 项发行输入未提交而拒绝。Roadmap Go/No-Go 仍因缺少 `roadmap-2.1-acceptance.json` 拒绝。仍缺当前正式 10E、绑定最终发布提交的迁移/回滚/恢复证据、该提交的 Hosted CI/Release 以及最终清单。本项目尚未完成 Roadmap 2.1。

发布收口文档已纠正顺序为干净来源提交、正式 10E 运行、仅包含 10E 验收记录的后续提交、同一版本提交上的工程演练与本地 Go/No-Go、获授权的 Hosted CI/Release 和最终清单。仓库 `AGENTS.md` 现行“完整验收前不得提交”规则与第一步干净来源提交存在冲突，尚未改写；因此目前没有提交或发布。生产 `data/novels.db` 最近 SHA-256 为 `D3F126AE44E9C0015D3D15625B8455E2EFFEB67460841BBB3ADB3BCC7EFFA148`。

### 1.0 当前成书状态与阻断修复（2026-12-13）

最新增量：同一书的StoryStatePlan已通过新增通用preview/accept入口从r1追加到r2，旧JSON保留，并绑定20章ID/revision/content hashes；仅修正苏禾/岑砺/裴照/霍岩的首次引入坐标。接受前BackupService验证10文件，接受后实际幂等回放返回同计划；正文、原accepted snapshot和生产库均未改。当前第2章逾期从9变5，另有苏禾引入due1。一次DeepSeek只重审首章已得到5项有引文且schema/window验证通过的registry候选，6个库hash不变；尚未接入正式重评/接受/投影，不能当作状态已兑现。旧成功Workflow不能伪造resume；同文新Manuscript revision还需要编排旧接受快照的受控重绑定。最终专项157 passed/19 subtests，Backend full1656 passed/8 skipped/433 subtests（75.83s），三套Compose/diff检查通过；前端未改未重跑。以下1646为前一切片历史结果。

唯一主线为 `data/r8_fantasy_method_proposal_20261212/integrated_candidate/`，Blueprint run159已接受6弧20章；首章4170字符已接受并完成双投影，第2章5093字符质量门通过。排程修复前它因9条Story State逾期债务停止，修复后仍有上述5条未正式投影的债务，故尚未接受。Edition=0，runner为`terminal_blocked`且进程已结束；不能按旧交接中的“运行中”继续轮询或宣称已恢复。

本轮修复新派生计划的角色首次出现排程（依据fresh正式章节POV/场景角色坐标，不再统一open1），以及合法窗口内的引入/铺设/收束due任务提取。窗口前段仍为建议，截止章缺有据提案或只报进展而未收束会阻断；模型可仅重审提取，不必重写合格正文。历史越窗债务和同源旧计划均不被静默改写，无新表或迁移。确定性三章状态投影测试不等于当前小说3章已接受。当前书仍需带CAS/来源hash/审计的计划及状态修复，以及保留终态历史和累计预算的受控恢复；没有修改正文或业务库，也没有运行新的生成进程。

最终专项288 passed/65 subtests；后端全量1646 passed、8 skipped、430 subtests（75.27s，exit0），8项仍为7历史fixture缺失及1 PowerShell宿主项。三套Compose config和git diff --check通过。前端未改未重跑，无模型调用、提交/tag或生产操作。

### 1.0a Book Brief 独立历史（2026-12-12）

最新运行态增量：`scripts.run_restored_brief_runtime_drill`已在断网新恢复副本启动Uvicorn并通过真实HTTP，81项目/1历史蓝图及当前DeepSeek的1项目/1蓝图分别通过；当前run88/candidate3/compilation2、is_stale=false、frozen Brief字段和值未变，服务均已停止。当前DeepSeek源的v9迁移/恢复/回滚另留独立证据`data/roadmap21_brief_history_fantasy_v9_20261212/`，原始源未迁移或写入。最终Backend1605 passed/7 skipped/405 subtests（71.60s）；Frontend89/89、build/bundle849375 bytes、compileall与三套Compose通过。以下1603为新增运行态与自定义候选库路径测试前快照，不是最新全量。未部署生产，不代表Edition/真人验收/Hosted Release完成。

Book Brief 已补独立不可变内容版本、Project revision→Brief revision 精确来源映射、内容/快照 SHA-256 与四个 SQL 不可变触发器；状态或无关 metadata 更新不增加 Brief 内容版。直接更新 Project 和 typed Brief 均在原事务中追加历史，CAS/记录失败整体回滚。既有 BookBrief 投影与冻结 Blueprint 序列化保持兼容。新只读分页/详情/来源 API 和创作总览历史面板已接入；无覆盖或一键恢复历史接口。

schema v9 只通过显式离线迁移为旧库建立当前可证实的 baseline，不补造未知过去。真实隔离 v8→v9 迁移、恢复与回滚实跑81个项目、10文件，源 hash 不变；证据 `data/roadmap21_brief_history_v9_20261212/drill01/`。后端最终全量1603 passed、7 skipped、405 subtests（66.52s），前端89/89、build/bundle（849375 bytes）、compileall与三套Compose均通过。7项缺历史fixture，未删除/补造验收数据；首次全量因发布测试fixture固定v8而失败，修为当前schema并增加旧schema证据拒绝测试后全量通过。正式库和常驻服务未操作，未提交/tag。这仍不代表真实长篇、独立真人盲评或最终 Hosted Release 完成。操作边界见 [Book Brief 历史](operations/BOOK_BRIEF_HISTORY.md)。

### 1.1 2026-11-28 起的 DeepSeek-only 策略

新建的聊天、Planner、Story Bible、Blueprint、章节 Workflow、一致性分析和 Orchestrator 任务默认使用 DeepSeek 直连 Provider；工作台小说生成入口仅提供 DeepSeek，R8 蓝图与成书迭代也固定使用 DeepSeek。历史 Qwen 生成报告仅作为既有证据保留，不再用于继续本项目。底层 Qwen Local Provider 仅为兼容实现保留；Qwen embedding 仍只用于既有向量检索，不代表正文生成使用 Qwen。

当前代码将 `DEEPSEEK_ONLY` 和 `QWEN_CHAT_ENABLED` 固定为 `Literal[true]` / `Literal[false]`；反向环境配置校验失败，统一策略 helper 与 `LLMManager` 均不再提供关闭 DeepSeek-only 的参数。显式旧 Provider、模型覆盖、流式调用、健康探测和接口测试均在网络请求或实例化 Provider 前拒绝非 DeepSeek 文本模型；`QwenLocalProvider` 自身构造器也会在创建客户端前拒绝直接调用，不 fallback。2026-11-28曾检查 queue 无 ready/delayed job 且 Worker 空闲后窄范围重建 Backend 与 Worker，运行态确认 DeepSeek-only；本次代码加固尚未部署到常驻服务。历史 dead letter 与 stale Worker 记录未清理；Frontend、Ollama 和业务数据库未重载/修改。

R8 的 Story Bible 来源审核使用任务专用 ReviewAgent 提示，避免普通文稿审查的风格/节奏及记忆缺失规则污染 Brief-grounding 判断；其引用校验与 fail-closed 阻断不放宽。Edition 隔离 runner 必须由隔离根中的 Blueprint 接受证据显式绑定，并在初始化存储、模型请求或创建 evidence 前验证 hash、DeepSeek 来源、完整接受状态和数据库路径。尚无满足条件的 r6 Blueprint，也未以失败候选运行 Edition。

2026-11-30 为 Edition 隔离 runner 增加进程重启恢复：schema v2 checkpoint 绑定完整运行配置、源 Blueprint/Brief/接受修订、runner 及两项恢复 helper 的源码 digest 和隔离数据库路径，并在加载应用存储前校验 checkpoint hash。恢复要求显式指定同一 Blueprint 与未终结的 evidence；复用持久化 orchestration/idempotency key，核验章节计划快照，协调“Manuscript 已接受、Orchestration 尚未记账”的崩溃窗口；重复接受/导出按来源或内容 hash 对账，证据原子写入并由 OS lock 阻止并发恢复。终态、暂停/失败、输入漂移或冲突导出均不自动覆盖/推进。此改动的纯恢复回归 15/15、真实持久化编排崩溃窗口测试通过、后端全量 1323/1323、前端 80/80、前端构建、Python compile、PowerShell parse、Orchestration Compose config 与 `git diff --check` 通过；未执行模型生成或 R8 真实中断演练，因此仍只是确定性工程证据，不是 Brief-to-Edition 验收。

2026-11-30 接续复核：Edition checkpoint/evidence、隔离绑定和持久化编排重启专项 16/16；后端全量重新执行为 1349/1349（429.853s，exit 0），前端 80/80，Vite production build 与 bundle verification（824430 bytes）、Python compileall、基础与 Worker Compose config、`git diff --check` 均通过。没有启动小说模型生成。该回归不替代缺失的已接受 DeepSeek Blueprint、真实 Edition 中断恢复演练或独立真人全书盲评。

2026-11-30 新增完整 frozen Edition 真人盲评离线工具 `backend/scripts/r8_edition_human_review.py`，并接入隔离 Brief-to-Edition runner：只有 Book Review 通过、Edition 冻结且 ZIP/DOCX/EPUB 导出完成后才自动生成脱敏 reader ZIP 与单独保管的 organizer mapping；进程恢复会绑定 helper 源码 digest，并按同一 Edition/sample ID 逐字节验证后复用，拒绝覆盖、损坏或版本漂移。离线评分导入校验完整阅读/独立读者声明、七项人工评分、packet/Edition/章节 hash 和阻断问题精确引文；即使自报达标也固定输出 `release_decision=pending`，等待组织者核验。专项 `12/12`、Backend full `1361/1361`（435.289s，exit 0）、Frontend `80/80`、production build、bundle verification（824430 bytes）、Python compileall、基础/Worker Compose config 与 `git diff --check` 均通过。当前无已接受 frozen Edition，尚未执行真实长篇、自动盲评包生成或真人评分；工具链测试不计为人工质量证据。
2026-11-30 随后将导出到盲评的衔接收紧为显式 checkpoint 校验：发布前后确认 ZIP/DOCX/EPUB 均存在且与 runner 记录的 SHA-256 一致，并核对已发布 reader ZIP 和 organizer mapping 与绑定 digest 相符；缺失、漂移或恢复冲突均 fail closed。新增衔接专项后，盲评测试 `14/14`、盲评与 R8 checkpoint/Blueprint evidence 聚焦回归 `29/29`、Backend full `1363/1363`（438.763s，Docker backend，exit 0）通过；本机 Python 因缺少 `pydantic_settings` 未能启动测试。Compose base/Worker overlay、目标文件 compileall 与 `git diff --check` 也通过，未触发模型。本轮为离线确定性衔接验证，不替代真实 Edition 中断/重启演练、完整长篇 PASS 或真人盲评。

2026-12-01 R8 DeepSeek Benchmark 空正文保护和长度提示校准：Benchmark 只在 DeepSeek draft 收到空正文且 `finish_reason=length` 时增加一次有界 24,000-token 重试，第二次仍失败则 fail closed；引文超过 Committee 1000 字段限制时重审一次，仍超限则保留审计并作为 parse_error，不静默截断或改写；复审中有界但无效的引文会在最终 Committee 中保持显式 blocking gate。`scene_target_near_v1` 在 Draft/Continuation/Rewrite 中说明按非空白字符计数并让模型接近而非突破目标长度，不增设最大长度门。新版本 fantasy 长档 `fantasy_long_v3.json` 为5,485/4,800字符、overall72、两条finding且一条复审引文无效，状态 `review_required`；mystery中篇 `mystery_medium_v3_retry.json` 为2,428/2,400字符、overall68、4条未解决finding，状态 `review_required`；realism中篇 `realism_medium_v3.json` 为2,571/2,400字符、overall72、3条未解决finding；romance短篇 `romance_short_v3.json` 为1,378/1,200字符、overall68、4条未解决finding。四份均为独立随机机器候选、未通过自动质量门、无人工评分且未写小说域数据。Benchmark `74/74`、最初 Backend full `1412`（7 skipped，443.114s）之后，去重后又完整通过 `1412`（7 skipped，448.223s，exit0）；py_compile、基础/Worker Compose config 与 `git diff --check` 均通过。它们只证明新样本长度接近预算，不能推断质量提升或替代长篇 Brief-to-Edition 与真人盲评；失败响应和旧版本报告继续保留。

随后审计 Benchmark 复审路径，发现引文失配 gate 已由唯一的后续 Committee 调用完整处理；前置分支只是用相同输入重复评估并返回，含未使用的 `prior_committee`。已删除重复评估，保留引文失配的 hard gate、finding 和 `review_required` 结果。变更后 Benchmark + Review Committee 定向回归 `91/91`（Docker backend，exit0），完整后端回归 `1412` 项、`7 skipped`、`448.223s`、exit0，前端测试 `80/80`、production build 与 bundle verification（824,430 bytes）通过。四份 DeepSeek v3 报告均完成只读 JSON 解析核验，仍为 `review_required` 且未写入权威域数据。

2026-12-01 为迁移/回滚补充临时目录集成回归：合成旧 schema 在测试临时目录升级并验证为 v8，再从升级前备份恢复至全新隔离目录；恢复版回到旧 `user_version` 且无 migration ledger，已升级源目录仍保持可验证。Schema Migration `13/13`、Backup/Restore `17/17`、Docker Backend full `1413/1413`（7 skipped，447.236s，exit0）。没有停止当前 Backend/Worker，也没有升级挂载业务数据库。此证据属于应用内隔离恢复路径，不替代真实生产式 Compose 镜像升级、隔离回滚探针和 Hosted Release 全链路验收。

2026-11-30 Mystery Blueprint V55 仍是 candidate-only：6/6 Arc、20/20 章、80,000 规划字数，确定性校验 0 errors/1 条作者要求未决 warning、无 stale chapters；DeepSeek 全书审阅为 7 findings、17 unresolved，引用校验无错误。V52–V55 保留各版候选、失败响应和审核记录；V55 只修订第8、9、13、16、20章，模型建议未被视为作者事实或接受。隔离 Blueprint DB 与隔离/权威 novels DB 完整性检查均为 `ok`，full-book acceptance 与接受 ledger 均为 0，权威库没有该隔离 novel ID 的 Project/Plan/Arc/Chapter/Manuscript 记录，未生成正文或启动 Edition。最新 DeepSeek review 与 V55 evidence 在 `data/r8_orchestration_worker_drill_20261120/blueprint_plan_reviews_v55_20261130/`、`blueprint_plan_revisions_v55_20261130.json`。当前需要作者决定是否保持 20 章并接受第12–16章各自较小的状态变化，还是授权重组；此外第8章首次会面依据、第12章送达细节如已知则需提供，coverage 中17项 unresolved 需作者逐项确认。结构验证和模型审阅不等于文学质量通过；未接受 Blueprint、未启动 Edition，真实长篇与独立真人盲评仍未完成。

2026-11-28 已完成当前六数据库及四向量文件的真实隔离备份恢复、历史 schema v0/v1→v8 迁移和新目录回滚；最新恢复证据位于 `data/r8_orchestration_worker_drill_20261120/recovery_20261128T071436/`，Brief r6候选的17条事件、原始审核审计、检查点与幂等键保持，新启动隔离HTTP确认Qwen文本请求在网络调用前拒绝。随后隔离 DeepSeek 批次已生成 6 Arc / 20 Chapter Plan（80,000计划字数），但覆盖审核仍要求确认作者要求；权威接受Arc/Chapter均为0，不能称作已接受规划或已完成小说。模型策略/Provider catalog 专项 `23/23`、后端全量 `1254/1254`（432.925s）、compileall、基础与 Worker Compose config、`git diff --check` 通过；前端本轮未改，保留此前 `80/80` 与静态构建证据。Backend 与 Worker 已窄范围重建并验证 DeepSeek-only 环境，死信/stale记录保留；独立镜像构建曾因固定基础镜像所用镜像源DNS失败而停止。这些工程结果不等于真实长篇、人工质量或新发布完成。完整长篇独立盲评的预先标准见[质量验收协议 v1](operations/R8_QUALITY_ACCEPTANCE.md)。

### 1.3 2026-10-10 自然表达与人工校准

2026-10-12 记录作者对 naturalness v3 冻结样本复评的人工裁定：6 条 continuity/plot/POV/prose finding 全部有效。裁定保存在独立哈希绑定 artifact，不覆盖原复评、机器评分、作者评分或正文。Benchmark Writer/Rewrite/Review 新增 `CAUSAL_BRIDGE_CHECKLIST`，明确要求地点跃迁动机与行动过渡、条件性怀疑不得无证据升级、对话前提来源、证据与结论及替代解释、主观意图与可观察动作分离、比喻意象连贯；专项回归 60/60。

同日将上述因果桥规则提升为共享 `PROSE_NATURALNESS_CONTRACT`，正式 Chapter Workflow 的 Draft、分场 Draft、Continuation、Rewrite、Review 和 Prose Critic 均接收地点、怀疑、对话前提、证据推理、POV 与比喻边界，避免 benchmark 与生产生成链规则漂移。生产 Workflow 专项 122/122、Benchmark 60/60、Backend 全量 1002/1002、Frontend 80/80 均通过。

2026-10-11 补齐有界审核复核。非当前稿引文最多重审一次，保留所有响应与用量。复核仍失配则停止 Rewrite，Provider 或解析失败保留候选与已有审计，空白引文拒绝放行。本地只读复评工具 `recheck_benchmark_review.py` 支持 `--review-from` 零联网重放、来源和正文及样本哈希绑定、场景与长度、重复和委员会重算及独占输出。自 1.1.0 候选版起，该工具随源码包提供给离线回归，生产镜像仍排除该文件。

同一 naturalness v3 的真实复评仅调用 DeepSeek 一次，6844 tokens、约7.94秒，Review overall68、委员会overall58，仍6条问题；原报告和作者80分未变。原始 `_review_recheck_v1_20261010.json` 的 `completed` 仅表示请求完成，未含委员会结论；该脚本缺口已修复，离线派生 `_review_recheck_v2_20261010.json` 和最终同源重放 `_review_recheck_v3_20261010.json` 均正确为 `review_required`、0次新增Provider调用。委员会对质量缺陷仍建议 targeted rewrite，但只读复评不会执行。引文失配则被明确路由到 review scope，禁止误导性正文改写。复评仍有将条件猜测视为事实等疑似误判，不能把引文匹配或新分数当作语义正确证明。最终专项76/76、后端全量1002/1002（344.055秒，OK）、前端80/80和三套Compose/compileall/diff均通过。

最新 DeepSeek 直连 naturalness v3 获作者总分 80/100，达到人工评分线；未提供分项或新增评语。评分与离线派生报告分别为 `data/deepseek_direct_chapter_benchmark_mystery_medium_naturalness_v3_20261010_ratings_20261010.json` 和同前缀 `_rated_20261010.json`。机器总分 60 与人工 80 的差值为 -20，原机器 `review_required` 及审核发现不变。原始报告/盲评包哈希未变，未调用 Provider 或写入小说权威数据；单样本人工通过不代表所有审核问题或自然表达稳定性已解决。

后续工程审计发现，benchmark Review 原先只收到章节正文与编号，却要求判断分场目标长度，并缺少 Chapter Plan 的 opening state/场景上下文。现将只读计划、每场目标与实际非空白字符计数、确定性长度门结果提供给 Review，并要求区分历史回忆、角色自述、主观猜测与客观事实。每条 issue 的引文均与当前审核正文逐字核验；失配会留下摘要审计、加入硬门并停止该轮自动重写，状态保持 `review_required`。该引文核验只证明引用存在，不证明 issue 推理正确，也不改分、不取消有效发现。专项 benchmark/committee 为 69/69，后端完整回归 995/995，前端 80/80；Compose、compileall、后端导入和 diff 检查均通过。

作者给悬疑 medium causal v1 盲评 75 分，指出语言生硬；离线评分和派生报告保留原始机器证据，机器 72 与人工 75 的差值为 -3，`review_required` 不变。共享 `prose_naturalness_v1` 已贯通正式 Draft、分场生成/续写、扩写、Rewrite、Review、Prose Critic 和只读章节 benchmark；报告记录契约版本与 SHA-256。

契约要求以角色当下行动、观察和反应自然表达信息，减少抽象标签、提纲式总结、生硬搭配与背景讲解式对话。尊重作者文风、人物口吻及技术术语，逐字证据、事实、知识边界、情节与长度约束保持不变。审核只对正文支持的具体流畅性问题提出局部建议，不设禁词表或文风偏好硬门。

首轮兼容端点超时；直连 v1 在推理预算内只返回空正文，随后空证据审核触发 parse_error；失败报告均保留。benchmark 已为 DeepSeek 直连采用与生产首次生成一致的 12,000 completion-token 下限，并将 Rewrite 对齐生产的 40,000 下限；其他 Provider 策略不变。空正文会立即停止并记录原因和用量，中断时保留已有候选；严格审核解析不变。v2 因 Rewrite 预算不足而在第 6 次调用得到空正文，结果为 `provider_error`；v3 已完成全流程并产出 3,259 个非空白字符、3/3 场景通过结构验证和重复门，但机器状态为 `review_required`（overall 60、prose 72），含因果来源、POV、抽象标签和节奏问题。v3 脱敏包可供人工盲评，但不是自动质量 PASS，且未写入权威状态。最终专项 171/171、后端完整 991/991（367.656s，OK）、前端 80/80、主 Compose/Worker 合并配置、Python compileall 与 diff 检查通过。工程回归不等于人工质量通过。

### 1.2 2026-10-09 自动生成验收约束

- 暂停新增小说章节，以 clean154 的40章接受稿检验自动生成工程；不改变原始80,000字目标，不冻结 Edition。
- 已接受 Chapter Plan 的 `metadata.chapter_boundary_contract` 会被通用 Grounding 校验并传入草稿、审核、重写和最终质量门。请求不能以不同契约覆盖计划；冲突或格式错误在模型调用前阻断。未设置契约和空契约保持原有行为。
- Scene Beat 的 `metadata.quality_contract.required_terms`、`state_change_markers`、`closing_state_markers` 及 `metadata.state_changes[].evidence_target` 在最终正文重新检查，避免整章重写删掉分场景已取得的必要证据。每项原文和每个 evidence target 都必须保留；单个 markers 列表提供的备选措辞仍任选其一。
- 明确配置的标记和状态变化超过契约上限或格式损坏时阻断，不再截断或静默跳过。最终整章不能可靠恢复场景边界，所以不把场景局部禁词扩展为全章禁词。
- 重写指令保留已满足和未满足的要求；审核明确区分原文存在与真实发现，否定句、假设或清单提及不能充当已发生事实。确定性校验只保证字面覆盖，不宣称能够证明语义发现或自动从自然语言计划推导硬规则。
- deterministic/hybrid 两种模式最终质量门均保留委员会评分不足原因，避免章节放行后才被书级质量向量要求复核。历史审核数据不回写。
- Book Review 与 Arc Review 对 accepted 章节逐项检查质量向量：单章 `overall<80` 或其他维度 `<70` 会要求复核，不能由其他章节高分抵消。委员会必须提供完整九维有限的 0–100 评分；缺项、NaN、无穷、越界、布尔值和非数字均视为质量证据缺失，存在委员会报告时不再回退旧 revision 评分。没有委员会的历史格式继续兼容：Book Review 要求旧七维评分，Arc Review 保留原有部分维度读取规则。
- 授权自动接受对异常评分阻断并记录 `quality_vector_invalid`，保留候选待审；异常向量审计为 `null`，避免非有限数污染 JSON。历史评分、正文和接受记录不回写。

例如，在现有 Chapter Plan POST/PUT 的 `metadata` 中保存章节级约束：

```json
{
  "chapter_boundary_contract": {
    "required_terms": ["目录页生成时统一写入"],
    "minimum_non_whitespace_characters": 900,
    "maximum_non_whitespace_characters": 1500
  }
}
```

场景级必要来源与日期可通过 Scene Beat 的 `metadata` 明确声明：

```json
{
  "quality_contract": {"required_terms": ["生成日志"]},
  "state_changes": [
    {"change_type": "knowledge", "summary": "核验来源", "evidence_target": "目录页生成时统一写入"},
    {"change_type": "knowledge", "summary": "核验日期", "evidence_target": "一九九八年七月十六日"}
  ]
}
```

这些要求在规划正式接受后生效；Planner 仍只生成 `persisted=false` 的候选，未增加权威规划表或绕过现有接受 API。

### 1.1 2026-09-18 R8 长篇探针与 Worker 恢复

- 幻想 medium v6 已完成人工复核：机器 overall 85、人工 82，作者确认已经通顺，machine-minus-human 为 `+3`，达到 80 分人工线。
- 隔离 Brief-to-Edition clean52 在首个 Draft 后暴露 SQLite/Windows bind-mount `disk I/O error`，embedded worker poll 停止并使任务卡在 `retry_wait`；该失败证据保留。`AsyncWorkflowExecutor` 现对单轮 poll 异常记录日志并继续下一轮，并由 transient heartbeat failure 回归覆盖。
- clean53 复测同一 root run 完成 3 次队列尝试（`run_claimed=3`、`retry_scheduled=2`、最终 `dead_letter`），0 章接受、0 Edition。三次首场 Draft 都遇到 Wanapis/Cloudflare 524；无成功场景，因此没有可验证的 child scene checkpoint/lineage，也没有放宽质量门。
- 本轮异步/队列专项 23/23、Docker backend full regression 900/900（343.275s）通过；clean52/clean53 均使用隔离数据库，不修改生产数据。

当前 Compose 挂载的实际 `data/novels.db` 只读 `PRAGMA user_version=1`；代码目标 Schema 为 v8。生产/验收数据尚未由本轮自动迁移，升级必须沿用离线备份与显式 migration 流程。

书级修订协调器 Worker 为显式 opt-in profile：完成 Schema migration 后可运行 `docker-compose --profile book-revision -f docker-compose.yml -f docker-compose.worker.yml up -d book-revision-worker`；默认 Compose 不启动该服务。

---

## 2. 产品目标

当前北极星目标：

```text
作者输入故事设想 + 目标字数
  -> 系统生成完整全书蓝图候选
  -> 作者统一审核、编辑、接受
  -> 作者授予监督写作或自动成书权限
  -> Director / Scene / Writer / Critics / Judge 自动闭环
  -> accepted Manuscript + validated ChapterStateDelta
  -> 全书编辑与读者格式导出
```

当前系统已完成大部分领域和运行底座，但还没有完成“一次审核完整大纲后自动生成整本优质小说”的产品闭环。

---

## 3. 已发布的 v1.0.0 能力

### 3.1 基础运行与 Provider

- FastAPI、Uvicorn、Docker Compose 和独立 Worker。
- 小说工作台中的新规划、正文生成与审核任务固定使用 DeepSeek Provider；DeepSeek 未配置时显式失败，不静默回落到 Qwen 或其他模型。R8 小说项目迭代同样固定 DeepSeek。Qwen Local / DashScope 等适配器仍注册以兼容历史 API 和旧运行记录，但 Qwen 聊天默认禁用且不作为工作台小说生成选项；`qwen3-embedding:0.6b` 仅服务既有向量检索，不生成小说文本。DeepSeek/OpenAI-compatible/Claude 等 Provider 适配仍保留给其他显式集成和临时连通性测试。
- Qwen Local、DeepSeek、OpenAI、Claude、DashScope Provider 适配。
- Provider 能力目录、配置状态、健康探测和模型选择。
- Prompt Catalog、不可伪造的 prompt revision 与请求摘要 provenance。

云 Provider 只有在运营方配置有效密钥和端点后才可用；没有真实密钥时不宣称付费生成验收通过。

### 3.2 权威规划链

```text
Novel Project
  -> Story Bible
  -> Novel Plan
  -> Story Arc
  -> Chapter Plan
```

- Novel Plan 使用不可变 revision、乐观并发和 Project/Bible 来源 revision。
- Story Arc 是独立持久化实体，具有稳定 `arc_id`。
- Chapter Plan 是独立持久化实体，只保存 `arc_id`；卷号和弧号通过 Story Arc JOIN 推导。
- `is_stale` 基于来源 revision 不匹配。
- Novel Orchestration 在创建任何运行记录或 Workflow 任务前，对选中章节及其直接前章执行只读 Chapter Plan preflight；相邻重复标题、完全重复叙事结构或 closing/opening 反向倒退会返回冲突，正常跨章状态交接不受影响。
- Planner 支持 Novel Plan、Story Arc 和 Chapter Plan 三种结构化候选。
- Planner generation 保持 candidate-only、`persisted=false`，接受通过独立边界进入领域存储。
- Story Arc 和 Chapter Plan 固定坐标、canonical entity reference 和 stale gate 已实现。

### 3.3 Canon、Memory、RAG 与一致性

- Canonical Entity Registry、稳定 entity ID、别名索引和确定性解析。
- Story Bible 人物/地点显式对齐。
- Session、Working、Long-term Memory 生命周期、revision、TTL、提升和事件审计。
- SQLite Memory、FAISS、Embedding、关键词/向量混合召回。
- 独立 External Knowledge SQLite/FAISS 命名空间和可追踪 citation。
- Vector/Temporal Graph 双路检索、超时隔离、RRF 融合、去重和字符预算。
- Temporal Graph 事件/关系、章节有效区间、不可变来源 revision 和历史查询。
- Knowledge Perspective 已支持 WORLD_TRUTH、CHARACTER_KNOWLEDGE、CHARACTER_BELIEF、READER_KNOWLEDGE。
- Consistency Engine 可阻断身份、关系、生死、地点、时间线、证据和知识范围冲突。

### 3.4 Chapter Workflow 与质量门

```text
Chapter Draft
  -> Review
  -> Rewrite
  -> Re-review
  -> Quality Gate
```

- Chapter Workflow 绑定 fresh Chapter Plan ID/revision。
- Grounding 注入 Project、Story Bible、Novel Plan、Story Arc、Chapter Plan、Canon、accepted prior Manuscript 和检索证据。
- Review 输出结构化维度分数、问题和 candidate facts。
- 支持最低 overall/维度阈值、问题追踪、自动重写、停滞检测和最大修订轮次。
- 确定性 Consistency conflicts 可否决模型自评。
- 持久化 Run、事件、章节版本、异步队列、DLQ、超时、背压、重试和恢复已实现。

### 3.5 Manuscript、事实投影与全书编排

- 每章使用稳定 Manuscript Chapter，正文 revision append-only。
- 质量门通过的 Workflow 默认只能导入为 reviewed candidate，不会自动接受。
- Novel Orchestrator 已增加显式 `production_mode=authorized_auto` 契约：创建时必须携带授权 ID、授权 revision 和带时区的过期时间；监督模式保持默认兼容。
- 授权自动接受只在 Workflow 完成、委员会 `pass`、硬门/专项 Critic/Story State 逾期门均通过、完整 Quality Vector 达到更高阈值、Grounding source revisions 与候选 Manuscript revision 精确匹配时调用现有 Manuscript acceptance 服务；否则保留 `waiting_for_acceptance` 并记录 `auto_acceptance_blocked` 事件。
- 自动接受事件记录授权 ID/revision、质量向量和 source revisions，并复用 accepted-only projection 边界；不会绕过 Manuscript、Memory、FAISS、Temporal Graph 或 Story State 的领域服务。
- `POST .../revoke-authorization` 可在运行中用乐观 revision 撤销自动授权，切回 `supervised`，保留授权与撤销审计且不删除候选/历史。
- `POST .../update-authorization` 可在监督任务上授予自动授权，或在自动任务上轮换授权 ID/revision/expiry；严格要求未来时区 expiry 与递增授权 revision，并保留 granted/updated 审计事件。
- Orchestration summary 暴露当前授权与历史最高 revision，工作台据此预填下一 revision；已排队 Workflow 绑定授权快照，授权变化不会追认旧候选。
- Manuscript 显式接受使用乐观并发并重新验证规划来源。
- candidate facts 随 Manuscript revision 冻结。
- 只有 accepted revision 才通过 outbox 投影 Memory、FAISS 和 Temporal Graph。
- 投影使用逐 sink checkpoint、幂等 retry、启动恢复和旧 revision 撤回/重激活。
- Novel Orchestrator 冻结 Chapter Plan revision 顺序，一次只排队一章。
- Orchestrator 支持暂停、恢复、失败重试、幂等创建、事件审计和重启恢复。

### 3.6 Vue 工作台与运维

- 项目库、规划编辑、Planner 候选审核、Workflow 创建、全书任务和正文审核。
- 事实投影状态、失败重试和 accepted-only 小说导出。
- 可验证 ZIP 包含当前规划、accepted Markdown 和逐章 Markdown。
- Bearer 鉴权、用户/小说隔离和管理员运维门禁。
- 离线备份/恢复、显式 Schema Migration、依赖锁定、升级/回滚矩阵。
- 插件 Manifest/Catalog 和 opt-in 受控本地插件运行时。
- CI、生产镜像、确定性 Release artifacts 和 SHA-256 校验。

---

## 4. 当前发布后增强（未发布）

以下功能存在于当前脏工作区，自动化测试已覆盖，但尚未形成新版本。

### 4.1 Book Brief 后端契约

- Book Brief 是 Novel Project 的强类型作者意图视图，不增加重复权威表。
- `GET/PATCH /api/v1/novels/{novel_id}/book-brief` 提供结构化读取和乐观并发更新。
- 核心字段继续使用 Project 列；读者、语气、POV、章节字数和结局等扩展字段合并到 `metadata.book_brief`。
- 返回 outline readiness、阻断字段、建议字段和预计章节数。
- Brief 更新只增加 Project revision；Story Bible/Novel Plan 内容 revision 不变，下游按既有来源 revision 规则变 stale。
- Quick Create 在生成 Story Bible 候选前先保存 Book Brief；特色已改为可选，最低输入为故事设想和目标字数。

当前限制：尚无独立 Book Brief 不可变历史。Quick Create 与聚合审核 UI 已覆盖读者、POV、章节字数和结局方向。

### 4.2 Blueprint candidate workspace

- 独立非权威 `blueprint_runs.db` 持久化 Run、阶段结果、operation lease、错误和事件。
- 每次 resume 只生成 Story Bible 或 Novel Plan 一个阶段，失败后返回对应 pending 状态并可重试。
- Novel Plan 生成可读取同一 Run 中未接受的 Story Bible candidate，不要求提前更新正式 Story Bible。
- Run 冻结 Book Brief 与 Project/Story Bible/Novel Plan revisions；来源变化后实时显示 stale 并阻止继续。
- ready read model 聚合 Story Bible candidate、Novel Plan candidate 与逐要求 coverage report。
- 创建支持严格幂等匹配，读取和控制绑定 user/novel，候选工作区可在 Backend 重启后继续。
- `workspace_persisted=true` 与 `authoritative_persisted=false` 明确区分候选进度和正式规划。

聚合接受按 Story Bible -> entity alignment -> Novel Plan 顺序复用现有领域服务，自动将候选人物名称重绑定为正式 `entity_id` 和新的 Bible revision；无法唯一对齐时不会写 Novel Plan。Run/阶段/候选摘要用于恢复跨数据库 checkpoint 失败，避免重试重复写入。“大纲审核”工作台提供 Run 恢复、结构化 Story Bible/Novel Plan 卡片、候选表单修订、coverage 重校验、事件审计和统一接受；Quick Create 已转入该工作台。候选 PATCH 使用 Run optimistic revision，只在 fresh、未接受状态写 workspace，并确定性校验跨候选人物引用。coverage `intent_polarity_v2` 解析 forbid/require/preference、对象和前后置极性证据，检测候选冲突与 Book Brief 同对象冲突；metadata 不参与证据，旧 v1 报告必须显式 revalidate，同义改写仍诚实保留 unresolved。

候选内容现使用独立 Candidate revision：生成、作者修订、coverage revalidate 和恢复都会在 `blueprint_candidate_revisions` 追加不可变快照，Run revision 继续只负责操作级乐观并发。旧 workspace 自动补 `legacy_baseline`；历史详情、逐字段 diff、下游影响和接受影响均有 owner-scoped API。恢复历史版本会创建下一 Candidate revision，恢复半成品则回到 Novel Plan 生成阶段，且不会写正式规划。候选数据库默认不自动清理，也不属于正式备份权威清单；未来清理必须显式、可预览且不影响权威恢复。

R2 第一切片新增 `full_book_budget_v1` 编译器：根据冻结总字数、单章偏好和 Novel Plan 分卷权重，确定性产生 Volume/Arc/连续 Chapter 坐标、精确字数预算、八阶段路线和逐章 Narrative Rhythm。默认终局五章为 build/tension/climax/aftermath/release；前端提供阶段长度、Arc 坐标和章节节奏图。GET 保持零写入预览；POST 以独立 Compilation revision 在 `blueprint_full_book_compilations` 追加不可变 workspace artifact，绑定 Candidate revision，候选或来源变化后显式 stale。compilation 同时内嵌 `global_story_director_v1` 初始路线，强类型保存主线、冲突、悬念、高潮、Plot milestone、人物弧、伏笔窗口和阶段情绪/节奏指令，并明确尚未初始化运行时进度。该结果仍不创建正式 Arc/Chapter，后续仍需可恢复分批 LLM 生成与统一接受。

R2 Arc 批次使用当前 compilation 的固定坐标和章节范围，通过仅供 Blueprint 内部调用的 Planner candidate-context 同时读取未接受 Story Bible/Novel Plan。`blueprint_arc_candidates` 按坐标保存 append-only rN 尝试；Run operation lease、批次状态、逐项错误和 stale 支持失败后原位重试。前端每批默认领取 3 个，展示 ready/failed 与范围。Arc candidate 仍为 `persisted=false`，没有创建正式 Story Arc。

R2 Chapter 批次只领取 ready Arc candidate 覆盖的章节，使用确定性临时 `candidate_arc_id` 和 candidate Bible/Plan/Arc/前序 Chapter grounding。`blueprint_chapter_candidates` 按章节保存 append-only rN；章节号、字数、阶段、节奏、至少两个 scene beats 和 start/end state 变化均 fail closed。无 ready Arc 时零领取且不推进 Run。UI 默认每批 5 章并展示进度/失败/stale；正式 Chapter Plan 仍为零写入。

R2 `full_book_blueprint_v1` validator 只读聚合 Run/Compilation/Arc/Chapter/coverage，核对来源与上游 revision、全坐标覆盖、字数回收、临时 Arc 绑定、Stage/Rhythm、场景与状态变化、`persisted=false` 边界。报告给出 path 级 issue、错误/警告计数与未来统一接受门禁；UI 已展示。完整 5 Arc/40 Chapter 测试得到 120000 字、0 error，并确认正式 Arc/Chapter 列表为空。

R2 Arc/Chapter 现各自提供 owner-scoped append-only 历史、逐字段 diff、作者 JSON 修订和 restore-as-new-revision。Arc revision 改变会使绑定旧修订的 Chapter candidate 显式 stale，只有重新生成到当前 Arc revision 后才能通过全书 validator。编辑/恢复继续只写 Blueprint workspace，并由 Run optimistic revision 保护。

R2 完整统一接受使用独立 `/accept-full-book`：先执行全书 validator 与 unresolved 人工确认，再复用五层权威领域服务，按正式 Story Bible entity IDs 重绑定人物/地点，并把 Chapter 临时 Arc ID 换成新建 Story Arc 的稳定 `arc_id`。每个正式 Arc/Chapter 都在 workspace 保存 digest checkpoint；若正式写入后 checkpoint 失败，重试会通过实体 metadata 对账并继续，不重复创建。完整成功后 Run 记录实际 Arc/Chapter 计数，重复请求幂等。UI 在 compilation 存在时隐藏 Bible/Plan-only 旧接受入口，并只在全书硬门通过时显示完整接受。

### 4.3 Quick Create 与 Story Bible generation

- 前端最低输入故事设想和目标字数，可选输入特色、类型、文风、目标读者、POV、单章目标字数和结局约束。
- 系统先创建 Novel Project，再生成完整 Story Bible 候选。
- Story Bible generation 返回结构化、已验证、`persisted=false` 的候选。
- 候选支持一次自动结构化输出重试。
- 作者编辑并接受 Story Bible 后，显式对齐人物和地点实体。
- 系统随后生成 Novel Plan 候选，接受后进入自动规划向导。

当前限制：生成仍附带可读的自由文本 instruction，但它已不再是作者要求的唯一存储位置；同义改写通过 embedding 只提供非阻断 advisory，不能替代确定性 coverage 或人工极性判断。

### 4.4 Planner 稳定性

- Planner 增加更严格的完整 JSON 输出限制。
- 第一次结构化输出无效或截断时，以低温、无推理和更高 token 预算重生成一次。
- parser 增加常见字段别名兼容，但最终仍进入严格 Pydantic schema。
- metadata 记录生成次数、首次 finish reason 和结构化重试状态。

### 4.5 自动规划与生产衔接

- Auto Planning Wizard 可生成并接受一个 Story Arc 和连续 Chapter Plan 范围。
- 固定卷/弧/章坐标、接受顺序和 production selection 由确定性前端函数构建。
- 完成后可留在规划页、进入生产页或启动本轮范围的 Novel Orchestration。
- Orchestrator 可同步 `waiting_for_workflow`，并为可恢复运行建立新的 Workflow attempt。
- 正文人工接受后，工作台可推进等待接受的全书任务。

当前限制：向导仍要求作者填写卷号、弧号、起始章节、章节数和每章字数；它不是 Roadmap R2 的全书蓝图编译器。

### 4.6 Chapter Workflow 连续性与分场景写作强化

- accepted prior Manuscript 使用结尾 excerpt 作为下一章连续性 handoff。
- 长章节按照 Chapter Plan scene beats 分段生成。
- 每个 scene beat 可携带 `quality_contract`：required terms、forbidden terms、POV/地点/参与者标记、状态变化标记和未来场景边界。
- 分段拼接会裁剪重复 overlap、元话语和段落重复。
- `SceneContractValidator` 对当前场景执行确定性 required/forbidden/future 信息、POV、地点、参与者、状态变化与 closing-state 检查；已接受的场景前缀不会在失败时被覆盖。
- `scene_retry_attempts` 提供有界的当前 scene 重生成；只有验证通过的候选才提交到章节正文，失败时保留 `failed_segment`、违规码和重试证据。
- WorkflowStorage 以 append-only `workflow_scene_revisions` 保存每个候选 scene 的 revision ID、source digest、正文 hash、验证结果和提交状态；run detail 与只读 scene-revisions API 可在重启后恢复审计，不会把场景候选当作 Manuscript revision。
- 跨 Workflow resume 会沿当前 run 的 parent lineage（不包含兄弟分支）选择同一 Chapter Plan/source digest 下连续通过的最长 scene 前缀；只在父 run 于 segmented draft 阶段失败时自动启用，Review/Rewrite 失败仍保留最新整章正文。可通过 `scene_checkpoint_scene_id` 或 `scene_checkpoint_scene_order` 显式选择前缀，恢复后从下一场继续，checkpoint provenance/hash 会写入 Workflow metadata。
- 增加旧开场复写、跨章复述、章内重复、长度填充和计划越界的确定性检测。
- Review/Rewrite 获得更明确的 Chapter Plan、连续性、长度和事实提取契约。
- 失败保留为可恢复运行，不自动导入 Manuscript。

当前限制：POV、地点、参与者和 closing-state 的正文检查需要 Chapter Plan 在 `quality_contract` 中提供显式文本标记；未提供标记时不会进行猜测式语义判断。委员会默认仍是确定性模式；显式 `critic_mode=hybrid` 时已可独立调用七个专项 Critic，并保存模型路由、token、延迟和 prompt provenance。Workflow 级 `critic_budget_tokens`、剩余预算和 `rewrite_scope` 已接入；scene 级 targeted rewrite 会只复评受影响 Critic，并对未受影响维度做回归保护。Novel Orchestration 现累计跨章节评审 token/延迟/失败/估算成本并在任务摘要显示，`critic_routing=importance` 可按章序和 Arc 边界选择核心/完整委员会；Story State obligation report 已进入整章/分场景 Grounding，但书级人工校准和 scene revision 明细交互仍待实现。
- R4/R5 首个 Scene Engine/Committee 纵切已完成：`ScenePlanner` 将 Chapter Plan scene beats 编译为稳定、只读的 `SceneContract`，包括 POV、参与者、地点、时间、节奏、表面目标、冲突、揭露、turning point、opening/exit state、required state change 与字数预算；Grounding 将章节级和分场景 contract 提供给 Writer。当前已接入确定性 validator、有界当前场景重生成、append-only scene revision、lineage checkpoint 局部恢复、ReviewCommittee/Quality Vector 和七维确定性 Critic Panel。委员会只生成审计报告和 targeted rewrite plan，不写正文或 Canon；对 scene state change 与 Review 的 `story_state_proposal` 只做 advisory 对账，正式投影仍要求 accepted Manuscript。Chapter Grounding 还会读取当前章节的 Story State obligation report，以只读 `story_state_obligations` 注入整章/分场景 Writer 与 Critic context；逾期承诺由 Committee 生成 hard gate，due 窗口保持 advisory；无 Story State plan 时显式标记 `no_plan`，不阻塞旧项目。

### 4.7 临时 Provider 接口测试

- 工作台可对 Ollama、OpenAI-compatible 和 Anthropic 协议发送有界测试请求。
- API Key 只存在于当前请求，不持久化，也不返回给客户端。
- 错误输出进行长度限制和密钥清理。

该接口只验证临时连接，不改变后台 Workflow 的正式 Provider 配置。

### 4.8 只读章节质量基准

`backend/app/benchmarks/` 提供不接入正式 Orchestrator 的实验纵切：固定三场 Chapter Plan fixture 可生成短/中/长目标，`BenchmarkService` 在内存中运行 Draft、Review、必要的 Rewrite/Re-review，并汇总 Scene Contract validator、Review Committee/Quality Vector、review-required 原因、prompt/completion/total tokens、延迟、正文长度和配置单价下的估算费用。正常每场最多 3 次生成/补写；continuation 或首次完整场景候选若引入 80 字符精确重复，会在进入正文前整次拒绝、记录范围/原因/坐标/字符数/哈希并改变下一提示，每场只允许最多 2 次补偿，持续回抄最多 5 次后 fail closed。continuation 只暴露最后 400 个原始字符和完整正文摘要，Writer 的计划/场景上下文递归排除包含本场保留词的值；完整正文仍参与重复检测和最终验证。Committee 的安全 scene scope 会只改受影响场景，任何不完整边界均保守回退整章；重写后所有场景重新验证，无效目标只允许一次 contract repair。与原输入忽略空白后相同的 Rewrite 以 `unchanged_rewrite` 拒绝并有界重试，不能冒充修复。目标字数 90% 是确定性硬门；整章和单场景的 80 字符精确重复硬门未放宽。`BenchmarkReport` 与样本强制 `persisted=false`、`writes_performed=false`，不会写入 Novel、Canon、Manuscript、Story State 或 Orchestration。

人工质量校准使用独立 `HumanRating`，只生成 machine-minus-human `calibration_delta`；没有人工评分时报告明确为空，不能把模型分数称为人工验收。`backend/app/benchmarks/cli.py` 可选择场景、`mystery`/`romance`/`fantasy`/`realism` fixture profile 并输出实验 JSON 文件；四个 profile 共享同一受支持值契约，均保留 `short`/`medium`/`long` 坐标并生成题材独立的确定性 fixture digest。空场景选择不会静默运行默认套件。新增 `--blind-from-report`/`--blind-output` 导出不含机器评分的离线盲评包，以及 `--merge-report`/`--ratings` 不调用 Provider 的离线评分合并；未知样本 ID、未知 profile 和冲突参数 fail closed。

2026-09-19 DeepSeek V4.1 Flash 通过 Wanapis OpenAI-compatible 路径完成悬疑短/中篇探针。短篇第二轮机器 `pass`（3/3 场景、1934/1200 字符、overall 86、19,120 tokens、约 81.9 秒），作者人工评分 83，machine-minus-human 为 `+3`；中篇首轮与因果契约复测均为 `review_required`，作者评分 70，复测机器 overall 72。中篇暴露相邻状态锚点重复及暗号货签班次因果未充分交接，已在 Draft/Continuation/Rewrite/Review 增加 `CAUSAL_CONTINUITY_CONTRACT`，并明确 fixture 的“北门第三班货签”跨场景状态。原始报告、盲评包和评分文件均保持 candidate-only，不写入权威项目；短篇和中篇都不能代表全书质量验收。

OpenAI-compatible Terra 的悬疑/幻想 short v2 已于 2026-09-17 完成人工盲评：作者分别给出 80/85 分并判定通过；机器 overall 为 84/86，因此 rated 报告的 machine-minus-human delta 为 `+4`/`+1`。原始报告和 blind 包保持不可覆盖，评分合并不调用 Provider、不改变 candidate-only 边界。该结果只覆盖两个 short 样本，不代表 medium、long 或完整长篇已经验收。

OpenAI medium 首轮中，悬疑 v1 机器通过（3/3 场景、3,118/2,400 字符、overall 86、43,622 tokens、约 159.2 秒）；幻想 v1 在场景契约、长度和重复门均通过后仍因 `CH7-001` 节奏 finding 为 `review_required`（overall 84、61,586 tokens、约 319.0 秒）。该 finding 为低置信度、非 blocking、scene scope，但模型未提供 `scene_id`，因此既有安全策略回退整章并执行 3 次 Rewrite，复评仍保留问题。现在只有当完整 finding evidence 至少 12 个非空白字符并在全部场景中恰好唯一命中一个场景时，Benchmark 才回填场景坐标；歧义、短证据、未知坐标及 chapter/review scope 仍回退整章。报告只记录 evidence SHA-256，不额外复制正文证据。

幻想 medium 修复后 v2 在第三个 Draft 调用遇到第三方 503，作为 `provider_error` 保留；单次有界恢复 v3 虽完成全部调用，但机器仍为 `review_required`（3/3、3,635/2,400、overall 74、65,348 tokens、约 388.7 秒）。复评发现“继承者”没有前文来源的 major 连续性断裂、高潮后的机制重复解释和祁夜在身份辨认前被点名。由于包含 major chapter-scope finding，整章回退是预期行为，`finding_scene_localizations` 为空；因此真实模型路径尚未命中可安全局部定位的同类案例，当前证据只证明确定性边界和回归。

作者随后对 medium 文本人工校准：悬疑 v1 81 分（machine-minus-human `+5`），幻想 v3 72 分（`+2`），共同指出心理描写和环境氛围渲染略薄。Benchmark 的 Draft、Continuation 和 Rewrite 因此共享新的 `PROSE_BALANCE_CONTRACT`：每场用简短 POV 即时反应把外部事件转为行动，并用与冲突互动的具体感官细节建立氛围；两者必须改变注意、判断、动作或风险，禁止独立抒情、重复信息或填充字数。Review 只在存在正文证据的实质缺口时提出 issue，并要求 evidence 为连续原句。修复后幻想 medium v4 在第二个 Draft 遭遇 Wanapis/Cloudflare 524，作为 `provider_error` 保留（14,980 tokens）；没有最终正文，不能用来判断文风改进。端点恢复后的一次有界 v5 复测为机器 `pass`：3/3 场景、3,570/2,400 字符、overall 88、prose 92、emotion 91，3 Draft + 1 Review + 3 整章 Rewrite + 1 Re-review 共 50,312 tokens、约 422.0 秒。最终正文的环境与心理细节会改变人物行动和风险判断，但 1.49 倍目标长度及整章重写成本仍是明确代价；作者盲评为 80 分，并指出“掌心冷得像浸过河水”搭配不顺和“锁令”首次出现缺少上下文。该意见已加入 Draft/Continuation/Rewrite/Review 的自然语言与陌生术语共同契约，v5 rated 报告已离线保存。v6 机器复测随后通过：3/3 场景、3,740/2,400 字符、overall 85、prose 89、emotion 90，4 Draft + 1 Review 共 14,938 tokens、约 301.5 秒，无 Rewrite；正文已改为直接搭配并补充令牌功能上下文，blind 包已导出。作者人工复核 82 分并确认已经通顺，machine-minus-human 为 `+3`，达到 80 分人工线。

R8 固定 Book Brief 已覆盖 `mystery`、`fantasy`、`realism` 三套 `book_brief_fixture_v1` 输入，并直接复用生产 `BookBriefUpdate` schema。每套均为 80,000 字、4,000 字/章的完整创作契约，包含 premise、题材、受众、风格、POV、硬约束、结局和附加要求；生产 `NovelProjectService` round-trip 后均为 `ready_for_outline=true`、无 readiness blocker/advisory、估算 20 章。内容 digest 排除调用时绑定的 `expected_project_revision`，因此同一固定内容可复用在不同 Project revision 上，但 fixture version/profile/content 任一篡改仍 fail closed。CLI 的 `--book-brief-profile`/`--book-brief-output` 模式在 Settings/Provider 初始化前离线导出，强制 `persisted=false`/`writes_performed=false`，不新增表或写入权威数据。确定性测试覆盖章节 fixture digest、四题材 profile、盲评脱敏与离线合并、CLI/直接调用契约一致性、Writer 全路径保留词边界、有界结尾上下文、continuation/完整候选重复拒绝、补偿上限、scene/chapter scope 重写、单次 contract repair、无变化 Rewrite 拒绝、最终精确重复硬门、固定 Book Brief digest/tamper/CLI 离线导出及生产服务 round-trip（31/31）。

当前限制：`fantasy` 与 `realism` 已完成真实 Qwen 短/中/长及长档恢复复测，但尚未执行人工盲评。幻想长档和现实长档 v6 均已取得机器 PASS；现实 v3-v5 仍保留状态证据、Plot/Character、重写重复和无操作重写的失败演进，现实中档也保留重复/节奏失败证据。v6 未进入 Rewrite，因此 `unchanged_rewrite` 当前只有确定性回归证据。R8 固定 Book Brief 已完成。2026-09-05 隔离运行器 `scripts/r8_brief_to_edition_mystery_run.py` 已完成 clean8 受控验收：第 1-3 章真实生成、接受和 Story State 投影成功；第 4 章连续 4 次 Workflow 尝试均未过质量门（1 次 `review_parse_failed`、3 次 `max_revisions_reached`），最终按尝试上限阻断，未接受第 4 章、未冻结 Edition，证据保留在 `data/r8_brief_to_edition_mystery_clean8_20260905.json` 及隔离 Workflow 数据库。针对报告中 Qwen 将合法 registry ID 放入损坏键名的问题，Review 最终可选 payload salvage 现只在唯一格式正确的 ID 值存在时恢复键名，并继续交由 Story State 计划、状态机、精确证据和章节窗口校验；章节工作流专项 72/72 通过，随后 Docker 后端全量回归 837/837（310.904s）通过。完整 Brief-to-Edition PASS 仍未完成，下一步需复测该修复并保留 clean8 失败证据。真实运行必须在 Compose 中执行并保留 provider 不可用、解析失败、投影失败和 review_required 等非 PASS 结果。

当前 runner 已支持 `R8_BRIEF_TO_EDITION_PROVIDER` 与 `R8_BRIEF_TO_EDITION_MODEL`，默认跟随 OpenAI-compatible 配置；旧 Qwen 运行证据保持原样。已有 accepted Blueprint 的隔离副本可用于下一次 OpenAI Brief-to-Edition 运行，但完整长篇 PASS 仍未宣称。

Compose 真实样本（2026-08-25）已保留在 `data/qwen_chapter_benchmark_short.json`、`data/qwen_chapter_benchmark_medium.json`、`data/qwen_chapter_benchmark_long.json`、第二轮 `data/qwen_chapter_benchmark_short_v3.json`、边界失败样本 `data/qwen_chapter_benchmark_short_v4.json` 以及修复后 `data/qwen_chapter_benchmark_short_v5.json`、`data/qwen_chapter_benchmark_medium_v3.json`、`data/qwen_chapter_benchmark_long_v3.json`、重复门复测 `data/qwen_chapter_benchmark_short_v6.json`：第一轮短/中/长分别为 17,623 tokens/92.9 秒/overall 75/`review_required`、22,755/131.3 秒/78/`review_required`、26,665/140.4 秒/84/`review_required`；移除 Writer 可见未来 `reserved_terms` 后，短/中/长复测分别为 6,996 tokens/48.5 秒/overall 85、30,314 tokens/171.4 秒/overall 84、22,606 tokens/130.2 秒/overall 84；新增重复门后短样本 v6 为 7,026 tokens/51.3 秒/overall 82，3/3 场通过且重复门通过。所有样本均无人工评分；机器 PASS 不能作为质量接受或发布 PASS。对既有长样本检测到 441 字符精确重复，后续同类长样本必须阻断；中/长仍需人工检查语义重复和过度推进。

跨题材 `romance` 短样本 `data/qwen_chapter_benchmark_romance_short_v2.json` 为 `review_required`（1/3 场景、1461/1200 字符、overall 82、18,558 tokens、约 104.0 秒），长度/重复门通过但两场缺少状态变化证据；无 Provider/解析错误、无权威写入、无人工评分。该结果是稳定性证据，不是质量接受。

言情状态证据校准后，`data/qwen_chapter_benchmark_romance_short_v3.json` 为机器 `pass`（3/3 场景、1581/1200 字符、overall 85、9469 tokens、约 63.7 秒），`data/qwen_chapter_benchmark_romance_medium_v1.json` 也为机器 `pass`（3/3 场景、2769/2400 字符、overall 84、27,190 tokens、约 157.0 秒）；两者长度/重复门均通过且无权威写入。这是契约和跨长度机器证据，不是人工质量接受，言情长篇与人工盲评仍待完成。

R8 新题材首轮样本已保留：`data/qwen_chapter_benchmark_fantasy_short_v1.json` 为机器 `pass`（3/3 场景、1237/1200 字符、overall 82、7007 tokens、约 49.8 秒）。`data/qwen_chapter_benchmark_realism_short_v1.json` 为 `review_required`（2/3、1434/1200、overall 85），暴露第三场 knowledge transition 只允许“证词/隐瞒”而没有接受正文和 turning point 均使用的“承诺”；加入同义替代 marker、保持其他硬门不变后，`data/qwen_chapter_benchmark_realism_short_v2.json` 为机器 `pass`（3/3、1552/1200、overall 85、7294 tokens、约 45.8 秒）。三份样本均无 Provider/解析错误、人工评分或权威写入；机器 `pass` 不是人工质量接受。

幻想 v1 与现实 v2 的脱敏盲评包分别为 `data/qwen_chapter_benchmark_fantasy_short_v1_blind.json`、`data/qwen_chapter_benchmark_realism_short_v2_blind.json`；只包含稳定样本坐标和正文，不包含 provider、model、机器分数、Committee 或 token。

新题材中篇也已完成首轮：`data/qwen_chapter_benchmark_fantasy_medium_v1.json` 为机器 `pass`（3/3、2224/2400 字符、overall 85、8748 tokens、约 62.3 秒）。`data/qwen_chapter_benchmark_realism_medium_v1.json` 为 `review_required`（3/3 场景契约有效、2978/2400 字符、overall 70、29,274 tokens、约 159.5 秒）；生成与改写后仍包含 170 字符的场景内/整章精确重复，并有 `PACING-001`，说明重复与评审门禁在真实跨题材样本中正确阻断。两份报告均无 Provider/解析错误、人工评分或权威写入，并已导出对应脱敏盲评包；现实失败样本不会被随机重跑结果覆盖。

新题材长档首轮均为诚实的 `review_required`：幻想 `data/qwen_chapter_benchmark_fantasy_long_v1.json` 为 3/3 场景、4665/4800 字符、overall 76、43,101 tokens、约 224.8 秒，重复门报告整章 183 字符和 arrival/reveal 180/161 字符；现实 `data/qwen_chapter_benchmark_realism_long_v1.json` 为 3/3、5581/4800、overall 64、42,427 tokens、约 215.9 秒，报告整章 301 字符和三个场景 301/189/122 字符重复。两者长度门均通过，无 Provider/解析错误或权威写入，但 Draft/Rewrite/Re-review 后仍有重复。报告和对应脱敏盲评包均保留，后续应修复候选侧 continuation 恢复，而不是降低 80 字符硬门或随机重跑掩盖结果。

候选侧恢复复测保留了完整演进证据：幻想 v2/v3 分别命中 5/10 次重复补写，证明拒绝有效但完整正文锚定和固定调用数仍导致长度不足；改为 400 字符结尾上下文后，`data/qwen_chapter_benchmark_fantasy_long_v4.json` 机器 `pass`（3/3、5263/4800、overall 84、18,851 tokens、约 112.8 秒），重复与长度门通过。现实 v2 已清除重复但暴露章节 closing/hook 中的未来词；递归过滤所有保留词来源后，`data/qwen_chapter_benchmark_realism_long_v3.json` 达到 5698/4800、overall 85 且无未来词/精确重复，仍因第一场状态证据缺失和 `PLOT_001`/`CHAR_002` 为 `review_required`。最新报告及脱敏盲评包均保持只读、无人工评分；机器 PASS 不等于发布接受。

现实长档的后续证据继续保留而未覆盖：`realism_long_v4` 在整章重写后仍有 4974 字符精确重复，以 3/3、9454/4800、overall 84、54,594 tokens 的 `review_required` 暴露完整候选重复缺口；scene-scope 与单次 contract repair 接入后的 v5 只重写 arrival，但两次返回均未改变原文，最终为 2/3、5076/4800、overall 82、32,197 tokens 的 `review_required`。完整候选重复和 `unchanged_rewrite` 拒绝接入后，`data/qwen_chapter_benchmark_realism_long_v6.json` 机器 `pass`（3/3、5684/4800、overall 85、34,175 tokens、累计调用延迟约 249.1 秒）：11 次 Draft 中拒绝 4 次 continuation 重复和 1 次完整场景重复，单次 Review 通过且未发生 Rewrite。v6 脱敏盲评包已导出；无操作 Rewrite 的真实模型审计仍待下一次实际进入重写路径的样本验证。

Sprint 12A 当前最新工程门禁为：Benchmark 37/37（0.869s）、Docker Backend full 897/897（372.688s）、本轮涉及文件的容器内 `py_compile`、主 Compose + Worker overlay 配置、Backend 健康接口和 `git diff --check` 全部通过。Frontend 本轮未修改，上一轮 80/80 与 bundle verification（826,062 bytes）证据保留但未冒充本轮重跑。真实 Wanapis 对照保留 Sol 524、Terra short 修复前失败/修复后机器与人工结果，以及 medium 的 pass/provider_error/review_required 独立证据；幻想 medium v5 已人工 80 分，v6 已机器 PASS 并导出 score-free blind，仍等待人工评分。当前默认模型切换为 `OPENAI_MODEL=deepseek-v4.1-flash`，重启后必须先通过短连接探针再启动长篇任务；机器 PASS 不等于人工文学质量验收。

已从短篇报告导出 `data/qwen_chapter_benchmark_romance_short_v3_blind.json` 作为人工评分输入；盲评包不含模型、机器分数、委员会、token 或 provider 信息。人工评分合并仍是离线实验步骤，不会接受正文或投影 Story State。

---

## 5. 当前自动化验证

Book Brief 业务源码改动之前，同一发布后增强源码快照最近一次完整验证结果：

```text
Backend focused tests: 66 passed
Backend full regression: 595/595 passed in 132.196s
Frontend tests: 49/49 passed
Frontend production image build: passed
docker-compose config --quiet: passed
git diff --check: exit 0
```

2026-08-31 的当前增量把书级修订 Worker 的 `(updated_at, coordinator_id)` keyset 索引补入 schema v8 显式迁移和 required-index 契约，并完成共享 SQLite 多进程抢占、整批过期接管和隔离真实多容器共享卷 drill；Worker 12/12、Probe 2/2、64 行四进程首轮与三进程替代接管均已通过。此后 Edition 依次以 v4-v8 seal 加入运行页眉/页脚/页码、首页/起始页码、孤行寡行保护、章节右页起始和左右页差异页眉。2026-09-01 又以 `_edition_layout_v7` / v9 seal 加入 0-20 mm 镜像内侧装订线，以 `_edition_layout_v8` / v10 seal 加入装订外侧页码，并以 `_edition_layout_v9` / v11 seal 加入章节起始页隐藏页眉；历史 v3-v10 继续分别只摘要原 9/12/14/15/16/17/18/19 个版式字段。DOCX 使用章节 first-header 抑制页眉并显式保留 first-footer；EPUB 保留冻结版式元数据，但为通过 EPUBCheck 5.3.0 和保持可重排阅读器兼容，不再输出嵌套 margin-box、运行页眉/页脚、页码或 named first page，只保留页面/装订边距、章节换页和孤行控制。最终 DOCX/EPUB 另有只读、fail-closed 的 ZIP/OPC/OCF/package/nav/XHTML 结构预检；真实两章 v11 样书已通过该预检、EPUBCheck 5.3.0（0 error / 0 warning）以及 LibreOffice 26.8.0.3 DOCX -> PDF（75,724 bytes，PDF 头尾有效）。探针 5/5（1.147s）、Book Edition 24/24（19.640s）、Novel Export 7/7（1.779s）、Frontend 76/76 和 Backend full 801/801（325.804s）均已通过。2026-09-02 同类生产路径 DOCX 样书又在真实 Microsoft Word 中成功打开，无修复提示，人工确认封面、目录和两章正文显示正常；该项为人工 smoke，不宣称 Word 自动分页统计或 PDF 导出。复杂出版模板与实体阅读设备验证已按产品决策移出范围，不影响当前完成度。

R0 文档收口时的旧计数保留在历史记录中；当前会话再次确认 Backend full regression 709/709、Frontend 52/52、Python compileall、bundle 校验（677147 bytes）、Compose config、Backend 健康、Recovery GET/POST OpenAPI 路由和 `git diff --check`。Book Brief 改动后通过内存契约；当前 Blueprint workspace、全书 compilation、Global Director、Arc/Chapter batches、validator、Arc/Chapter 历史编辑/恢复及可恢复完整统一接受源码实际通过 31/31 内存 SQLite service/API tests，完整审核 UI通过 Frontend 44/44 和 App/BlueprintStudio SFC parse/script/template compile。Sprint 11D 的 Story State schema/storage/service/API/Grounding/migration 聚焦测试实际通过 17/17，full-book acceptance 到 StoryStatePlan 持久化/幂等专项测试通过 1/1。宿主 Python 仍缺少 `pytest`、`loguru` 和锁定运行依赖 `httpx`/`faiss`，宿主 Vite fresh build 仍受 Node 子进程 `spawn EPERM` 限制。

本轮 R6 Arc Review、Recovery Assessment 与受控恢复动作，以及 R7 Book Review finding ledger、Book Edition/Edition Export、书级修订分支、按需执行计划、修订 Workflow 入队/状态可见性、接受后 action ledger 和专用连续性复查报告纵切在 Compose backend 容器中实际验证：Backend full regression、Book Review 聚焦、Schema migration、Frontend 和 bundle 的最终数字见下方最新验证记录。接受后多章投影/replay 动作已补逐章成功、失败和阻断结果，单章异常不会丢失已完成章节的审计摘要；动作整体仍 fail-closed。随后又补入跨请求逐章 checkpoint：动作先写入 `processing`，每章完成后更新同一 attempt；失败/中断后使用新的 `retry:N` 幂等键只续跑未完成章节，已完成/no-change/not-required 章节不重复执行。checkpoint 带隐藏 accepted-source 指纹，Book Review 仅因投影状态变化产生新 digest 时仍可安全继承进度，章节 ID/revision/hash 变化则拒绝继承。接受后动作另有 15 分钟 processing 租约：活动租约拒绝并发 retry，过期租约追加 `action_lease_expired` blocker 后安全接管；单动作与批量动作每次持久化 checkpoint 时都会刷新隐藏租约心跳，并发门禁以心跳优先、旧记录以 `created_at` 兼容回退。心跳不进入 API `result`，也不需要数据库迁移。新增只读动作编排计划，并在其上增加显式计划确认的有限批量执行：请求绑定 assessment digest、plan digest、排序后的动作白名单和 `confirm_plan=true`；每一步重新读取计划并复用单动作 gate，失败/处理中即停止，嵌套 action ledger 与已完成步骤保留。Schema v7 又新增书级修订专用授权记录：授权仅绑定当前 novel/branch、assessment digest、plan digest、有序动作白名单、revision 与最长 24 小时 expiry；可查询、幂等创建、乐观撤销，并在授权批量执行的每一步前复核。授权证据写入 batch ledger，撤销/过期/范围漂移 fail closed，且固定 `authorizes_manuscript_acceptance=false`。Book Edition 进一步支持最大 5 MB 的 PNG/JPEG 封面：冻结 bytes 仅保存在私有 payload，API 只返回描述符；含封面的 Edition 使用 v2 seal，ZIP/DOCX/EPUB 返回前统一校验描述符、bytes、hash 和 seal，并分别交付原图、DrawingML 图片关系和 EPUB cover-image。宿主 Vite fresh build 仍受 Node `spawn EPERM` 限制。Book Edition、finding handling、revision branch action 和 continuity report 均不自动接受 Manuscript 或修改规划；只有 accepted revision 才能进入事实投影和 Story State replay。

---

本次 R7 书级修订专用授权纵切后的最终复核：

```text
Backend full regression: 801/801 passed in Docker (338.677s)
Book Review focused: 32/32 passed
Book Revision Worker focused: 12/12 passed
Book Revision multi-container Probe focused: 2/2 passed
Reader compatibility probe focused: 5/5 passed in Docker (4.152s)
Book Edition focused: 24/24 passed in Docker (21.056s)
Novel Export focused: 7/7 passed in Docker (5.830s)
Schema migration index contract: covered by Backend full regression
Release engineering focused: 15/15 passed
Frontend tests: 76/76 passed
Frontend bundle verification: passed (820232 bytes)
Frontend production image build: v11 passed (JS 298.97 kB, CSS 57.82 kB)
Python compileall: passed
docker-compose config --quiet: passed
docker-compose worker merge config: passed
git diff --check: exit 0
```

2026-09-04 在上述 R7 复核之后修复了一致性诊断回归：章节工作流现在会把经过实体安全校验但证据不在正文中的候选事实送入一致性引擎，以保留非阻断 `unsupported_evidence` 审计；检查完成后仍只保留正文精确证据，不能进入 Story State 或权威投影。定向一致性测试 20/20、Story State 19/19、Chapter Workflow 71/71 均通过；Docker 后端全量回归 836/836（361.800s）通过。Python compileall、主 Compose、worker merge Compose、带唯一卷名的多容器 drill Compose 和 `git diff --check` 也均通过。未迁移或修改实际生产数据库。

## 6. 当前未完成的目标能力

Worker identity note: `NOVELFORGE_BOOK_REVISION_COORDINATOR_WORKER_ID` can assign a unique node/process identity. It is carried only in internal idempotency keys, private lease tokens, and worker logs; SQLite compare-and-swap remains the cross-node ownership gate.

按 Roadmap 2.1，以下仍未完成：

- Book Brief 独立不可变修订、历史与 Project 来源追踪已于 2026-12-12 完成 v9 隔离迁移、恢复及运行时验证；既有 Project 投影与冻结 Blueprint 保持兼容。生产尚未获维护迁移授权，这项完成不代表 Brief→Edition 或正式发布已通过。
- Blueprint coverage已有embedding advisory与DeepSeek-only全书Critic advisory（默认完整compilation/Arc/Chapter，可显式foundation；纯候选辅助，不改变硬门）。foundation曾有语义误报，完整v2/v3曾因引文错位被拒；source_ids_v1随后在2400处来源离线验证并首次取得真实6弧/20章有效响应：6条引文全部通过，但仍review_required。主管复核2项明确支持、2项部分支持、2项不足以要求改稿，不是独立真人盲评。已增加一次性只读运行命令、原始失败证据保留及零新增模型调用重放；单样本不证明稳定性或语义正确，报告固定semantic_correctness_verified=false，不自动接受/改稿。
- 全书 Blueprint 的 POV 分布、承诺承载和伏笔/人物弧覆盖报告仍需随 R3 Story State 注册表深化；全包生成、逐项审核、恢复和统一接受已完成。
- 随写作状态持续更新的 Global Story Director，以及 Arc Director、Chapter Director；当前只有生成全书候选前的 Global Director 初始 contract。
- Scene Engine 的 Chapter/Scene contract、validator、分场景重试和 checkpoint 已完成首个纵切；仍需把富 Story State proposal 与真实 DeepSeek 评审证据做更深汇合，并补 checkpoint 前端可视化。
- Review JSON 已能提议并在 accepted 正文投影时验证富 Dynamic CharacterState 和有方向 RelationshipState；schema、幅度门、ledger 与 replay 已完成，模型输出的完整依赖环境回归待补。
- Foreshadow Registry 和 Narrative Question Registry 的 occurred-state transition 已支持结构化 proposal、ID/窗口/状态机校验；planned registry、窗口、状态机和到期报告已完成。
- Director 驱动、可根据已写内容调整的 Narrative Rhythm Controller；当前只有确定性初始节奏规格。
- 覆盖人物心理、关系、资源、伤势、伏笔、问题栈与 Arc 进度的完整 ChapterStateDelta；accepted-only world/knowledge adapter 和可重放 Novel State Snapshot 已完成。
- 七维 Continuity、Character、Plot、Emotion、Pacing、Prose、Originality Critics，以及 Quality Judge/Quality Vector/targeted rewrite 已接入；仍需真实 DeepSeek 人工校准和跨题材稳定性证据。
- Planner/Writer/Critic/Judge 独立模型路由。
- 作者一次授权后的生产生命周期、动态授权撤销/更新已完成首个纵切；Arc Review、Orchestration Recovery Assessment 与受控恢复动作首个纵切已完成，真实 DeepSeek 长章节校准和完整无人值守生命周期仍待补。
- Arc Review 通过 `GET /api/v1/novels/{novel_id}/arcs/{arc_id}/review` 汇总当前 Arc/Chapter Plan stale、accepted Manuscript 覆盖、实际/目标字数、Workflow Committee 质量证据、Critic failures 和 Story State due/overdue；只读、accepted-only、支持 `expected_arc_revision` 乐观门禁，输出 `pass`/`review_required`/`not_ready` 与 path 级 findings。
- Orchestration Recovery Assessment 通过 `GET /api/v1/novels/{novel_id}/orchestrations/{orchestration_id}/recovery` 汇总当前章节、Workflow/Committee 证据、规划绑定、前置 accepted checkpoint、候选接受状态、Arc Review 状态和受影响后续章节；支持 `expected_revision` 乐观门禁，输出 fail-closed 恢复状态、建议动作、阻断原因和可复用 checkpoint。该接口只读，不 enqueue、retry、accept 或修改任何权威状态。
- 受控恢复动作通过同路径 `POST` 提供，但必须先通过同一 `expected_revision` 的评估；仅允许评估明确授权的 `retry`、`advance`、`resume`，候选接受、刷新规划和 Arc Review 继续由各自领域接口完成，任何不安全动作均返回 409。成功动作追加 `orchestration_recovery_action` 事件，记录评估 revision、状态、建议动作、受影响章节和可复用 checkpoint。
- 书级编辑修订分支与下游影响分析已完成首个纵切：分支冻结 Book Review snapshot、Project revision、accepted Manuscript revision/hash 和规划 revisions，确定性计算直接章节、下游章节、连续性复查、事实投影复查、Story State replay 起点、受影响 Arc 和 planning refresh 标志；创建幂等、快照/Project revision 门禁、GET 列表/详情和前端 finding 选择均已接入。执行计划按分支展开时读取，ready task 可通过专用接口复用既有异步 Workflow；Workflow 列表只暴露受限的生成目标/branch/task 绑定，前端显示最新运行状态并复用显式 Manuscript import。Grounding 与 import 都回查真实 branch/task、规划 revisions 与 accepted source hash。分支和 Workflow candidate 均不直接改写正文或权威状态，仍需显式 accept。基础可配置冻结版式、书名页眉/页脚/页码、首页运行内容抑制、起始页码、孤行寡行保护、章节右页/奇数页起始、左右页差异页眉、镜像内侧装订线、装订外侧页码、章节起始页隐藏页眉、最终包内建结构预检和外部 EPUBCheck/LibreOffice 验收入口已完成；真实生成样书已通过 EPUBCheck、LibreOffice 和 Microsoft Word 人工 smoke。复杂模板与实体设备 smoke 已移出产品范围。
- R7 首个书级审核纵切已接入 `GET /api/v1/novels/{novel_id}/book-review`：只读汇总当前 Novel Plan/Story Arc/Chapter Plan、accepted Manuscript、Workflow/Committee 质量证据、字数偏差、跨章精确重复、stale、Story State 义务和稳定 `snapshot_token`；未接受候选不计入，来源 revision 不匹配和缺章会 fail closed。
- R7 Book Edition 首个冻结纵切已接入 `POST/GET /api/v1/novels/{novel_id}/editions`：仅允许 `Book Review.status == pass` 的 accepted-only 快照，冻结规划/正文 revision、正文 hash、Workflow 来源和审核报告；相同 snapshot 幂等，Project revision 竞态返回 409，Edition 为 append-only 且不回写任何权威故事状态。
- R7 Edition-bound 导出已接入：ZIP 使用 `GET /api/v1/novels/{novel_id}/editions/{edition_id}/export`，DOCX/EPUB 使用同路径追加 `/docx` 或 `/epub`；三种格式只读取冻结 Edition payload，校验章节坐标、chapter_count、正文 hash、冻结 Book Review 坐标和隐藏全载荷 seal。旧 Edition 没有 seal 时兼容回退到 Book Review 坐标对账；删除章节、损坏 JSON 或 seal 不匹配均在返回文件前 fail closed。冻结出版元数据、标题页/版权页、最大 5 MB PNG/JPEG 封面及其三格式内嵌均已完成。版式支持 A4/A5/Letter、字体/字号、边距、0-20 mm 装订线、行距、首行缩进、对齐、章节换页、章节右页起始、左右页差异页眉、章节起始页隐藏页眉、目录、书名页眉/页脚、页码、装订外侧页码、首页运行内容抑制、起始页码和孤行寡行保护；v3-v11 seal 逐级冻结能力，历史 v3-v10 分别固定为原 9/12/14/15/16/17/18/19 字段规范化。DOCX 使用 `w:widowControl`、`w:keepNext`、原生 `oddPage` section、`w:evenAndOddHeaders`、`w:titlePg`、first-header、`w:mirrorMargins`、section `w:gutter` 和左右页独立 footer relationship；EPUB 使用章节级 `widows`/`orphans`、标题避分页、`break-before:right` 和非对称内侧页边距，不输出 EPUBCheck 5.3.0 拒绝且阅读器支持不稳定的分页 margin-box。最终 DOCX/EPUB 字节另经内建 ZIP/OPC/OCF/package/nav/XHTML 结构预检，异常不会交付；独立 CLI 进一步调用 EPUBCheck 与 LibreOffice，只有真实执行均通过才 exit 0。重复导出确定性一致，并提供 Edition ID/编号响应头；24 章、约 70 万字符样本已完成 ZIP/DOCX/EPUB 交叉验证，真实两章 v11 样书也已通过 EPUBCheck、LibreOffice 及 Microsoft Word 人工打开/显示 smoke。旧 `/novels/{novel_id}/export` 保持兼容，不宣称使用冻结 Edition；复杂模板和实体阅读设备外部 smoke 已移出范围。
- R7 finding 人工处理纵切已接入：稳定 `finding_id` 绑定 Book Review snapshot、code、path 和 evidence digest；GET Book Review 保持只读，只有显式 PATCH 才写入独立 handling ledger 和追加事件。状态支持 `open`、`acknowledged`、`resolved`、`wont_fix`，使用乐观 revision；快照变化后旧记录标记 stale，任何人工状态都不会改变机器 status 或绕过 Edition 门禁。
- R7 Book Revision Branch 首个纵切已接入：`POST /api/v1/novels/{novel_id}/book-review/revision-branches` 创建 candidate-only、append-only 分支；execution plan 按需读取，`.../tasks/{task_id}/enqueue` 只把 ready task 放入现有 Workflow 队列。冻结 accepted 正文作为 Writer 修订基线，并在执行计划、Worker Grounding、Manuscript import 三处 fail closed 校验来源。前端已关联最新 Workflow 并提供显式 import，但不会自动 import、accept 或投影。
- Schema v8 书级修订跨请求协调器已接入：启动时冻结专用授权、assessment/plan digest、accepted-source 指纹和有序动作白名单；列表/详情/创建与 `/advance` 每次最多推进一个动作，持久化 revision、attempt、lease、checkpoint 和 blocker，支持浏览器刷新/请求中断后恢复。长耗时嵌套动作期间由请求内异步 heartbeat 持久化续租，心跳丢失在最终 compare-and-swap 处 fail closed。新增 opt-in `book-revision-worker` Compose profile，按更新时间公平调度 ready/可恢复协调器，每个协调器每轮最多一步，活动 waiting/running lease 跳过，过期 lease 通过同一授权/来源/乐观锁门禁恢复；Worker 在 novels schema 未 current 时不初始化 branch storage。授权撤销、过期、来源或范围漂移、并发 lease 和乐观 revision 冲突均 fail closed；协调器不 enqueue、import 或 accept Manuscript。
- Worker 的 keyset 扫描索引已由 schema v8 离线迁移显式创建并纳入完整性契约，不再依赖运行期 storage 初始化补建；单行独立进程共享 SQLite 抢占/过期接管已通过完整回归，64 行 backlog 的四进程竞争与整批重启接管已通过 Worker 容器专项 12/12，隔离真实多容器共享挂载 drill 也已通过。
- 新增隔离的多容器共享挂载 drill：独立 Compose service 不继承生产 `./data`，所有 SQLite/FAISS 路径都指向唯一命名卷 `/app/drill-data`；PowerShell 编排 4 个首轮容器、1 个活动租约抢占容器和 3 个替代容器，核对 64 行每行唯一 revision 2、活动租约零接管，以及过期后每行 revision 3 且 action attempt 仍为 1。脚本只删除精确前缀的本次容器和卷，不启停现有服务。作者已实际执行并得到 `BOOK_REVISION_MULTICONTAINER_DRILL=OK`、`COORDINATORS=64`、`FIRST_WAVE_WORKERS=4`、`RESTART_WAVE_WORKERS=3`；新增 2 项路径守卫/恢复契约单测通过（1.483s），最终 Backend full 787/787（312.588s）通过。
- 正文审核现在明确区分 accepted 与 pending candidate：Manuscript chapter 列表/详情只读计算并暴露最新候选的 `latest_source_workflow_run_id`，正文页显示书级修订分支或普通章节 Workflow 来源，并提供候选相对 accepted 基线的首处变化和有限片段预览。书级修订分支另有只读 post-acceptance assessment，比较冻结来源与当前 accepted revision/hash，识别候选待接受、分支候选已接受及分支外改动，读取 Fact Projection/Story State outbox 状态，列出连续性复查、事实投影复查和 Story State replay 范围，并给出带 `assessment_digest` 的 fail-closed 推荐动作；评估本身不 enqueue、accept、reproject、replay 或写权威状态。新增专用只读连续性报告 `.../post-acceptance-assessment/continuity-recheck`，按分支受影响章节筛选当前 Book Review findings，生成稳定 `report_digest`，并在前端分支面板展示检查范围、问题数和重试入口。`.../post-acceptance-assessment/actions` 显式动作 API 与 append-only action ledger 支持 `refresh_book_review`、`retry_fact_projection`、`retry_story_state_projection`、`run_continuity_recheck`、`replay_story_state`；均要求当前 digest 和幂等键，过期评估返回 409，失败动作保留 blocker/审计证据，只有 accepted revision 才允许投影或重放。前端现可直接执行当前评估推荐动作，按稳定幂等键记录并在刷新后恢复最近 20 条动作审计；投影/复查结果按多章完成与失败数量汇总，失败/中断后按确定性 `retry:N` 新 attempt 续跑未完成章节，processing 记录可恢复，仍不自动接受 Manuscript 或绕过任何门禁。
- 接受候选后的全书编排推进已收紧：书级修订候选不会推进普通全书任务；普通全书任务只有在当前 step 的 `manuscript_chapter_id`、`candidate_revision` 和 `workflow_run_id` 与刚接受候选全部精确匹配时才会推进，避免并行运行或旧候选被误消费。
- 对现有 `fantasy`、`realism` 短/中/长及失败演进包开展多题材人工盲评；从已固定的 `mystery`、`fantasy`、`realism` Book Brief 中选择一套，完成至少一部长篇 Brief-to-Edition 无数据修补发布证据。下一次真实进入 Rewrite 的样本还需核对无变化候选拒绝审计。
- 人工盲评输入现在严格拒绝布尔/字符串/非有限分数，原始报告和盲评包使用独占写出保护；重复 sample ID fail closed。无机器向量的人工评分仍保留计数，但不伪造 calibration delta。专项 benchmark 回归为 45/45；这仍是离线证据链改进，不等同于人工评分已补齐。

这些是当前产品主线；插件市场扩展、社交功能和无关 Provider 扩展不是近期优先级。

---

## 7. 不变的安全与领域边界

1. 未接受候选不得污染正式 Plan、Manuscript、Memory、FAISS 或 Temporal Graph。
2. Director、Critic、Judge 和 LLM State Delta 不得直接写 Canon。
3. 正式状态变化必须绑定来源 revision、正文证据、知识范围和章节有效性。
4. 自动成书不得通过降低阈值、忽略 stale 或删除失败记录继续。
5. 现有数据库和验收数据不得为了测试通过而删除。
6. 规划、正文和状态 revision 必须可恢复、可审计、可重放。

---

## 8. 当前下一步

```text
R0 当前基线收口
  -> R1 Book Brief 与大纲包候选
  -> R2 全书蓝图编译器
  -> R3 Dynamic Story State
  -> R4 Director Chain + Scene Engine
  -> R5 Critic Committee + Quality Judge
  -> R6 Autonomous Book Orchestrator
  -> R7 Book Edition / Reader Export
  -> R8 长篇质量基准与发布
```

R0 已收口。R1/R2 功能闭环已完成。R3-R5 的 accepted-only Story State、Scene Engine 和专项质量委员会已接入；R6 授权、Arc Review 与恢复纵切已接入；R7 Book Review、finding ledger、Edition 与三格式导出、修订分支、按需执行计划、ready task Workflow 入队、显式接受后受控动作链和书级修订专用授权 scope 首个纵切已接入。多章动作已具备逐章结果审计、跨请求 checkpoint、显式 retry 断点续跑、checkpoint 租约续期、有限批量执行和精确授权审计；大型/损坏 Edition 导出验证、基础标题页/版权页、冻结封面二进制、可配置冻结版式、首页/页码控制、孤行寡行保护、章节右页起始、左右页差异页眉、镜像内侧装订线、装订外侧页码、章节起始页隐藏页眉、内建最终包结构预检及 EPUBCheck/LibreOffice 外部验收入口已完成，真实样书也已通过 EPUBCheck、LibreOffice 与 Microsoft Word 人工 smoke。schema v8 授权驱动的跨请求自动协调器已接入，单步长动作具备请求内 lease heartbeat，opt-in 独立 worker 调度首个纵切已接入，Worker keyset 索引也已纳入显式 migration 契约，隔离真实多容器共享卷恢复 drill 已完成；复杂出版模板和实体阅读设备 smoke 已移出范围。R8 章节级四题材 fixture、真实 Qwen 长档恢复和悬疑/幻想/现实主义三套固定 Book Brief 已完成当前纵切；OpenAI 悬疑/幻想 short v2 人工盲评已通过，下一步是 medium 跨题材探针、更广人工校准与至少一套 Brief-to-Edition 长篇证据。现有章节 Orchestrator 授权仍只覆盖绑定 Chapter Workflow 的候选自动接受，不能挪作书级动作授权。
