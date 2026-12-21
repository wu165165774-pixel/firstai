# Changelog

## 2026-12-21 — Brief 要求覆盖审计修正

- Blueprint 覆盖核验升级至 `intent_polarity_v6`，识别句中间的“必须”和禁止要求，并允许完整要求原句跨逗号作为精确证据。复合句中只找到部分支撑时继续标记未解决；反向证据仍按硬冲突处理。
- Story Bible 与 Novel Plan 生成提示逐项列出 Brief 要求，要求在相关字段以完整原文锚定并实际落实。锚点只帮助确定性覆盖定位，后续逐章质量审读不变。
- Blueprint 覆盖核验继续升级至 `intent_polarity_v7_chapter_progression`。明确要求每章推进的 Brief 现在必须在预计章节范围内为每章提供有目标章号的主线节拍，并在节拍摘要或目的中写明非重复的证据、关系或行动状态变化及其原因。完整要求原句、Novel Plan 顶层元数据和缺失章号都不能代替逐章证据。普通项目继续使用原有节拍分布方式。
- Blueprint 覆盖核验升级至 `intent_polarity_v8`，将“并非”识别为否定语境，避免把明确否定禁止项的文本误判为冲突。只出现语义短语但没有完整要求原句时仍标为未解决，完整计划证据仍须通过原有校验。旧覆盖记录须按新版本重新校验。
- 逐章契约进入 Novel Plan 生成重试校验和覆盖审计。后续 Chapter Plan、正文、全书质量门仍需独立核查实际落实，候选状态字段本身不构成正文质量 PASS。
- 修复自动成书尝试预算分配。仅当已保存 Story Bible 候选后，Novel Plan 至少两次生成候选并由 `BlueprintCandidateValidationError` 拒绝，且拒绝证据与当前运行状态完整对齐时，才允许一次第 5 次 Novel Plan 生成。余额不足、手动停止、状态恢复不一致、缺少候选摘要或非质量校验异常均不会触发额外尝试；第 5 次仍经过完整质量门，质量门未通过仍会阻止后续流程。
- R5 保留为失败证据：四次 Story Bible 阶段尝试均未通过，因此没有触发 Novel Plan 或第 5 次计划重试。R5 同时定位到物证门把“与具名人物接触”误判为触摸物证；现在按已登记人名区分人际接触与证物直接宾语，并保留直接接触物证及同句独立物理操作的阻断测试。
- Blueprint 专项测试 115 项通过，108 个子测试通过。测试在无网络、只读源码容器中运行。

## 2026-12-20 — 忽略旧版验收工件的发布洁净度修正

- 发布源洁净度检查现在区分 Git 忽略的数据产物与实际发行源码。与当前发布版本和必需 Sprint 无关的旧验收文件不会阻止门禁；被忽略但会打包的源码，以及会影响当前验收汇总的隐藏记录仍然阻断。
- 新增回归覆盖旧版接受记录、隐藏的必需记录和隐藏源码。Release Engineering 定向测试 41 项通过；断网隔离 Backend 全量回归 2,194 passed、13 skipped、1,612 subtests passed。Compose 校验、源码编译和 `git diff --check` 通过。
- 当前本地仍有 212 项可见发行输入未提交，正式来源提交与 Roadmap 清单仍未完成。

## 2026-12-19 — 10E 登记护栏与发布顺序复核

- 新增 `promote-10e-acceptance`，从干净来源提交登记完整的当前版 10E PASS。它核验来源和脚本摘要、版本一致性、质量/字数、DeepSeek、事实投影、导出、当前 schema 迁移与生产库未改变；只允许以新版本 PASS 替换与 HEAD 完全一致的旧版本 10E 记录，旧版仍保留在 Git 历史。
- 修正发布收口文档的先后关系，先来源提交，再 10E 旅程及验收记录提交，之后同一发布提交上的正式工程演练、本地门禁、获授权的 Hosted CI/Release 和最终 Roadmap 清单。仓库现有“完整验收前不得提交”规则与来源提交前置条件相冲突，尚未获项目负责人决定，因此没有创建提交或更改该规则。
- Release Engineering 39 项和 Roadmap readiness 67 项定向测试通过；断网、数据临时文件系统的 Linux 后端全量回归为 2,192 passed、13 skipped、1,612 subtests passed。生产小说库哈希未变。

## 2026-12-18 — Hosted 测试路径与只读日志启动修复

- Hosted CI 与 Release 的 Backend 测试环境把 `backend/tests` 加入 `PYTHONPATH`，保证包式收集时可以导入测试共用的 SQLite helper。
- Logger 启动时创建文件日志目录；只读环境不能写入文件日志时发出告警并继续使用标准输出，避免日志路径阻断服务导入。
- 增加 workflow 配置及干净目录启动 Logger 的回归。Backend 全量回归 2,183 passed、13 skipped；Frontend 95/95，Vite 生产构建及 bundle 核验通过。
- 这只证明本地隔离运行结果。对应 Hosted CI 还未在新提交运行，1.1.0 发布与 Roadmap 2.1 验收仍未完成。

## 2026-12-17 — Roadmap 2.1 发布候选 `1.1.0`

- 准备为 Roadmap 2.1 收口使用新稳定版本 `1.1.0`，保留既有 `v1.0.0` tag 与 GitHub Release 不变。
- 发布兼容性矩阵增加从 `1.0.0` / schema 1 升级并执行 schema migration 的路径，及新版本降级至 `1.0.0` 的受控回滚路径。新 schema 上回滚仍要求从升级前备份恢复。
- Sprint 10E 隔离产品旅程支持显式目标版本与基线版本，默认核验新版本相对已发布基线的升级与回滚策略。
- 这仍是本地候选。创建正式提交和 tag 前须完成本地产品旅程、整书质量、完整回归、兼容策略、隔离迁移/恢复/回滚预演和本地 Go/No-Go。正式干净提交上的最终工程证据及 Hosted CI/Release 只能在该提交或 tag 存在后取得，随后再组装并核验 Roadmap 2.1 完成清单。此顺序不授权推送或对外发布。

## 2026-12-16 — 豁免真人盲读评分

- 按项目负责人决定，将独立真人盲读评分从 Roadmap 2.1 本次完成门槛中豁免。版本 2 的 readiness contract 与正式清单明确记录 `waived_by_user` 和豁免原因，不伪造评分、读者或组织者见证。
- 自动成书、DeepSeek 来源、整书机器质量、连续性硬门、导出、迁移、回滚、恢复及 Hosted Release 门槛保持不变。真人反馈入口继续可用于后续迭代，提交评分时仍执行现有完整核验。
- 断网容器中的 Roadmap readiness 与 release engineering 专项回归共 91 项通过。宿主 Python 缺少 `pydantic_settings`，因此专项测试在隔离容器运行；后端全量回归尚待执行。

## 2026-12-16 — Edition 复核接受事实与非阻断诊断

- 第55轮全书初次只读预检因第2章 `FACT-002` 的错误逐字引文记录而拒绝。该事实已被章节工作流过滤，未进入 Manuscript 接受事实集；Workflow 保留的诊断明确为 `unsupported_evidence`、`blocking=false`。Edition 原先要求所有诊断列表为空，和章节接受语义不一致。
- Edition 复核现在从只读 Novel 数据库读取冻结的 Manuscript 修订，核对正文、正文摘要、Workflow 版本及接受事实列表。对冲突只允许一种窄情形继续，即原始审读可重放、候选事实 ID 唯一、引文逐字及归一化后均不在正文、诊断来源精确对应，且该事实未出现在审读结果或接受修订中。所有阻断冲突、其他冲突、错误或来源不符继续阻断。
- 新增 `tests/test_edition_quality.py` 覆盖允许和拒绝边界，扩充 Roadmap 合成夹具以包含真实 Manuscript 修订与事实绑定。隔离后端全量 `2183 passed, 13 skipped, 122 warnings, 1608 subtests passed`。三套 Compose 配置、`git diff --check` 和新增文档尾随空白检查均通过。
- 在只读挂载的第55轮恢复副本上实际重跑 `roadmap-check-book`，返回 `result=ok`、`scope=book_only`，20章、84,698字，20项自动接受，最小章节总分82、最小维度82、重复章节对0。作品为技术恢复后的自动成书，因此 `automatic_baseline=null`、`recovery_recorded=true`。真人盲读未评估，发布决定仍为pending。此次只改核验代码与测试，没有修改正文、接受记录、恢复副本或生产数据库，没有文本模型调用。

## 2026-12-14 — v13 DeepSeek余额停止与受控恢复入口

- 以v13隔离项目克隆演练当前schema9的真实备份/恢复/运行态重启、旧版迁移、重复升级和同源回滚，结果PASS、10文件当前恢复、9文件legacy、0文本模型调用，副本与源数据未变。源码仍为dirty rehearsal，`source_commit=null`，不能替代正式发布提交绑定的迁移证据。
- v13 沿用 Brief v3 与独立授权，生成6条 Story Arc 和4条 Chapter Plan 候选后，第5章规划收到 DeepSeek HTTP 402。自动流程安全终止，未自动重试，不接受规划或生成正文。隔离数据完整，生产小说库未变。
- 普通恢复继续拒绝 HTTP 402 检查点。新增显式余额恢复标志及操作者提供的 Blueprint 原文 SHA-256，严格匹配单次审核前 DeepSeek 402，写入恢复事件并保留失败历史/预算。恢复不会自行启动，额外自动重试被禁止。授权不变且仍须有效。
- 新增恢复成功/错误输入/已审读与重复恢复拒绝测试。`test_r8_autobook` 42/42；最后代码变更后的隔离后端 `1993 tests in 89.071s — OK (skipped=8)`。基础、Worker overlay、隔离测试三套 Compose、Python `py_compile`、PowerShell AST 和 `git diff --check` 均通过。v13同授权和同原SHA的断网恢复预检 `preflight_passed`, 模型调用0；生产小说库SHA保持不变。真实恢复待 DeepSeek 额度补充。

## 2026-12-14 — v12 失败分析与错名/覆盖格式提示修复

- 只读复核 v12 原始 Blueprint 事件，确认四次 Story Bible 尝试后停止于 `pending_story_bible`，没有接受 Story Bible、规划或正文。旧目录、候选、审读输出与授权保持原样。
- 明确区分记忆中的说话人、受话人/小名持有人、后续误叫者和台上被叫对象。加入与 Brief 人物一致的错名例子，防止 reviewer 把“陈守义对何阿牛说‘阿牛……’”和后来台上误叫陈守义混为矛盾。要求仍须在正文候选和来源审读中具体成立。
- 为 `author_layer_coverage` 逐字列出五个允许字段，并禁止 `status` 等额外项；纠错提示重复格式合同。保持 `extra="forbid"`，不放宽 schema。
- 定向 `73/73`、隔离后端全量 `1991 tests in 86.183s — OK (skipped=8)`。三套 Compose 配置与 `git diff --check` 均通过。v13 使用 Brief v3 原件、新目录和独立授权，仍待断网预检后启动。

## 2026-12-14 — 全书规划审读预算版本化为 v7

- v11 已生成 6 弧、20 章、目标 80,000 字候选规划。全书 DeepSeek 审读在 12,000-token 上限返回非空截断内容，`finish_reason=length`。系统拒绝接受规划并停止；候选和原始审读保留。该非空截断不满足空响应恢复条件。
- 新自定义规划使用 `finding_schema_version=7`，保留结构化发现、作者要求、来源归因、弧/章证据、完整 findings 和强制全章/全弧检查，扩展单次报告预算至 32,000 tokens。新增压缩重复解释的指令，明确不得省略问题或引文，不能完整输出时继续阻断。历史版本仍按各自原提示与请求预算核验。
- v7 提示、DeepSeek 请求参数、审读证据重放和主管分支版本绑定已实现。定向 `92 tests in 0.762s — OK`；隔离后端全量 `1990 tests in 86.635s — OK (skipped=8)`。v12 终态和后续 v13 计划见本文件前一节。

## 2026-12-14 — v10“对应”关系解析修复与 v11 启动

- v10 的四次 Story Bible 尝试均未通过。关系解析将“对应盛小楼”“对应他”误报为未登记人物；另一候选被 DeepSeek grounding review 按 Brief 中的记忆归属、错叫因果和人物关系要求拒绝。所有 v10 候选及审读证据保留，未接受规划或生成正文。
- 修复关系描述扫描中“对应”被通用“对”前缀截取的问题。被识别为已登记人名或代词的对应对象跳过该误报路径，清晰引介的真实未登记姓名继续拦截。只读重放 v10 记录确认误报消失，相关 Planner/Story Bible/grounding review 定向测试及后端全量回归通过。
- 后端全量 `1990 tests in 89.738s — OK (skipped=8)`。基础、Worker overlay、隔离测试三套 Compose 配置及 `git diff --check` 均通过。
- v11 使用 Brief v3 原件和独立规划/Edition 授权，断网预检通过，DeepSeek 模型调用数为0。真实隔离运行完成 Story Bible、Novel Plan、6 弧和 20 章候选规划。全书审读截断并被门禁拒绝。生产数据库和服务未触碰。

## 2026-12-14 — v8失败证据复核与关系文本人名边界

- v8 灯下有春山隔离运行用尽四次故事圣经尝试并保留失败历史。来源审读仍阻断昵称身份/关系/记忆因果不一致、春山图画者分工不清和概括性署名动机，没有接受规划或生成正文。
- 修正自由关系文本人名识别将“应的人”误报为未登记人物的问题。带结构助词“的”的片段不再满足中文姓名形态，结构化关系目标仍严格匹配；“应天明”和“欧阳明”等未登记姓名仍受阻断。
- 定向 Planner、Story Bible、来源审读与 Blueprint 回归 288 项通过；隔离后端全量 `1988 tests in 89.380s — OK (skipped=8)`。Compose 三套配置检查通过。Brief v3 原件与 v1–v8 隔离记录均保留，下一轮必须使用全新 v9 目录与授权。

## 2026-12-14 — 作者层委托要求的逐项覆盖证据

- v9 实测发现，故事圣经 DeepSeek grounding review 已经以 pass 和零 findings 确认委托谜底答案完整，但机器覆盖报告因长文本要求 `validation_method=none` 仍保留 unresolved，自动流程在 Arc 前终止。
- grounding review 现在必须对每条明确要求在 Brief 作者层处理的附加要求返回逐项 Brief 与 Story Bible 原文引用。覆盖器校验 DeepSeek 来源、原始响应摘要、Brief/候选摘要、唯一 requirement ID 和双方引用；只对这些具有有效证据的委托作者层要求标记 `deepseek_grounded`。普通要求、冲突、缺引文、报告 findings 或候选漂移继续保持未解/阻断。
- 覆盖校验版本升至 `intent_polarity_v3`。专项 174 项通过；隔离后端全量 `1990 tests in 89.536s — OK (skipped=8)`。基础、Worker overlay 与隔离测试三套 Compose 配置及 `git diff --check` 均通过。Brief v3 与 v1–v9 隔离记录保持不变。本修复尚未用于真实隔离长篇，下一轮使用新目录和新授权。

## 2026-12-14 — DeepSeek 超时恢复与作者层谜底覆盖

- v7 隔离运行保留四次失败尝试，没有接受故事圣经或进入正文。前三个候选未落实 Brief 委托的具名画者分工、单署名具体利害与记忆原话/判断依据；全书审读另有一处把一般绘画经历误推为具体画作分工矛盾。第四次输出的两个时间线事件为空，结构校验拒绝。原始 candidates、审读和错误事件均留在 v7。
- 修正作者层委托与一般物证来源提示的冲突，明确只有直接回答委托问题所需的创作事实获得授权，并将完整答案集中在一个 `timeline[].hidden_truth` 字段，允许它使用带标签的精炼长句。定向修复提示保留该授权、要求补齐每项答案并维持角色知识边界。审读提示不再从人物常规技能或职业推断其在某一具体作品上的分工矛盾，未放宽确切来源引用或阻断问题门。
- 新增相关提示与恢复路径回归。Story Bible、grounding review 和 Blueprint 专项 `163 tests` 通过。最新代码后端全量 `1987 tests in 87.216s — OK (skipped=8)`。7项缺历史fixture及1项PowerShell宿主限制导致的跳过仍按原记录保留。Compose 配置及 `git diff --check` 在文档补记后重跑。下一次使用 Brief v3 同一 SHA、全新 v8 隔离目录和独立授权；不得续跑已用尽阶段尝试的 v7，也不得把失败候选接受为正史。
- 真实长篇《灯下有春山》首次运行时，第16章两次规划请求均约16秒后以 `Request timed out` 结束。检查发现专用 DeepSeek 客户端没有显式时限，SDK 使用过短默认值。增加 `DEEPSEEK_REQUEST_TIMEOUT_SECONDS`（默认600秒）和 `DEEPSEEK_MAX_RETRIES`（默认2），有独立测试覆盖传给 SDK 的设置。
- 新增受限的一次性超时规划恢复：仅限匹配的 DeepSeek、自定义 Brief、质量审读前、所有失败均为该类请求超时且尚无恢复授权的停止点。原有候选与错误保留，恢复前只读核验 Brief、时间线和覆盖。错误完成时间戳不再被误认作完整规划验收；部分接受报告不会跳过规划。227项云适配器、自动入口、Blueprint、故事圣经和覆盖专项测试通过。
- 真实重试完成20章章纲后，全书审读发现8项 major。一次自动修订后的模型审读报告缺少必需的状态、摘要字段且列出未解决要求，因此既有自动门拒绝接受。样本确认 Brief 的“作者层先想清答案”在旧流程里可能只被词面覆盖。对明确委托核心谜底并要求先定答案的 Brief，故事圣经阶段现在加入结构化设计指令，并执行 DeepSeek 具体人物/行为/因果的独立来源审读，在昂贵弧纲生成前门控。新用例覆盖提示、触发条件和审读指令。
- 当前《灯下有春山》保留为未接受、未写正文的失败规划证据；谜底仍缺具体人物与因果，不将审读拒绝视作通过。仅 DeepSeek 文本模型，未读写生产数据库，未提交或发布。下一次真实运行需使用新隔离目录和完整 Brief 哈希。
- 第二个隔离运行的四次故事圣经尝试暴露关系描述误报，把“雨夜临时”“当年”“亡夫还票”等普通片段当成人名。校验器增加针对性常见片段处理，并在描述以已登记短名直接接动作时保留该人物识别。结构化目标仍按精确规范名核对，真正未登记姓名仍阻断。回归覆盖候选中的全部失败短语，Planner 122 项、Story Bible 50 项、Brief coverage 6 项以及后端全量 1981 项通过（8 项跳过）。v2 仍保留失败状态，没有接受规划或生成正文。下一轮必须用新隔离目录。
- 第三次独立运行发现关系描述还会把“不同演法”“同意不署名”“同画春山图”“同走旧驿道”拆成姓名。解析器现在跳过“同”与常见动作组成的词语，并将“山路”“演法”等普通描述词排除。回归同时确认后续未登记的“欧阳明”仍被拒绝。新增边界用例和最新全量后端 `1982` 项实际通过（跳过8项）；失败候选未接受，未进入故事圣经来源审读。
- 第四次运行的独立审读确认谜底仍缺具体指向人物、记忆原话和错叫因果，画作贡献也未逐项明确，并拒绝多项未由 Brief 授权的人物秘密。增加“小名指向者须与亡夫为不同人物”等更具体作者要求，另存为 Brief v3，不覆盖先前版本。Brief v3 的离线预检通过，DeepSeek 模型调用数为0；新隔离运行尚待启动。
- v5 证实只补普通词黑名单会不断遇到新误报。关系自由文本现在使用常见姓氏/复姓及阿字小名识别未登记姓名，并保留“的”字结构、组织名和已标注身份的校验；结构化 target_name 仍严格精确匹配。Story Bible 生成提示也逐项列出委托谜底必须回答的姓名、关系、记忆原话、错叫依据、画者分工和角色已知范围。新增回归在修正7个过宽过滤的既有负例后，后端最新全量 `1983 tests in 89.103s — OK (skipped=8)`。

## 2026-12-12 — v9 恢复运行态与 DeepSeek 冻结蓝图兼容

- 新隔离运行态演练命令：v9备份只读、新目录恢复、临时loopback Uvicorn、逐项目HTTP Brief内容hash/历史/source一致性、逐Blueprint冻结Brief完整JSON与来源/接受检查点对照；检查后小说/候选行不变、源备份hash不变、临时服务停止。无文本模型调用或生产操作。
- 81项目/1历史蓝图实际启动通过；当前DeepSeek源显式包含时间戳候选库后另做v9迁移/恢复/回滚及HTTP验证，1项目/1蓝图保持run88/candidate3/compilation2、is_stale=false。证据roadmap21_brief_history_fantasy_v9_20261212/drill01与runtime02，不覆盖原始源，不接受小说。
- 修正演练脚本将OpenAI兼容传输误判为非DeepSeek的断言，应用策略不变；子进程无关key清空。新增运行态E2E、自定义候选库和安全门测试。定向114 passed/6 subtests，最终Backend1605 passed/7 skipped/405 subtests（71.60s），Frontend89/89、build/bundle849375 bytes、compileall与三套Compose通过。7 skip缺历史fixture，未补造/删数据。未提交/tag，长篇质量与最终发布仍未完成。

## 2026-12-12 — Book Brief 不可变历史与 schema v9

- Brief 内容独立递增、准确映射每个 Project revision；直接 Project/typed Brief 更新同事务记录，非内容变更复用 Brief 版本。内容/快照双hash、四个不可变触发器与只读分页/详情/来源API；工作台总览可只读查看历史。冻结 Blueprint/BookBrief 原格式不变，不改正文或接受候选。
- 显式 v9 迁移只记录当前可证实的旧库baseline，未知过去404，不偷偷迁移已有库。缺迁移/触发器/快照完整性问题409。兼容清单更新至9；发布门继续拒绝旧schema迁移证据，没有把历史v8演练改写为9。
- 新隔离演练命令在只读挂载的真实v8源实跑81个项目、10文件：既有行保留、幂等、历史恢复一致、拒绝覆盖与v8回滚hash一致；源hash不变、模型调用0、生产写入0。证据roadmap21_brief_history_v9_20261212/drill01；仅是未提交工作树工程证据，不是最终发布/文学质量通过。
- 定向98 passed / 7 subtests；新增演练与readiness联动后专项66 passed / 4 subtests；最终Backend1603 passed / 7 skipped / 405 subtests（66.52s），Frontend89/89、Vite build、bundle849375 bytes、compileall和三套Compose通过。第一次full的10项失败来自测试fixture硬编码v8，已修正并保留旧schema拒绝断言。正式小说库/候选源未改，未重建常驻服务、未提交/tag；Roadmap 2.1仍未完成。

## 2026-12-12 — Critic 首次真实来源编号全书响应与只读运行器

- 来源编号协议首次真实DeepSeek全书复验返回有效advisory：deepseek-flash、6弧/20章、78632 prompt / 1555 completion tokens、6条引文全部命中，结论仍review_required，不是小说质量或接受PASS。旧失败证据均保留；没有放宽门禁、修补响应或改小说。
- 虚拟主管逐条复核：2项明确支持、2项部分支持、2项不足以要求改稿；不补造自献方法、制度权限或除名因果。这不是独立真人盲评。完整原始证据在critic_fullbook_deepseek_v4_sourceids_20261212/。
- 新增可复现命令scripts.run_blueprint_critic_advisory，固定只读源DB、显式SHA/版本/owner、最多一次Agent执行、无自动重试；拒绝旧证据目录和SQLite边车，跳过Storage schema初始化，异常脱敏，原始响应先保存。新增操作说明docs/operations/BLUEPRINT_CRITIC.md。
- 新运行器在真实隔离源上零新增模型调用重放，报告与原v4完全一致，24处复核引文/值机械验证通过；不据重放重复计算真实调用或质量证据。新增11项运行器测试，与Critic/Blueprint定向102 passed / 28 subtests；隔离Backend full 1578 passed / 7 skipped / 401 subtests（65.67s）；Frontend83/83、Vite build、bundle841128 bytes、compileall与三套Compose通过。源和正式小说库hash不变，未提交/tag；Roadmap 2.1仍未完成。

## 2026-12-12 — Blueprint 全书 DeepSeek Critic advisory

- 最新增量source_ids_v1：完整来源字符串附短编号，由服务还原准确路径；未知编号、编号/路径冲突和跨来源引文仍拒绝，旧错误响应不自动纠正。已对全部6弧/20章的2400处可引用原文逐项离线验证，26个合成引用还原成功，原输入完整保留；请求字符245873→187522，不据此推断token/费用。证据critic_source_contract_offline_20261212/；0次模型调用，真实模型兼容/语义质量尚未验证。最新定向91 passed / 24 subtests、隔离Backend full 1567 passed / 7 skipped / 397 subtests（62.31s），compileall与三套Compose通过；下文87/1563为本协议前的中间快照。
- Blueprint 工作区新增 candidate-only LLM Critic advisory：默认 full_book，独立比较冻结 Brief、Story Bible、Novel Plan、全部 Arc/Chapter 候选、compilation 与确定性 coverage；显式 foundation 仅审基础候选。强制 DeepSeek、禁用 memory/canon、原生JSON输出；finding必须引用同一路径的逐字原文，任何有效finding只标记review_required，无发现标记no_additional_finding（不代表接受）。引文验证不证明语义正确，报告固定semantic_correctness_verified=false。
- API返回输入digest、审读范围/弧章计数、coverage validator/未决与冲突计数及模型元数据；fresh/ready、编译完整/坐标唯一/源版本与Arc引用新鲜门、调用后run与planning快照复核均fail closed。拒绝重复JSON键、截断/非成功、伪造或空引文、未知需求ID。提示共享校验器JSON schema，明确数组从0计数，不得根据章号猜路径。无写库、接受、硬门更改或自动修订；工作台切换项目/run时不展示迟到报告。
- 真实DeepSeek校准保留三次原始证据：foundation首试7条引文通过但有语义误报；完整6弧/20章的v2因第12章数组错位被拒，补提示后的唯一v3复验仍因2条章/字段错位被拒。两份报告均未返回为有效advisory，离线诊断0次模型调用、不修补响应。证据在data/r8_roadmap21_fantasy_book1_20261212/critic_*_20261212/；主管停止无界重试，引用可靠性与语义校准仍未通过，不能据此接受蓝图或改写小说。
- 编号协议前验证快照：Critic与Blueprint定向87 passed / 15 subtests；隔离Backend full 1563 passed, 7 skipped, 388 subtests（62.11s）。前端当前仍为83/83、Vite build与bundle verification（841128 bytes）通过。最终compileall、基础/Worker/隔离Compose及git diff --check通过，后端最新计数见上。真实复验源库只读且hash不变，正式小说库未改，无Qwen文本调用。Roadmap 2.1与真实长篇/真人盲评/Hosted Release尚未完成。

## 2026-12-06 — DeepSeek-only Compose 布尔配置兼容

- Compose 将 `DEEPSEEK_ONLY` / `QWEN_CHAT_ENABLED` 以字符串传入。为固定策略增加布尔字符串归一化：合法的 `"true"` / `"false"` 可启动，同时仍拒绝关闭 DeepSeek-only 或启用 Qwen 文本。新增配置与模型策略回归。
- 验证：文本模型策略 `10/10`；固定应用镜像、断网、只读源码挂载下 Backend 全量 `1505 tests in 44.170s`、`OK (skipped=38)`；850 个 Python 文件 BOM-aware 编译；基础/Worker Compose config 和 `git diff --check` 均 exit 0。未触发模型请求或接触运行数据库/常驻服务。

## 2026-12-05 — 显式 SQLite rollback-journal 恢复

- Schema migration CLI 增加单权威 SQLite rollback-journal 运维恢复：数据库文件名白名单、离线与恢复双确认、拒绝 WAL/SHM sidecar、先 create-only 备份 DB+journal 并复核 SHA-256，再由 SQLite 标准恢复路径处理原库；最终校验完整性、外键、schema version 与现有只读启动检查，输出恢复 Manifest。对真实现场 DB/journal 的只读副本进行隔离 E2E，验证 raw backup 哈希、启动只读预检、完整性和 workflow 行数；原库和常驻服务未被操作。
- 新增热 journal 子进程崩溃回归、未提交行回滚、原始备份 hash、双确认与 allowlist 门禁。Schema migration 专项 `16/16`；固定后端镜像全量 `1516 tests`、38 skipped、exit 0。Roadmap 2.1 仍需操作者明确授权后才能处理当前 `workflow_runs.db`，本变更不构成对生产恢复的授权。

## 2026-11-28 — DeepSeek-only 策略复核与隔离规划批次

- 核验文本模型默认值与调用边界：新进程默认 `deepseek_only=true`、`qwen_chat_enabled=false`，普通聊天默认 provider 为 `deepseek`；生成、规划、审核和后续工程实模迭代不使用 Qwen，只有 `qwen3-embedding:0.6b` 保留给检索。非 DeepSeek Provider/模型在网络请求前拒绝，且不 fallback。
- 定向模型策略与 Provider catalog `23/23`、Backend 全量 `1254/1254`（432.925s）通过；compileall、基础及 Worker Compose config、`git diff --check` 通过。检查 queue 无 ready/delayed job 且常驻 Worker 空闲后，窄范围重建 Backend 与 Worker；健康检查成功，运行态 Provider catalog 中 `qwen_local=false`、DeepSeek configured，环境为 `DEEPSEEK_ONLY=true` / `QWEN_CHAT_ENABLED=false`。17条历史 dead letter 保持不变。
- 隔离 DeepSeek 批次生成完整 6 Arc / 20 Chapter Plan 候选（80,000 计划字数），但覆盖审核仍要求作者确认；未接受任何 Arc/Chapter Plan，未写入权威规划库。该候选不代表小说完成。

## 2026-11-28 — DeepSeek-only 审核与成书来源绑定

- Story Bible 来源审核改用任务专用 ReviewAgent system prompt，不再继承通用审稿里的文笔/节奏/“未在记忆中即未确认”规则；严格逐字引用、实质风险和失败关闭行为不变。验证普通 ReviewAgent 随后仍使用原提示，来源任务专用提示不会泄漏到其它审核。
- R8 Edition runner 移除旧项目/旧 Blueprint run 硬编码，要求显式绑定隔离目录内的完整接受 DeepSeek Blueprint evidence，并校验 SHA-256、novel/user/run、Brief 来源哈希、已接受状态/计数、数据库路径及输出不可覆盖。数据/配置预检在应用初始化、模型调用与证据写入之前完成。
- 仅保留 `qwen3-embedding:0.6b` 作为向量检索模型；小说文本生成、规划、审核和后续工程实模迭代都必须走 DeepSeek-only 调用门禁。正式容器未重载或迁移，不能将仓库默认值表述为线上运行态切换。
- Story Bible/Blueprint/Planner/DeepSeek policy/Edition evidence 定向回归 `230/230`（70.164s）与后端全量 `1253/1253`（421.874s，OK，exit0）实际通过；Python compileall/runner py_compile、Blueprint/Edition PowerShell parser、基础/orchestration/r8-isolated Compose config、隔离不完整证据拒绝探针和 `git diff --check` 均 exit 0。Frontend 未改，不重复运行。工作区原有未提交改动与历史证据均保留。

## 2026-11-28 — DeepSeek 作者设计 r6 与来源审核恢复

- D2时序、D3线索检索与误读设计由真实DeepSeek独立生成并经授权主管通过既有领域更新原样采纳，Brief r4→r6；格式修复仅允许risks数组变为换行字符串，其余创作字段逐字校验。失败及失效来源证据保留，未接受蓝图或正文。
- Story Bible来源审核为同一冻结输入提供一次有界格式/引用校正，保存每轮原始输出、hash、用量及失败审计；有效blocking报告不重试，截断外层JSON不再拾取内部finding。明确已批准作者设计的效力，并将来源路径与原文配对提供，逐字引用校验与两轮上限保持。
- 修复行政签发、“按暗号检索”及代词关系描述的语法误报，实际按压、移动、激活物证和显式未知人物仍阻断；来源配对兼容style_guide自定义键，新增来源、审计持久化及语法边界回归。完整长篇独立真人盲评标准提前冻结并与Roadmap链接，主管审核不充当真人盲评。
- Backend镜像上下文排除数据库、日志、PSW及临时演练目录，保留本地原文件。独立镜像构建因固定基础镜像所用镜像源DNS失败而停止，未改全局Docker配置或重载正式服务；线上模型切换和最终发布仍未完成。
- 最新r6候选及完整审核审计的十文件备份恢复、17条事件、幂等重放、独立服务启动、历史schema升级与另目录回滚实际PASS；源文件未变，新启动隔离HTTP确认Qwen文本请求在网络调用前被拒绝。证据=`recovery_20261128T071436`，不代表新镜像或小说质量通过。
- 最终验证：模型策略/默认值11/11、来源审核+Planner113/113（37.800s）、后端全量1246/1246（438.611s，OK，exit0），Python编译、Compose配置、两条PowerShell入口解析与diff检查均通过。前端本轮未改，保留此前80/80和静态构建证据；不把镜像源DNS失败记为构建通过。

## 2026-11-28 — 蓝图候选备份恢复与 DeepSeek 迭代验收

- Backup支持可选蓝图候选/checkpoint/events数据库，新增 `create --blueprint-db` 并保持旧备份兼容；路径与内容校验不放宽。实际隔离演练完成十文件备份恢复、幂等重放、独立后端重启、历史schema升级v8与另目录回滚；业务数据/旧备份哈希保持，生产未写入或重载。
- 仅使用真实DeepSeek生成作者设计，由授权主管经既有Book Brief领域更新原样采纳D4/D1，Brief当前r4；后续D2/D3因生效时刻和误读不自洽被拒，失败候选与响应hash均保留，没有接入规划或正文。主管审阅不充当独立人工盲评。
- 隔离Blueprint runner支持从现有当前Brief新建独立run，读取已批准具体作者设计，记录来源hash与唯一幂等键；新建/恢复互斥，已有证据路径拒绝覆盖。DeepSeek-only政策保持，无Qwen文本迭代或fallback。
- 验证：Backup+Schema `29/29`，最终后端全量 `1237/1237`（431.119s，OK，exit0），前端 `80/80`、build/bundle（824430 bytes）、Python编译、PowerShell解析与Compose config均通过；已有证据拒绝探针保留原SHA。应用代码全量后未改，操作runner另行编译/探针验证。正式运行态默认切换与Roadmap完整长篇/人工质量/发布仍未完成。

## 2026-11-28 — DeepSeek 默认路由与 R8 迭代切换

- 新增默认开启的 DeepSeek-only 统一文本调用政策，覆盖显式旧API、流式调用、健康探测和临时接口测试；Qwen/DashScope/Claude、非DeepSeek覆盖与Qwen/Distill别名在构造客户端前拒绝，兼容传输只允许DeepSeek模型。基础/Worker/clean49/R8 runner固定相同策略；前端测试弹窗和AGENTS.md同步。定向105/105、后端全量1232/1232（426.043s）、前端80/80、build/bundle（824430 bytes）、编译、Compose与diff检查实际通过。正式服务未重载，不宣称线上政策已生效。
- 真实DeepSeek隔离创作提案及一次有界修订均保存原始请求、输出hash与主管审阅；两稿因时辰/字段/因果证据问题被拒，未修改Brief、接受蓝图或生成正文。主管审阅不是独立人工盲评，小说质量验收与Roadmap2.1仍未完成。
- 补充 DeepSeek 隔离 Story Bible / Novel Plan candidate-only 实跑：run=`091455ef-a2e8-428c-ad2d-52d56cc8539f` 到达 `ready`，但语义复核仍不接受，未生成 Arc/Chapter 或正文。原失败证据保留；修复“按规程”“接触旧城区居民”和“档案之上”的窄语法误判，物证操作、未知人物与材料来源门仍保持；重试提示明确允许的材料形式不代表具体材料存在。常驻容器尚未重载，不把源码默认值与隔离实跑称为线上切换完成。
- 最终回归实际通过：Story Bible/Planner `137/137`、Backend full `1222/1222`（432.983s）、Frontend `80/80`、Vite build、bundle verification（824639 bytes）、Python compileall、基础/Worker Compose config 与 `git diff --check`。隔离生成和审核实际使用 DeepSeek；Qwen 兼容实现仅进行 mock/离线测试，没有 Qwen 文本模型调用。
- 收紧只读质量 benchmark 与冻结正文复评 CLI：不再提供 Qwen Provider 选项，并拒绝非 DeepSeek 模型覆盖（包括经 OpenAI-compatible Provider 调用的非 DeepSeek 模型）。历史 Qwen 报告仍保留，可做离线材料查阅，不作为新项目迭代输入。
- 小说新任务的后端 schema、AgentContext、前端工作台、Planner/Blueprint API、章节 Workflow、一致性、Orchestrator、Memory extraction 与只读 benchmark CLI 默认选择 `deepseek`；DeepSeek 未配置时明确报错，不回退到 Qwen。R8 Brief-to-Blueprint 与 Brief-to-Edition 入口固定使用 DeepSeek，Edition runner 拒绝非 DeepSeek 来源的已接受蓝图。Qwen Provider 保留为显式兼容能力，历史 Qwen 证据不覆盖、不续跑；Qwen embedding 仍只用于既有检索。
- 默认 Compose 显式关闭 Qwen 聊天 Provider，embedding 继续使用 Ollama；R8 API runner 与 release journey 的真实生成/验收请求切换为 DeepSeek。Provider 健康目录读取不再探测其他云 Provider。
- 小说工作台已隐藏其他写作 Provider 选择，只展示 DeepSeek；读取 Provider 目录时不探测 Ollama/Qwen 等其他 Provider，避免项目写作任务或初始化流程隐式触发非 DeepSeek 模型。旧 API 仍保留显式 Provider 兼容能力。
- 本轮改动后回归：后端全量 `1214/1214`（426.650s）、Provider 定向 `13/13`、Qwen 路由兼容 mock `5/5`、前端 `80/80` 与 Vite build、Python compileall、基础/Worker Compose config、两条迭代 PowerShell runner 解析和 `git diff --check` 均通过；未调用任何文本模型，未重启容器。
- 新鲜隔离 run 实际使用 `deepseek / deepseek-flash`。探针证实 DeepSeek Flash 在 2,200-token JSON 审核预算下使用 `medium` reasoning 会耗尽输出额度；仅将该结构化审核 lane 切至 `none`，并补充从输入对象生成的精确非空字符串路径清单与脱敏 schema 诊断，原 fail-closed 引文校验保持不变。
- 最终隔离 Story Bible Reviewer 有效识别多项 Brief 外设定（铜铃“私人索引”及“非超自然”断言、事故原因类别、城主印调换机制、失踪与追查因果），run=`2cb5d2f1-7bef-41fd-b671-91af4687e42a` 仍 `pending_story_bible`、candidate revision 0；SQLite `integrity_check=ok`，Story Bible/Novel Plan/Arc/Chapter/全书接受计数均为0。未接受候选、未生成正文；该样本应拒绝并保留。
- 小说质量方面本轮没有生成或接受章节正文；隔离蓝图候选实跑不等于小说质量通过。Roadmap 2.1 尚未完成，仍缺可信完整蓝图、真实 Brief-to-Edition、独立人工盲评及隔离迁移/恢复/回滚/发布验收。

## 2026-11-27 — Story Bible 语义来源复核

- evidence-sensitive Brief 的 Story Bible 在确定性 grounding/覆盖门后新增 ReviewAgent 来源复核，重点识别会改变案件因果、证物载体/机制、归责、重大人物背景或私人代价的 Brief 外 canon。每条问题需引用候选路径与逐字内容；若声称存在 Brief 来源，必须引用真实 Brief 路径与逐字内容并由本地校验器核对。模型输出无效、引用错位或关键问题一律 fail closed，不继续 Novel Plan。
- Reviewer 使用无 Memory/Canon 的独立 ReviewAgent 请求，不写回或编辑候选。通过时报告及 provider/model/latency/token provenance 挂在 candidate metadata；失败详情 append-only 保存，并在重试上下文只反馈脱敏路径、把失败叶字段置空。Blueprint resume API 将语义拒绝映射为422、review调用/解析失败映射为502。此复核是模型辅助防线，不能充当独立人工盲评或自动接受。
- 在既有隔离候选的只读复核中，`qwen3:14b-q4_K_M` 实际报告5项 Brief 外重大设定并通过路径/原文引用校验：父亲事故前夜秘密、林昭为印调换目击者、铜铃通讯功能、封锁令掩盖目的、印调换与封锁令同步。审查只读，run 仍未接受、未生成 Novel Plan/Arc/Chapter/正文。
- 新鲜隔离 run=`01a40415-0f19-4296-98cf-d4a8e47684c1` 在 Story Bible 确定性覆盖/grounding 阶段因只有2条因果 timeline、漏结局锚点并引入 Brief 外设定而失败，未进入语义 Reviewer；candidate revision 0，Story Bible/Novel Plan/Arc/Chapter/全书接受均为0，DB `integrity_check=ok`。失败证据保留且不续跑，不将它记作语义审查结果。
- 验证：来源复核6/6、Story Bible 34/34、Blueprint 58/58、覆盖门3/3；后端全量 unittest `1198/1198`（424.715s，OK）、`compileall`、基础/Worker/book-revision-drill Compose config、151个 PowerShell 脚本解析、`git diff --check` 均通过。Drill 仅校验配置，未启动服务或操作 volume。Roadmap 2.1 未完成。

## 2026-11-27 — Story Bible Brief 覆盖门槛与隔离重试

- 新增证据敏感 Brief 的 Story Bible 最低覆盖校验：按明确人物线索核对人物 canonical name；要求结局约束里点名的证物/记录进入因果时间线，并对多锚点结局要求多条时间线事件。世界历史概述不能替代因果时间线。拒绝时保留候选失败事件，不降低接受门槛。
- Story Bible retry prompt 增加针对人物和结局锚点遗漏的修复指引，要求只补 Brief 已授权内容。
- 新鲜 qwen3:14b-q4_K_M 隔离 run 首轮因仅两条时间线、漏掉“北门封锁令”“铜铃暗号”失败；一次有限恢复补全时间线后，又因 `characters[1].strengths[0]` 引入未授权“录音设备”失败。run=`4fe1af6d-4a35-45aa-aa02-94570b552f91` 停在 `pending_story_bible`、candidate revision 0；Story Bible/Novel Plan 结果为空，Arc/Chapter/full-book acceptance 为0，DB integrity=`ok`。无权威规划接受、无正文生成；该样本已停止并拒绝。
- 验证：覆盖/提示/Story Bible/Blueprint 定向测试通过（3/3、1/1、34/34、55/55）；后端全量 unittest `1189/1189`（428.187s）；`compileall`、基础与 Worker Compose config、book-revision-drill Compose config、PowerShell parser、`git diff --check` 均通过。book-revision-drill 仅校验配置，未启动服务或操作 volume。Roadmap 2.1 未完成。

## 2026-11-27 — Brief grounding 诊断与提示重试修复

- Grounding 拒绝现在包含具体候选 JSON 字段路径；Story Bible/Novel Plan retry prompt 会反馈路径及删改指引，但不再把未授权禁项词汇原样重复给模型。
- 明确 Story Bible 的 Brief 禁项优先于 hidden truth 创作许可、Brief 明示人物/结局因果链覆盖要求，以及 timeline participants 只能引用人物 canonical name；Novel Plan grounding 重试要求删除未授权对象及其依赖推论。确定性 grounding 门禁保持 fail-closed。
- 新鲜隔离 qwen3:14b-q4_K_M 运行中 Story Bible candidate revision 1 虽过局部门禁，但语义覆盖不足；Novel Plan 重试三次均因新增 Brief 未支持的证物载体/机制失败。该 run 未接受、未生成 Arc/Chapter/正文，正式接受计数为0；失败 evidence 保留，DB integrity_check=ok。不能据此宣称全书候选或工具完成。
- 验证：Planner/Story Bible/Blueprint 定向 175/175；后端全量 unittest 1185/1185；后端 compileall、isolated runner PowerShell parse、基础/Worker/orchestration/book-revision-drill Compose config 与 `git diff --check` 均通过（LF→CRLF 提示可接受）。R8隔离沿用现有 Compose backend 的 exec 环境变量隔离，不存在单独的 `docker-compose.r8-isolated.yml`，未启动或创建 book-revision drill volume。

## 2026-10-14 — 字数修复方向与隔离候选验收

- 委员会对字数不足给出补足到指定下限的建议，对越过边界上限给出压缩建议；要求在计划场景内完整替换，禁止结尾追加或重复注水。硬门、评分与其他critic建议保持不变。
- 回归复现原建议把字数不足误导为压缩的问题；新增测试同时检查修复方向、数字、收束边界和原阻断门。
- clean154第13章经作者确认正式接受r2，投影、重放和书评刷新完成，仅该章权威正文改变；书级仍review_required。第12章新分支产生485字符、overall89的通过候选r3，尚待作者接受，未生成Edition。
- 验证：定向165/165，后端全量1007/1007，前端80/80，主/Worker合并Compose、编译、六份隔离数据库完整性和diff检查通过。

## 2026-10-11 — 有界审核恢复与冻结正文复评

- Benchmark 初审/复审的引文失配最多触发一次同稿复核，审计保留两次审核与用量；继续失败则禁止自动重写，空白引文 fail closed。
- 新增冻结正文只读复评脚本及 `--review-from` 离线响应重放；按原内容哈希恢复场景边界，核对fixture/source/sample绑定，重算Scene/长度/重复和委员会门，不生成正文、不覆盖证据。
- 同稿真实DeepSeek复评：1次调用、6844 tokens、Review overall68、委员会overall58、6条问题；原机器/人工评分保持不变。复评v1的`completed`仅是请求完成，离线派生v2/v3按委员会门为`review_required`且没有新增联网调用。
- 引文失配在委员会中归入review scope，不允许错误引文驱动正文Rewrite。最终专项76/76、后端全量1002/1002、前端80/80，Compose/compileall/diff检查通过。

## 2026-10-10 — Benchmark Review 上下文与证据核验

- 给只读 Benchmark Review/re-review 注入 Chapter Plan、scene contract、各场 target/实际长度及长度门结果，避免无上下文的因果推断和长度猜测。
- Review 明确区分可观察行为、历史回忆、角色自述、主观猜测和客观确认；每条批评引文与当前正文逐字核验，失配时 fail closed，阻止其驱动自动重写并保持 `review_required`。
- 引文匹配不被当作判断正确性的证明；质量分、有效 finding 和原始证据均不因人工总分而自动放宽。
- 验证：benchmark+committee 69/69，后端 995/995，前端 80/80，Compose、compileall、应用导入、`git diff --check` 均通过。

- Merged the author's latest direct DeepSeek mystery naturalness v3 overall rating of 80/100 offline. Machine overall remains 60 (machine-minus-human -20), and the original review-required status and findings are preserved. No dimension scores or new prose comments were inferred. Original report/blind packet SHA-256 values are unchanged; no provider call or authoritative write occurred.

- Recorded the author's mystery medium causal v1 rating of 75/100 with the feedback that the language feels stiff; the offline derived report keeps machine 72, calibration delta -3, and the original review-required outcome. Added shared versioned naturalness guidance across production writing/rewrite/review/prose-critic and read-only benchmark prompts, with benchmark version/hash provenance. Guidance preserves author style, verbatim evidence, facts, knowledge, scene boundaries and length constraints; review requires specific prose evidence rather than style-based penalties. Real probes preserved a gateway timeout and direct DeepSeek empty prose followed by an empty-evidence review parse failure. Benchmark now uses the production initial-scene 12,000 completion-token floor for direct DeepSeek, stops immediately on empty prose with usage/reason evidence, and retains partial candidates on failure; other providers and strict parsing remain unchanged. Post-fix v2 completed Draft/Review at about 2,580 non-whitespace characters but Rewrite later returned empty output with `finish_reason=length`; it remains `provider_error`, not a quality PASS or complete blind-review sample. Final focused regression: 171/171; full backend 990/990 (377.223s), frontend 80/80, Compose/Worker configuration and Python compileall passed. Next work is bounded Rewrite budget/empty-response handling before another blind sample.
- After aligning direct DeepSeek Rewrite with production's 40,000 completion-token floor, v3 completed Draft/Review/Rewrite with 3/3 structurally valid scenes and 3,259 non-whitespace characters. It remains `review_required` at machine overall 60/prose 72 due to causal/world-source, POV, abstract-label and pacing findings; the score-free blind packet is available for human review and no authoritative state was written. Final backend regression: 991/991.

- Hardened offline benchmark calibration: human ratings now require strict finite numeric scores, duplicate sample IDs are rejected, and artifact writers refuse to overwrite existing evidence. Human-rated samples remain counted even when no machine vector exists, while calibration deltas are computed only where machine evidence is present. Benchmark regression: 45/45.

- Added a fail-closed Novel Orchestration Chapter Plan preflight after clean62 showed that a historically accepted duplicate plan can repeatedly consume Provider calls while producing timeline regressions. Before any orchestration row or Workflow job is created, each selected chapter is compared with its direct predecessor for an identical normalized title, exact narrative shape, or reversed opening/closing transition. Normal closing-to-opening handoff remains valid, authority plans are never silently rewritten, and a range beginning at chapter N still checks chapter N-1. The clean62 database reproduces both `duplicate_title` and `reverse_state_transition`; focused Orchestrator regression passes 46/46 and Planner + Blueprint passes 56/56.
- Prepared the isolated clean63 DeepSeek continuity probe from clean60 via SQLite backup API. Only chapters 2 and 3 receive explicit append-only authority revisions, both pass adjacent-contract and existing Planner world-rule validation, and the runner is bounded to chapters 2-3. Final verification is Backend 915/915, three Compose configurations, Python/PowerShell static checks, and `git diff --check`. Historical clean60/61/62 evidence is unchanged; clean63 has not called DeepSeek yet because the Codex process was denied access to the Docker Desktop named pipe, so it is not a literary-quality PASS.
- Switched the active OpenAI-compatible default to `deepseek-v4.1-flash` and set the bounded SDK retry budget to 1 after direct Wanapis probes showed intermittent connection resets. Provider health reports and both explicit OpenAI-compatible/DeepSeek adapter probes return `deepseek-flash` with `CONNECTION_OK`; provider regression remains 17/17. A DeepSeek mystery short benchmark passed machine gates at overall 86 and received an author rating of 83; the medium probe remains honestly `review_required` at human 70 because of continuity and causal handoff findings.
- Added a fail-closed `CAUSAL_CONTINUITY_CONTRACT` to benchmark Draft, Continuation, Rewrite, and Review prompts. It requires observable source/transfer for new facts, forbids writing an in-scene action as an already-completed event, and requires repeated state anchors to add new action, information, or risk. The mystery fixture now explicitly hands off the North Gate third-shift cargo-tag clue; historical reports retain their original fixture digests. Benchmark regression remains 37/37.
- Added worker-poll fault isolation after the isolated OpenAI Brief-to-Edition probe exposed a real SQLite `disk I/O error` during a heartbeat commit on the Windows bind mount. `AsyncWorkflowExecutor` now logs and retries a failed poll iteration instead of silently abandoning `retry_wait` jobs; a regression injects one transient heartbeat failure and verifies the queued job still completes. The focused async/queue suites pass 23/23, and the Docker backend full regression passes 900/900. The first clean52 probe is preserved as a blocked/stuck diagnostic; a fresh clean53 probe reached all three bounded attempts (`run_claimed=3`, `retry_scheduled=2`, final `dead_letter`) with zero accepted chapters and no Edition. All three Draft attempts hit Wanapis/Cloudflare 524 at the first scene, so no scene checkpoint or child lineage existed to resume; no quality gate was weakened.
- Completed the bounded fantasy medium v6 probe after the clarity-contract change. Terra machine-passed 3/3 scenes without Rewrite at overall 85, prose 89, emotion 90, 3,740/2,400 characters, 14,938 tokens, and about 301.5 seconds. The sample uses direct “掌心发冷” phrasing instead of the awkward water-soaked-palm image, and introduces the black-copper token with its bridge-access/sealing function before later referring to the seal mark. The report and blind packet remain candidate-only. The author then rated it 82 and confirmed it reads smoothly, so v6 clears the 80-point human line; machine-minus-human is `+3`.
- Merged the author's fantasy medium v5 blind review at 80 versus machine 88 (machine-minus-human delta `+8`). The accepted-line sample still has two actionable prose findings: awkward image/action collocations such as “掌心冷得像浸过河水”, and a first-use “锁令” term whose function or consequence is not sufficiently inferable. Added a shared writer/reviewer clarity contract requiring natural subject/action/metaphor combinations and same-or-adjacent-sentence grounding for unfamiliar world/mechanism/organization/object terms; benchmark regression remains 37/37.
- Completed one bounded post-contract fantasy medium v5 probe after a fresh short connectivity check succeeded. Terra returned a machine `pass` with 3/3 valid scenes, 3,570/2,400 non-whitespace characters, overall 88, prose 92, emotion 91, 50,312 tokens, and about 422.0 seconds across 3 Draft, 1 Review, 3 whole-chapter Rewrite, and 1 Re-review calls. The final prose uses sensory conditions and immediate POV reactions to change hiding, rescue, alliance, and investigation decisions; the report and score-free blind packet remain `persisted=false`/`writes_performed=false`. This is evidence that the revised prompt can complete successfully after the earlier 524, but human review is still required and the 1.49x target length plus whole-chapter rewrite cost remain visible tradeoffs.
- Merged the author's medium calibration: mystery v1 received 81 versus machine 86 (delta +5), while fantasy v3 received 72 versus machine 74 (delta +2). Both were judged somewhat thin in interiority and environmental atmosphere; mystery clears the 80-point human line and fantasy does not. Derived rated reports preserve the original artifacts and remain read-only.
- Added a causal prose-balance contract to benchmark Draft, Continuation, and Rewrite prompts: each scene should include a brief POV reaction and a concrete sensory environment detail, but both must change attention, judgment, action, or risk rather than become decorative padding. Review checks the same distinction, forbids mechanical penalties for sparse ornament, and requires each issue's evidence to be one continuous verbatim passage. Final verification is benchmark 37/37 and Docker backend full 897/897.
- Preserved the first post-contract fantasy medium v4 attempt as `provider_error`: the second Draft call hit the Wanapis/Cloudflare 120-second 524 origin timeout after one successful call (14,980 recorded tokens). No final prose or authority write exists, so the run supplies endpoint-failure evidence rather than literary validation and was not automatically retried.
- Recorded the first OpenAI Terra medium probes. Mystery v1 machine-passed at 3/3 scenes, 3,118/2,400 characters, overall 86, 43,622 tokens, and about 159.2 seconds. Fantasy v1 remained `review_required` at 3/3 scenes, 3,204/2,400 characters, overall 84, 61,586 tokens, and about 319.0 seconds because an unlocated minor pacing finding conservatively triggered three whole-chapter scene rewrites and survived re-review; the failure artifact is preserved.
- Added fail-closed benchmark finding localization: only a scene-scoped finding with at least 12 non-whitespace evidence characters that exactly matches one and only one scene receives a derived `scene_id`. Short or ambiguous evidence and chapter/review findings retain whole-chapter fallback. Reports audit only the stage, finding/scene IDs, and evidence digest. Unique-match and ambiguity regressions pass, and the benchmark suite is 36/36.
- Preserved the post-fix fantasy medium evidence without claiming a false recovery. v2 stopped on a third-party 503 during the third Draft call after two successes (13,397 tokens). The single bounded v3 retry completed but remained `review_required` at 3/3 scenes, 3,635/2,400 characters, overall 74, 65,348 tokens, and about 388.7 seconds: re-review found an unsupported “heir” reference, repeated mechanism explanation after the climax, and premature naming of the bridge keeper. The major continuity finding correctly retained chapter scope, so no evidence-derived scene localization was applied.
- Final verification for this increment: benchmark 36/36 (0.850s), Docker backend full 896/896 (363.618s), Python compileall, merged backend/worker Compose configuration, backend health, and `git diff --check`. Frontend sources were unchanged in this increment, so the earlier 80/80 and bundle evidence is retained rather than reported as a new run.
- Recorded the author's blind review of the OpenAI Terra mystery/fantasy short v2 samples: 80/85 respectively, both accepted. The offline rated reports retain the original machine overall scores of 84/86 and record machine-minus-human calibration deltas of +4/+1 without a Provider call or authoritative write; this evidence covers only the two short samples.
- Extended the candidate-only chapter benchmark with an explicit `--provider openai` runtime path while preserving `qwen_local` as the backward-compatible CLI default. OpenAI runs use the configured `OPENAI_MODEL` unless `--model` is supplied, and retain the same zero-authority-write report, token/latency telemetry, deterministic gates, and failure evidence.
- Added a bounded previous-scene handoff to benchmark draft and rewrite prompts after the first real OpenAI Terra sample independently replayed the North Gate event in adjacent scenes. Only the last 400 characters of already-generated prose are exposed, with an explicit no-replay contract; future scene beats remain hidden.
- Recorded the isolated OpenAI-compatible comparison: the configured Wanapis `gpt-5.6-sol` path was reachable but hit a Cloudflare 524 during the second draft call; Terra completed the original probe as an honest `review_required`, then passed the unchanged fixture after the previous-scene handoff (3/3 valid scenes, 1,831/1,200 characters, overall 84, 7,609 tokens, about 54.5 seconds cumulative provider latency). The runtime default is now `gpt-5.6-terra`; Sol remains explicitly selectable. Raw artifacts remain candidate-only; the later human rating is stored only in a derived offline report.
- Preserved the first cross-topic OpenAI fantasy sample as `review_required`: its first scene crossed into the tower before the planned bridge scene, then replayed the transition. The cause was field-level removal when a current objective/turning point/exit state contained a reserved future term. Reserved terms are now replaced in place so the semantic stop boundary survives, and prompts explicitly stop before the next location, obstacle, or reveal without exposing future names.
- Recorded the fantasy v2 confirmation after the stop-boundary fix: Terra completed 4/4 calls with 3/3 valid scenes, 1,973/1,200 characters, overall 86, 8,759 tokens, and about 61.8 seconds cumulative provider latency. The scene sequence now stops at the redacted clue boundary before moving to the bridge and final seal reveal; no rewrite or authoritative write occurred.
- Switched new-task defaults to the configured OpenAI-compatible Provider. Planner, Story Bible, Blueprint, Chapter Workflow, consistency analysis, and chat memory extraction now leave model selection unset unless explicitly overridden, so the runtime `OPENAI_MODEL` is authoritative; Qwen remains available as an explicit local Provider. Updated the workbench and user guide to show the active default.
- Hardened local Qwen3 structured-task execution: consistency extraction is now routed through the strategic Q4 lane with JSON-object decoding, and `QwenLocalProvider` forwards `reasoning_effort` at the Ollama-compatible top level while retaining the legacy `extra_body` mirror. The `none` lane explicitly disables thinking so small structured-output budgets are not consumed by hidden reasoning; a real `qwen3:14b-q4_K_M` probe returned complete JSON with `finish_reason=stop`. Deterministic routing/provider/consistency regression remains green, and no authoritative novel data is modified.
- Recorded the isolated R8 clean8 Brief-to-Edition run: chapters 1-3 were generated, explicitly accepted, and projected into Story State; chapter 4 remained blocked after four bounded Qwen Workflow attempts (one review parse failure and three max-revision failures), so no chapter 4 acceptance, Book Review, Edition freeze, or export was claimed. Preserved the clean8 artifact and all earlier failure evidence. Added fail-closed final-review salvage for a reproducible malformed registry-key shape where a unique valid `FS-PLAN`/`NQ`/`THREAD` ID appears as a value; authoritative Story State plan/window/state-machine/evidence checks remain unchanged. The Chapter Workflow focused suite passes 72/72, and the post-fix backend full regression passes 837/837 (310.904s). A fresh isolated Brief-to-Edition run is still required to validate the salvage against Qwen; clean8 itself remains blocked and is not relabeled as PASS.
- Added three deterministic R8 fixed Book Brief fixtures for mystery, fantasy, and realism. Each reuses the production `BookBriefUpdate` contract, defines an 80,000-word/4,000-word-per-chapter outline-ready input, carries a tamper-checked content digest independent of the runtime Project revision, and exports through an offline CLI path before Settings or Provider initialization. Production-service round trips estimate 20 chapters with no readiness blockers or advisories; fixtures remain `persisted=false`/`writes_performed=false` and are inputs rather than generated books or literary acceptance.
- Hardened the read-only chapter benchmark's rewrite and candidate-recovery boundary. Safe Committee scene scopes now preserve unaffected scenes while ambiguous or chapter-wide findings conservatively rewrite the whole chapter; every rewrite is revalidated, with one bounded contract-repair attempt for invalid target scenes. Exact-repeat rejection now covers full-scene candidates as well as continuations, and whitespace-equivalent rewrites are rejected as `unchanged_rewrite` instead of being counted as repairs. Reports audit actual rewrite targets, repair attempts, candidate scope/reason/hash, and unchanged retries. Preserved realism long v4/v5 failures exposed final-candidate repetition and no-op rewrites; v6 then machine-passed at 3/3 scenes and 5684/4800 characters after rejecting four repeated continuations and one repeated full-scene candidate. The v6 blind packet remains score-free, and this evidence does not claim human literary acceptance.
- Added fail-closed continuation repetition recovery to the read-only chapter benchmark without weakening the final 80-character gate. A continuation that introduces a new exact repeat is rejected before append, audited by coordinates/count/hash, and changes the next prompt; only those rejections grant up to two bounded compensation calls per scene. Continuations now see a 400-character ending context plus full-content digest instead of the complete scene, progression strategies rotate, and all Writer-visible plan/contract values containing current reserved future terms are recursively omitted. Fantasy long v4 consequently machine-passes at 3/3 scenes and 5263/4800 characters with no repetition; realism long v3 also clears repetition/future leakage but honestly remains `review_required` for missing state evidence and Plot/Character findings. Intermediate failures and score-free blind packets are preserved, with no authoritative writes or human-quality claim.
- Expanded the read-only chapter benchmark with deterministic `fantasy` and `realism` fixture profiles alongside `mystery` and `romance`. A shared supported-profile contract now drives direct scenario construction and CLI choices; every profile preserves short/medium/long coordinates, topic-specific scene contracts, required/state-change evidence, future-information boundaries, and a distinct fixture digest. Unsupported profiles fail closed. This is candidate-only benchmark infrastructure and does not claim real-Qwen or human quality acceptance.
- Recorded the first real-Qwen short samples for the new profiles. Fantasy v1 is a machine `pass` (3/3 scenes, 1237/1200 characters, overall 82, 7007 tokens). Realism v1 remains `review_required` evidence because its final scene expressed the configured knowledge transition as a learned “promise” instead of the narrower “testimony/concealment” marker vocabulary; adding that equivalent marker without weakening other gates produced realism v2 machine `pass` (3/3, 1552/1200, overall 85, 7294 tokens). All artifacts are read-only, have no human ratings, and are not release-quality acceptance.
- Exported machine-score-free blind packets for the fantasy v1 and realism v2 samples. The packets omit provider/model identity, machine scores, Committee evidence, and token usage; human ratings remain absent and must be merged offline.
- Recorded the first new-profile medium samples. Fantasy medium v1 is a machine `pass` (3/3 scenes, 2224/2400 characters, overall 85, 8748 tokens). Realism medium v1 remains `review_required` despite valid scene contracts and sufficient length because its Draft/Rewrite output contains a 170-character exact repetition at both scene and chapter scope and retains a pacing finding (overall 70, 29,274 tokens). The failure is preserved rather than hidden by a random rerun; both reports have score-free blind packets and no authoritative writes or human ratings.
- Completed the first fantasy/realism short-medium-long matrix with two honest long-form failures. Fantasy long v1 reaches 4665/4800 characters and all three scene contracts but is blocked by 183-character chapter repetition plus 180/161-character scene repetitions (overall 76, 43,101 tokens). Realism long v1 reaches 5581/4800 and all scenes but is blocked by 301-character chapter repetition and 301/189/122-character scene repetitions (overall 64, 42,427 tokens). Both reports and score-free blind packets are preserved; the evidence points to continuation/rewrite repetition recovery as the next fix and does not justify weakening the 80-character gate.
- Removed complex publishing-template validation and physical-reader-device smoke from the product scope by explicit decision. They are not recorded as passed capabilities and no longer gate Sprint 11H, R7 completion, or release readiness; the supported acceptance boundary remains internal package preflight, real EPUBCheck and LibreOffice automation, plus the completed Microsoft Word manual smoke.
- Recorded a real Microsoft Word desktop smoke for a production-path two-chapter v11 DOCX fixture. Word opened the package without an unreadable-content or repair prompt, and manual inspection confirmed the cover, table of contents, and both chapter bodies rendered normally. The interactive Office session was isolated from the automation COM session, so this evidence intentionally does not claim a Word version, automated pagination metrics, Word PDF export, or physical-device certification.
- Fixed frozen Edition EPUB compatibility after a real EPUBCheck 5.3.0 run rejected nested CSS Paged Media margin-box rules. Reflowable EPUB now preserves the complete frozen layout in its manifest while emitting only portable page/binding margins, chapter parity breaks, widow/orphan controls, and heading break avoidance; running headers, running footers, page counters, outside page numbers, and their first-page suppression remain fully rendered in DOCX but are intentionally omitted from EPUB CSS. A generated two-chapter v11 fixture now passes the internal DOCX/EPUB preflight, EPUBCheck with 0 errors and 0 warnings, and LibreOffice 26.8.0.3 DOCX-to-PDF smoke with a valid 75,724-byte PDF.
- Added an auditable reader-compatibility probe for frozen Edition artifacts. `python -m app.novel_exports.reader_compatibility` always runs the internal DOCX/EPUB structural preflight first, then uses EPUBCheck with warnings promoted to failures and LibreOffice with an isolated temporary profile to convert the DOCX to a verifiable PDF. Reports preserve bounded tool versions, return codes, and sanitized diagnostics; unavailable tools produce `pending_external` (exit 2), `--require-external` turns them into `blocked`, and any executed validator failure is blocking. The probe never mutates an Edition or its source packages and does not claim Microsoft Word or physical-device certification.
- Added a read-only, fail-closed final-package preflight for frozen Edition DOCX and EPUB downloads. The standard-library validator checks canonical unique ZIP members, CRC/encryption/compression constraints and safe local references; DOCX additionally verifies required OPC parts, content types, package/document relationships and every document relationship ID, while EPUB verifies the stored first `mimetype`, OCF rootfile, EPUB 3 package metadata/manifest/spine, the unique navigation document, TOC, XHTML references and exhaustive local publication resources. Missing DOCX styles, a missing EPUB manifest resource, or a compressed EPUB mimetype now blocks delivery with a generic integrity error. This is an internal structural gate, not a claim of EPUBCheck, LibreOffice, Word, or device rendering certification.
- Added opt-in chapter-opening header suppression to frozen Book Edition layouts. The control requires both right-hand chapter starts and an active running header, freezes the complete 20-field profile in `_edition_layout_v9` with a v11 payload seal, and preserves historical v3-v10 canonicalization at 9/12/14/15/16/17/18/19 fields. Each DOCX chapter section uses `titlePg` with a shared blank first-page header while explicitly retaining the normal first-page footer and page number. EPUB assigns chapter documents a named page and clears only its first page's top margin boxes. The workbench enforces the dependencies, and deterministic export plus tamper coverage remains fail closed.
- Added opt-in outside-edge page numbers to frozen Book Edition layouts. The control requires page numbers, freezes the complete 19-field profile in `_edition_layout_v8` with a v10 payload seal, and preserves historical v3-v9 canonicalization at 9/12/14/15/16/17/18 fields. DOCX enables `evenAndOddHeaders`, keeps an optional footer title centered, and places the `PAGE` field in separate right-aligned odd/default and left-aligned even footer paragraphs. EPUB emits matching `@bottom-right` and `@bottom-left` paged-media margin boxes, including first-page suppression. The Edition workbench exposes the dependent control, and malformed or tampered combinations fail closed.
- Added opt-in binding gutters to frozen Book Edition layouts. A non-zero `binding_gutter_mm` freezes the complete 18-field profile in `_edition_layout_v7` with a v9 payload seal, while historical v3-v8 layouts remain canonicalized to their original 9/12/14/15/16/17 fields. DOCX emits section `w:gutter` values plus document-level `w:mirrorMargins`; EPUB emits asymmetric `@page:left`/`@page:right` margins so the extra space follows the inside binding edge. The setting is independent of chapter parity, coexists with mirrored running headers, is exposed in the Edition workbench, and remains covered by deterministic export and tamper detection.
- Added opt-in mirrored running headers to frozen Book Edition layouts. The control requires right-hand chapter starts so page parity is deterministic, then freezes the 17-field v8 profile in `_edition_layout_v6` with a v8 payload seal while preserving v3-v7 historical field sets. DOCX enables `evenAndOddHeaders`, uses book-title headers on even/left pages and section-bound chapter-title headers on odd/right pages, and supplies matching even footer references when needed. EPUB emits left/right paged-media margin boxes and a chapter-title running string. The Edition workbench exposes the dependent control, and malformed or tampered combinations fail closed.
- Added opt-in right-hand/odd-page chapter starts to frozen Book Edition layouts. Editions enabling the control use `_edition_layout_v5` with a v7 payload seal, while historical v6 digests remain canonicalized to their original 15 fields. DOCX uses native `oddPage` sections for each chapter and keeps first-page/page-number settings on the front-matter section; EPUB emits `break-before: right` with the legacy fallback. The stronger parity rule takes precedence over ordinary chapter page breaks, and the Edition workbench exposes it.
- Added opt-in widow/orphan protection to frozen Book Edition layouts. Editions enabling it use `_edition_layout_v4` with a v6 payload seal, while historical v5 digests are now explicitly canonicalized to their original 14 fields. DOCX applies `w:widowControl` to chapter body paragraphs and `w:keepNext` to chapter headings; EPUB scopes `widows`, `orphans`, and heading break avoidance to chapter documents; the Edition workbench exposes the control.
- Added the first advanced frozen Book Edition pagination controls: suppressing running headers/footers on the physical first page and selecting a page-number start from 1 through 9999. These Editions use `_edition_layout_v3` with a v5 payload seal, while historical v3 and v4 digests remain canonicalized to their original 9- and 12-field layouts. DOCX emits `w:titlePg` and `w:pgNumType`; EPUB emits first-page margin-box suppression and deterministic page-counter CSS; the Edition workbench exposes both controls.
- Added an isolated Sprint 11H multi-container SQLite recovery drill. A dedicated Compose service mounts only a unique named drill volume and redirects every authority/FAISS path away from real `./data`; the PowerShell harness starts four first-wave claimant containers, proves an early replacement cannot steal active leases, then starts three replacement containers after expiry and verifies all 64 rows advance from revision 2 to 3 without incrementing the existing action attempt. Cleanup is limited to exact per-run container and volume names.
- Added optional frozen Book Edition running matter: book-title headers, book-title footers, and page numbers. Editions that enable these controls use a versioned layout payload and v4 seal, while historical v3 digests remain canonicalized to the original nine layout fields. DOCX emits standard header/footer parts, relationships, and a `PAGE` field; EPUB emits paged-media margin-box CSS; ZIP/DOCX/EPUB manifests carry the same frozen profile, and the Edition workbench exposes the controls.
- Added optional book-revision coordinator Worker identity via `NOVELFORGE_BOOK_REVISION_COORDINATOR_WORKER_ID`. The identity is carried only in internal idempotency keys, private lease tokens, errors, and poll logs; SQLite compare-and-swap remains the cross-node ownership gate, with regression coverage for two-node contention.
- Added the coordinator Worker's `(updated_at, coordinator_id)` keyset index to the explicit schema v8 migration and required-index contract, so offline verification fails closed instead of relying on runtime storage initialization. Added shared-SQLite process contention and expired-lease takeover regression coverage, including a 64-row backlog where four processes must produce exactly one owner per row and three replacement processes recover the full batch without incrementing the existing action attempt.

- Added configurable frozen Edition layout controls. The create request can freeze A4/A5/Letter page size, font family, font size, margins, line spacing, first-line indentation, alignment, chapter page breaks, and an optional table of contents. DOCX, EPUB, Markdown, and ZIP metadata render the same frozen layout, and explicit layouts are covered by the v3 payload seal; running matter and the first advanced pagination controls are covered separately above, while complex templates, chapter parity, and widow/orphan controls remain future work.
- Fixed bounded coordinator-worker scans so active waiting leases are skipped without starving later ready coordinators; each poll now walks `updated_at + coordinator_id` keyset pages up to 5000 rows while still advancing at most the configured batch size. Real SQLite cursor coverage and a 503-active-waiting pressure regression cover work beyond the first 500-row page.
- Added a fail-closed regression for the coordinator worker's 5000-row per-poll scan ceiling, preventing pathological backlogs from making one scheduler tick unbounded.
- Added an opt-in `book-revision-worker` Compose profile and reusable coordinator scheduler. It polls explicitly authorized, durable coordinators in fair update order, advances at most one action per coordinator per poll, skips active waiting/running leases, and resumes only expired coordinator leases through the existing authorization/source/revision gates. The worker never creates authorizations, enqueues Workflows, imports or accepts Manuscripts, and refuses to initialize branch storage until the novels schema is current.
- Added durable lease heartbeats for long-running Book Revision Action Coordinator steps. While a nested post-acceptance action is executing, a bounded async heartbeat renews the coordinator row lease without changing its optimistic revision; if renewal loses the compare-and-swap, the request fails closed and the next attempt can safely recover after expiry. Added a short-lease regression proving a slow step remains owned through completion.
- Added schema v8 durable Book Revision Action Coordinator. A coordinator freezes a dedicated authorization, assessment/plan digests, accepted-source fingerprint, ordered action allowlist, and bounded attempts; cross-request `GET/POST .../coordinators` plus `/advance` persist revision, lease, one-step checkpoints, retries, and blockers. Browser/request interruption is recoverable, authorization or source scope drift and concurrent leases fail closed, and the coordinator never enqueues, imports, or accepts Manuscript. The Edition workbench exposes explicit start/continue-one-step controls.
- Added optional frozen PNG/JPEG cover binaries to R7 Book Editions without a table migration. The create request accepts at most 5 MB, public Edition responses expose only media type/extension/length/hash/alt text, and the private bytes are bound to a v2 payload seal. ZIP includes the original cover and reader Markdown reference, DOCX embeds it through an image relationship, and EPUB publishes it as the package cover image. All formats revalidate type, length, hash, bytes, and seal before delivery; corrupt or seal-less cover payloads fail closed. The Edition workbench now validates, previews by filename, removes, and submits an optional cover, while the Nginx `/api/` route explicitly admits the bounded base64 JSON request with an 8 MB body limit.
- Added a dedicated, revocable R7 Book Revision action authorization scope in schema v7. Grants are limited to one branch, current assessment digest, current action-plan digest, ordered action allowlist, and a timezone-aware expiry capped at 24 hours. Authorized execution records the authorization ID/revision in the existing batch ledger, rechecks authorization before each step, remains fail-closed after revoke/expiry/scope drift, and never authorizes Manuscript acceptance. The Edition workbench can create a one-hour scope, execute it, list it, and revoke it while retaining the existing manual-confirmation path.
- Added deterministic title and copyright-page layout from frozen Edition publication metadata. Reader Markdown now carries subtitle, author, and copyright information; DOCX emits title/copyright pages with page breaks; EPUB emits title/copyright XHTML resources, navigation entries, manifest items, and spine order. Empty publication metadata keeps only a title page and never invents copyright text.
- Added a hidden v1 payload seal to newly frozen Book Editions without a table migration. ZIP, DOCX, and EPUB exports now validate the complete frozen payload, accepted正文 hashes, and frozen Book Review chapter coordinates before returning bytes; legacy Editions without a seal fall back to review-coordinate reconciliation. Malformed JSON and removed chapters fail closed with a generic HTTP 500 integrity response. Added a deterministic 24-chapter, roughly 700,000-character cross-format regression plus damaged-payload coverage.
- Added append-only retry attempts and cross-request per-chapter checkpoints for R7 post-acceptance actions. Failed or interrupted Fact Projection and Story State retry/replay attempts retain `processing`/failed audit evidence, persist chapter outcomes after each chapter, and a new retry resumes only unresolved chapters while completed/no-change/not-required chapters are not repeated.
- Added a 15-minute processing lease for post-acceptance actions. A fresh retry key observes an active attempt instead of starting a concurrent projection; an expired attempt is closed with an auditable blocker before checkpoint takeover.
- Renewed post-acceptance action leases on every persisted single-action and batch checkpoint. The hidden heartbeat supersedes the immutable creation time for concurrency and takeover checks, remains absent from API action results, and legacy ledger rows continue to fall back to `created_at` without a schema migration.
- Added a deterministic, read-only post-acceptance action plan endpoint and workbench panel. It orders Fact Projection, Story State projection, continuity recheck, Story State replay, and Book Review refresh with dependencies, chapter scope, and prior-attempt status; it never performs writes or authorization implicitly.
- Added an explicit, bounded post-acceptance batch executor at `.../post-acceptance-assessment/action-plan/execute`. The request must bind the current assessment digest, read-only plan digest, ordered action allowlist, and `confirm_plan=true`; each step refreshes the plan and reuses the existing single-action digest/source/lease/checkpoint gates. Failed or processing steps stop the batch, nested action rows remain auditable, and Manuscript acceptance is never performed.
- Changed the R7 workbench action key policy so the first request remains stably idempotent, failed attempts allocate deterministic `retry:N` keys, and completed attempts remain idempotently readable instead of being re-executed.
- Bound cross-assessment checkpoint reuse to a hidden accepted-source fingerprint; a refreshed assessment can resume safely when chapter IDs/revisions/hashes are unchanged, while source changes never inherit old progress.
- Hardened R7 multi-chapter post-acceptance actions with per-chapter status recording. Fact Projection and Story State retry/replay actions now continue after an individual chapter failure, persist `failed`/`blocked` chapter outcomes and blockers, and remain fail-closed at the action level; the workbench summary reports both failed and blocked chapter counts.
- Improved the R7 action history panel to show the first blocker messages alongside multi-chapter completion summaries, so failed recovery actions remain actionable after reload.
- Extended the R7 revision branch workspace with explicit post-acceptance action controls and audit history. Recommended `refresh_book_review`, projection retries, continuity recheck, and Story State replay actions are executable only with the current `assessment_digest`; stable per-branch/assessment/action idempotency keys and reloadable action history make multi-chapter outcomes visible as completed/failed chapter counts. No action auto-accepts Manuscript or bypasses existing projection/replay gates.
- Added a read-only R7 post-acceptance assessment for Book Revision Branches at `GET /api/v1/novels/{novel_id}/book-review/revision-branches/{branch_id}/post-acceptance-assessment`. It compares frozen accepted sources with current Manuscript revisions, identifies pending branch candidates and external accepted changes, reports Fact Projection and Story State outbox status, and exposes continuity/replay ranges plus recommended controlled actions. The assessment is fail-closed and never enqueues, accepts, reprojects, replays, or mutates authority.
- Tightened R7 manuscript review context. Chapter list/detail responses expose the read-only latest candidate Workflow binding; the manuscript reader labels book-revision versus ordinary candidates and shows bounded first-change snippets against the accepted baseline. Accepting a book-revision candidate never advances unrelated full-book orchestration, while ordinary orchestration advances only when its current step exactly matches the accepted manuscript chapter, candidate revision, and source Workflow run.
- Added read-only Workflow bindings to R7 revision task status. Workflow summaries expose only `generation_target`, branch ID, and task ID; the Edition workspace correlates the latest run, preserves the expanded branch across reloads, displays queued/running/resumable/failed/import-ready state, and reuses the existing explicit Manuscript import action without exposing frozen request metadata or changing authority.
- Added safe execution for ready R7 book revision tasks through the existing asynchronous Chapter Workflow queue. The enqueue route is branch/task bound and idempotent; Worker Grounding and Manuscript import both revalidate the frozen Project/planning revisions and accepted Manuscript revision/hash, while import and acceptance remain explicit and no projection occurs before acceptance.
- Changed revision execution-plan UI loading from workspace-wide N+1 requests to per-branch lazy loading with cached results and retryable failures.
- Added the first R7 book revision branch vertical slice. `POST /api/v1/novels/{novel_id}/book-review/revision-branches` creates a candidate-only, append-only branch bound to the exact Book Review snapshot, Project revision, accepted Manuscript revisions/hashes, planning revisions, and selected findings; deterministic impact analysis reports direct/downstream chapters, affected Arcs, continuity/fact-projection recheck ranges, Story State replay start, and planning refresh requirements. Idempotency, stale/conflict gates, list/detail reads, and finding selection UI are included; no正文, Canon, Memory, Temporal Graph, Story State, or Manuscript is mutated.
- Added an R7 Book Review finding handling ledger. Findings now have deterministic snapshot-bound IDs; explicit PATCH operations append optimistic-revision handling events for `open`, `acknowledged`, `resolved`, or `wont_fix`. Old snapshot records become stale, GET Book Review remains read-only, and author handling never changes machine review status or bypasses Edition freeze gates.

## Unreleased
- Blueprint Chapter Plan 批量生成现会在候选进入 `ready` 前复用全书验证使用的完整章节约束，包括 Brief grounding；越界候选保留 append-only 失败事件且不保存结果。新增回归覆盖未授权证物载体在单章阶段 fail closed。真实隔离 14B 全书候选仍因4章 grounding/覆盖问题被拒绝，未接受、未生成正文或写入正式库。
- Added cross-format Edition export reconciliation coverage: ZIP, DOCX, and EPUB manifests must agree on chapter coordinates, titles, and frozen content hashes, while the generated document payloads are checked for the frozen chapter text and ZIP raw files are rehashed.
- Added typed Edition publication metadata for author, subtitle, description, publisher, language, and copyright notice. Metadata is frozen with the Edition without changing the schema version, remains backward-compatible for existing rows, and is emitted to ZIP `book.json`, DOCX core properties, and EPUB package metadata; basic frozen layout controls are now covered separately above.

- Added Edition-bound ZIP export at `GET /api/v1/novels/{novel_id}/editions/{edition_id}/export`. It reads only the frozen Edition payload, validates chapter coordinates/counts and content hashes, emits both reader Markdown and raw per-chapter text files for exact hash reconciliation, emits a source-bound manifest with snapshot token and frozen revisions, is byte-deterministic for repeated exports, and returns Edition identity headers. The existing current-authority `/export` route remains backward compatible.
- Added deterministic standard-library Edition-bound DOCX and EPUB exports at `/editions/{edition_id}/export/docx` and `/editions/{edition_id}/export/epub`. Both packages include the frozen Edition manifest, chapter order/titles, and accepted正文; EPUB keeps the required uncompressed `mimetype` entry first, and DOCX includes stable core metadata. Basic layout controls are now covered by the configurable Edition layout slice.
- Added the first R7 Book Edition freeze vertical slice. A passing, revision-bound Book Review can be frozen through `POST /api/v1/novels/{novel_id}/editions` into an append-only Edition containing accepted chapter content, hashes, planning revisions, Story Arc revisions, Workflow provenance, and the review snapshot. The request is token-bound, rechecks Project revision inside `BEGIN IMMEDIATE`, is idempotent for the same snapshot, and never writes Canon, Memory, Temporal Graph, Story State, Manuscript, or planning candidates. Added the “成书版本” workbench view and read/list APIs; Edition-bound DOCX/EPUB are now available in the same R7 slice.
- Added an opt-in romance benchmark fixture profile for cross-topic Qwen stability checks while keeping short/medium/long scenario coordinates stable; empty benchmark selections no longer silently run the default suite. Recorded `data/qwen_chapter_benchmark_romance_short_v2.json` as machine-only `review_required` evidence (1/3 scenes, state-change hard-gate failures, no authoritative writes).
- Calibrated romance fixture state-change evidence to natural relationship/revelation markers (`相信/信任`, `刻痕/改写`) without weakening length, future-information, or repetition gates; recorded `data/qwen_chapter_benchmark_romance_short_v3.json` as machine `pass` (3/3 scenes, 1581/1200 characters, overall 85, no authoritative writes). Human acceptance remains absent.
- Recorded the romance medium retest `data/qwen_chapter_benchmark_romance_medium_v1.json` as machine `pass` (3/3 scenes, 2769/2400 characters, overall 84, 27,190 tokens, no authoritative writes); this is cross-length machine evidence only.
- Added machine-score-free benchmark blind-review export and offline rating merge. `--blind-from-report` never calls the provider, `--merge-report` computes explicit machine-minus-human deltas from an existing artifact, and unknown sample IDs fail closed; recorded `data/qwen_chapter_benchmark_romance_short_v3_blind.json` as the first blind packet.

- Tightened the read-only chapter benchmark's Writer information boundary after Qwen evidence: `reserved_terms` remains available to the deterministic future-leakage validator but is removed from Writer-visible Scene Contract JSON and explicit marker fields. Added prompt-boundary regression coverage and recorded short/medium v5/v3 Compose retests; all reports remain candidate-only with no human acceptance implied.
- Recorded the long `qwen3:8b` boundary retest (`data/qwen_chapter_benchmark_long_v3.json`): 3/3 scenes, 5613/4800 non-whitespace characters, overall 84, no future-information hard-gate failure, and no authoritative writes. The report remains machine-only evidence; repeated prose and over-forward plot movement still require human calibration.
- Added a deterministic exact-repetition hard gate to the read-only benchmark: 80 repeated non-whitespace characters block a candidate at chapter or scene scope, while semantic similarity remains advisory. The clean fake-provider fixture and short Qwen v6 pass with the gate; retrospective inspection marks the prior long v3 artifact as containing a 441-character repeated passage, so it must not be treated as an unqualified machine pass under the new gate.
- Tightened the read-only chapter benchmark after real Qwen evidence: each scene now has a bounded three-call completion/continuation loop, explicit required/state-change evidence prompts, an abstract future-scene information boundary, and a deterministic 90% per-scene length hard gate. Short candidates can no longer receive a false `pass` from a clean model Review; reports expose the bound and ratio in metadata.
- Added a read-only `backend/app/benchmarks` chapter-quality benchmark vertical slice. Fixed short/medium/long Scene Contract fixtures run Draft/Review/Rewrite/Re-review in memory and emit auditable stage latency, token, validator, Committee/Quality Vector, review-required, and configured cost-estimate fields. Reports and samples enforce `persisted=false`/`writes_performed=false`; optional `HumanRating` values remain separate from machine scores and produce explicit calibration deltas. The CLI writes only an experiment JSON artifact and never Canon, Manuscript, Story State, or Orchestration state.
- Added the first R6 Orchestration Recovery Assessment at `GET /api/v1/novels/{novel_id}/orchestrations/{orchestration_id}/recovery`. It is revision-bound and fail-closed: it reports the current chapter, Workflow/Committee blockers, stale planning bindings, prior accepted checkpoint, affected following chapters, Arc Review requirement, and a recommended controlled action without mutating state. The matching `POST` endpoint only permits an assessment-approved `retry`, `advance`, or `resume`; successful actions append `orchestration_recovery_action` audit events, while candidate acceptance, plan refresh, and Arc Review remain separate domain actions. The production workbench displays the assessment and checkpoint evidence.
- Added the first read-only R6 Arc Review vertical slice at `GET /api/v1/novels/{novel_id}/arcs/{arc_id}/review`. It deterministically audits Arc/Chapter Plan freshness, accepted-only Manuscript coverage and source bindings, target/actual word counts, per-chapter Committee quality evidence and Critic failures, plus Story State due/overdue obligations; it returns `pass`, `review_required`, or `not_ready` with path-level findings and an optional optimistic `expected_arc_revision` guard. It does not mutate plans, Manuscripts, Canon, Story State, or Orchestration state.
- Added the first R6 Production Authorization vertical slice: `supervised` remains the default, while `authorized_auto` requires an explicit authorization ID/revision and timezone-aware expiry. Auto-accept now fails closed unless the completed Workflow, committee decision, hard gates, critic/story-state evidence, full quality vector thresholds, fresh grounding source revisions, and exact Manuscript candidate binding all match; blocked decisions remain `waiting_for_acceptance` with audit events, and successful acceptance reuses Manuscript projection boundaries while recording authorization and quality evidence.
- Added the R6 authorization lifecycle update route: supervision can be granted automatic production, active authorization can be rotated only with a strictly increasing authorization revision and future timezone-aware expiry, and every grant/update is append-only audited without changing candidate, accepted Manuscript, or Story State data.
- Bound queued Workflow attempts to the exact production authorization snapshot; revocation/regrant or rotation cannot retroactively authorize a candidate generated under a different authorization, and blocked imports retain an auditable fail-closed reason.
- Added Story State obligation Grounding and Committee enforcement: current-chapter foreshadow, question, and thread due/overdue issues are injected into full and scene-scoped Writer/Critic context; overdue items without a matching proposal become deterministic hard gates, high-importance resolution overdue items fail closed to `review_required`, and due-window items remain advisory. Planned obligations remain separate from occurred state, and projects without a Story State plan use an explicit non-blocking `no_plan` mode.
- Added targeted Critic re-review after scene-scoped rewrites: only the affected specialists are called again, protected quality dimensions are carried forward, and any threshold regression fails closed to `review_required` with explicit regression evidence.
- Added cross-chapter orchestration quality metrics with cumulative Critic calls, failures, prompt/completion/total tokens, latency, and configurable input/output price estimates; summaries and the workbench expose `quality_metrics` without treating estimates as billing or allowing any Canon write.
- Added deterministic importance-based Critic routing for full-book orchestration: configured full committees remain the default, while routine chapters can use a configured core set and first/last/Story Arc-boundary or explicitly listed chapters use the full committee; every request records the selected route.
- Extended hybrid Critic configuration through the full-book Orchestration and workbench, including per-Workflow token hard budgets, preflight reservation, cumulative usage/latency audit, fail-closed budget exhaustion, and deterministic `rewrite_scope` impact boundaries consumed by Rewrite and shown in the run inspector.
- Added the first hybrid Review Committee vertical slice with independently routed Continuity, Character, Plot, Emotion, Pacing, Prose, and Originality Critic Agents, strict JSON evidence contracts, per-critic provider/model/token/latency/prompt provenance, bounded timeouts, and fail-closed `review_required` handling; deterministic mode remains the default and no Critic/Judge path writes Canon.
- Added Dynamic Story State schema v2 with immutable accepted-only ChapterStateDelta/NovelStateSnapshot replay, a recoverable Manuscript-acceptance outbox, exact evidence and Canon-entity validation, accepted-revision replacement/revalidation, read APIs, and fail-closed Chapter Grounding.
- Added immutable StoryStatePlan registries derived from an accepted full-book Global Director, including canonical character alignment, narrative threads, foreshadow/payoff windows, narrative-question windows, idempotent recovery, and deterministic due/overdue obligation reports.
- Added a strict Review `story_state_proposal` contract for evidence-backed CharacterState, directional RelationshipState, Foreshadow, Narrative Question, and Thread changes; accepted projection derives before-values from the prior Snapshot and enforces plan windows/state machines before committing.
- Added the first deterministic Scene Engine vertical slice: Chapter Plan scene beats compile into stable Scene Contracts with exact word budgets, POV/participants/location, rhythm, objectives, conflict/reveal, turning point, opening/exit state, and required state changes; Chapter Grounding now carries the contracts without allowing direct prose or Canon writes.
- Added deterministic Scene Contract validation for explicit POV/location/participant markers, required and forbidden terms, future-scene leakage, state-change evidence, and closing-state markers; segmented drafting now retries only the failing scene within a bounded budget and commits a candidate only after validation.
- Added append-only workflow scene revision persistence with stable IDs, candidate hashes, validation evidence, restart-safe read APIs, and idempotent finalize behavior; scene candidates remain separate from Manuscript revisions and Canon projection.
- Added the first deterministic Review Committee/Quality Vector layer: model ReviewReport issues are normalized into critic findings, latest Scene Contract retry results become blocking hard-gate findings, and each review round records a pass/targeted-rewrite/review-required decision plus a scoped rewrite plan without mutating prose or Canon.
- Added a replayable seven-dimension Critic Panel adapter that maps deterministic gate evidence to Continuity, Character, Plot, Emotion, Pacing, Prose, and Originality scores/findings without introducing extra model calls or authoritative writes.
- Added cross-Workflow scene checkpoint recovery: exact parent lineage and Chapter Plan/source-digest matching select the longest contiguous validated scene prefix, resumable segmented-draft runs continue at the next scene, explicit scene ID/order overrides are supported, and checkpoint provenance remains audit-only.
- Added a restart-persistent, non-authoritative Blueprint candidate workspace with two-stage Story Bible/Novel Plan generation, candidate-context planning, optimistic operation leases, strict idempotency and ownership, source staleness, event history, deterministic requirement evidence, and explicit zero-write separation from authoritative planning.
- Added recoverable aggregate Blueprint acceptance that rebinds Novel Plan to the newly accepted Story Bible revision, reuses existing domain acceptance services, records candidate digests for crash-safe retries, gates unresolved requirements, and prevents duplicate or concurrent authoritative writes.
- Added Story Bible entity alignment inside aggregate acceptance and deterministic Novel Plan character-reference rebinding; unresolved candidate references now fail closed before Novel Plan persistence.
- Added a structured Blueprint review workspace with resumable run navigation, Story Bible and Novel Plan cards, requirement coverage confirmation, audit events, aggregate acceptance controls, and Quick Create handoff that no longer accepts Story Bible prematurely.
- Added optimistic Blueprint candidate editing with structured author forms, strict schema and cross-candidate character-reference validation, deterministic coverage recalculation, edit audit metadata/events, and zero authoritative writes before aggregate acceptance.
- Added deterministic Blueprint requirement coverage v2 with forbid/require/preference intent parsing, subject and polarity evidence, cross-requirement and candidate conflict gates, metadata exclusion, evidence excerpts, and explicit legacy-report revalidation.
- Added independent append-only Blueprint Candidate revisions with legacy workspace baselines, owner-scoped history/detail/diff APIs, deterministic downstream impact, complete or partial restore-as-new-version semantics, acceptance impact analysis, and structured UI review without authoritative planning writes.
- Added non-blocking Blueprint semantic coverage advisory using bounded embedding cosine matches for unresolved requirements; reports explicitly preserve deterministic hard-gate status and all Run/Candidate/authoritative revisions.
- Started R2 with a candidate-only deterministic full-book compiler that allocates exact Volume/Arc/Chapter coordinates and word budgets, eight global story stages, and a non-uniform per-chapter Narrative Rhythm with terminal build/tension/climax/aftermath/release visualization.
- Added append-only full-book Compilation artifacts with an independent cN revision, optimistic Run concurrency, Candidate revision binding, explicit stale detection, restart-persistent UI recovery, and zero authoritative Arc/Chapter writes.
- Added a typed `global_story_director_v1` initial control plan inside each compilation, covering mainline/conflict/question, climax coordinates, plot and character milestones, foreshadow windows, stage emotion/rhythm directives, and fail-closed coordinate validation without pretending runtime Story State exists.
- Added recoverable Blueprint Story Arc batches using internal candidate Bible/Plan grounding, fixed compilation coordinates and chapter ranges, append-only per-coordinate attempt revisions, leases, retryable failures, stale propagation, UI progress, and zero authoritative Story Arc writes.
- Added recoverable Blueprint Chapter Plan batches gated by ready Arc candidates, with deterministic temporary candidate Arc IDs, candidate Bible/Plan/Arc/prior-Chapter grounding, fixed chapter/word/stage/rhythm contracts, scene/state-change gates, append-only retries, UI progress, and zero authoritative Chapter Plan writes.
- Added a read-only full-book Blueprint validator with explainable path-level issues and hard gates for stale sources, complete Arc/Chapter coordinate coverage, revision binding, word budgets, Director contracts, scene/state changes, coverage conflicts, and candidate-only persistence boundaries.
- Added append-only Story Arc and Chapter candidate review histories with author edits, per-coordinate field diffs, restore-as-new-revision behavior, explicit Chapter invalidation after Arc revision changes, and structured Blueprint Studio review controls.
- Added recoverable full-book Blueprint acceptance that reuses all authoritative domain services, rebinds candidate character/location/Arc references, checkpoints each accepted Arc/Chapter by candidate digest, reconciles writes after checkpoint failure, prevents duplicates, and exposes a validator-gated one-click UI action.
- Added a typed Book Brief view and optimistic-concurrency update API over Novel Project, including outline readiness/advisory fields, chapter-count estimation, non-destructive metadata merging, and downstream stale behavior without writing authoritative planning candidates; Quick Create now saves this contract before generation, only requires a story idea plus target word count, and exposes optional audience, POV, chapter-length, and ending constraints.
- Adopted the Automatic High-quality Novel Roadmap 2.1, centered on Book Brief, full-book Blueprint, Director layers, Dynamic Story State, Scene Engine, Critic Committee, Quality Judge, autonomous production, and book-level editions.
- Added Quick Create with review-only Story Bible generation, explicit Story Bible acceptance/entity alignment, followed by review-only Novel Plan generation.
- Added a reviewed Auto Planning Wizard that creates one Story Arc and a deterministic Chapter Plan range, then optionally starts a range-scoped Novel Orchestration without bypassing planning acceptance.
- Added bounded structured-output regeneration for Story Bible and Planner candidates while preserving `persisted=false`, source revisions, fixed coordinates, and strict schema validation.
- Added request-scoped Provider connection tests for Ollama, OpenAI-compatible, and Anthropic protocols without persisting credentials or changing Workflow configuration.
- Improved Orchestrator recovery for resumable Workflow Runs and exposed safe production synchronization/retry behavior in the workbench.
- Hardened Chapter Workflow grounding and generation with accepted-ending continuity, scene-beat segmented drafting, deterministic scene contracts, repetition/overlap cleanup, plan-boundary checks, and auditable fail-safe results.
- Replaced duplicated historical implementation snapshots with a current `v1.0.0` plus post-release development status and marked the pre-1.0 Roadmap as historical.
- Fixed Hosted Release checksum verification to append and verify every `SHA256SUMS` member from the `dist` directory; the immutable `v1.0.0` tag then completed its manual Hosted Release rerun with all three assets published.

## v1.0.0

- Added a fail-closed release-readiness contract and `go-no-go` CLI that aggregate required acceptance evidence while keeping local release admission distinct from pending Hosted CI/Release distribution.
- Added a real local-Qwen product journey drill covering Project/Story Bible/Canon alignment, candidate-only Planner generation, explicit planning acceptance, idempotent async Workflow, quality gate, explicit Manuscript acceptance, fact projection, deterministic export, restart durability, and user-scope isolation.
- Promoted the five application/package identities to `1.0.0` without changing schema v1 or the released planning, manuscript, plugin, authentication, deployment, or dependency boundaries.
- Recorded a 15/15 local release drill and post-CI-fix verification with 535/535 Backend tests, 21/21 Frontend tests, complete real-Qwen journey evidence, deterministic export, and `local_decision=go`; Hosted distribution remains pending until CI and GitHub Release actually succeed.
- Replaced invalid job-level `runner.temp` expressions in Hosted CI/Release with isolated Ubuntu temporary paths and made release validation reject this pre-job workflow failure mode; corrected the Frontend test command to use Node 22's `--experimental-test-isolation` spelling.

## v1.0.0-rc.2

- Locked the accepted Backend Linux/Python runtime to 34 exact distributions and made Docker/CI install from the lock with `pip check` instead of resolving broad project ranges.
- Pinned Python, Node, Nginx, Ollama, and every GitHub Action to immutable SHA-256 or commit references; added automated lock, integrity, and mutable-reference release gates.
- Added a machine-readable schema-aware upgrade/rollback matrix, fail-closed compatibility assessment CLI, isolated RC1 rollback probe, and dependency update runbook.

## v1.0.0-rc.1

- Changed Backend, Frontend, and Ollama host-port defaults to loopback-only bindings and disabled Backend debug mode by default.
- Added a startup deployment-security gate that rejects unauthenticated or debug-enabled non-loopback exposure unless the operator explicitly accepts the risk.
- Added baseline Nginx browser security headers, repository-level deployment contract tests, live binding/header verification, and Backend Python package version identity to the release gate.

## v0.16.0-alpha.2

- Added an opt-in trusted local plugin runtime with Manifest v2 entry-point SHA-256 verification, single-read verified source execution, explicit permission admission, and default-off Compose configuration.
- Added capability-scoped, plugin-namespaced transactional extension registration plus sealed activation contexts, synchronous/asynchronous lifecycle hooks, reverse-order rollback, and sanitized failure states.
- Integrated activation and guaranteed teardown into Backend and Worker lifecycles, including startup cancellation and worker failure, while retaining Manifest v1 as catalog-only and exposing no upload, remote-install, or hot-reload API.

## v0.16.0-alpha.1

- Added a versioned, strict plugin manifest contract with explicit capabilities, permissions, entry point metadata, Plugin API compatibility, and inclusive/exclusive Core SemVer bounds.
- Added deterministic read-only plugin discovery, exact environment allow-list enablement, duplicate/missing/incompatible fail-closed validation, and an administrator-only catalog API.
- Mounted the operator-managed plugin root read-only in Backend and Worker while intentionally keeping third-party code execution and upload/install APIs disabled for this phase.

## v0.15.0-alpha.38

- Added PR/push CI for full Backend regression, Frontend test/build verification, portable Compose validation, and all production image builds.
- Added tag-gated release automation that produces a deterministic verified source archive, a three-image archive, `SHA256SUMS`, Actions artifacts, and a GitHub Release.
- Added fail-closed Backend/Frontend/lock/tag/acceptance version validation, artifact member manifests, independent verification, and tamper rejection.
- Replaced the host-specific Backend Compose context with `./backend` and documented backup-gated upgrades, schema-aware rollback, and local release rehearsal.

## v0.15.0-alpha.37

- Added deterministic, in-memory novel ZIP exports containing current Project, Story Bible, entity registry, Novel Plan, Story Arcs, Chapter Plans, and accepted Manuscript only.
- Added a versioned manifest with per-member byte counts and SHA-256 hashes, accepted-source revision provenance, and an out-of-band manifest checksum response header.
- Added optimistic snapshot conflict detection, accepted-content integrity validation, strict novel/user isolation, and candidate Manuscript exclusion.
- Added an authenticated workbench download action and a production HTTP export drill that verifies every member and repeat-download determinism without retaining temporary archives.

## v0.15.0-alpha.36

- Added explicit schema version 1 contracts for all five authoritative SQLite databases, covering complete business table, column, and named-index sets.
- Added read-only status, backup-gated offline upgrade, strict verification, per-authority migration ledgers, fixed checksums, and idempotent reruns.
- Added historical schema bootstrap, transactional per-database rollback, incomplete-schema and tampered-ledger rejection, and newer-database fail-closed startup guards.
- Added a PowerShell maintenance workflow that rehearses migration on an isolated restored copy before upgrading production authorities.

## v0.15.0-alpha.35

- Added an offline multi-store backup CLI for the five authoritative SQLite databases and two FAISS index/mapping pairs.
- Added strict manifests with SHA-256, SQLite integrity/schema metadata, load-tested FAISS dimension/count metadata, and explicit rebuild state.
- Added fail-closed path/layout validation, backup verification, dry-run-by-default restore, and new-directory-only recovery without in-place production overwrite.
- Added a manifest-last finalization fallback for Windows bind mounts that reject atomic directory replacement.
- Added backup/restore operator documentation and focused tests while centralizing the Backend application version.

## v0.15.0-alpha.34

- Added configurable OpenAI, Anthropic Claude, and Alibaba Cloud Model Studio/DashScope chat Provider adapters without changing business-layer contracts.
- Added async non-streaming and SSE streaming mappings, token usage normalization, model overrides, and bounded non-billable Models API health probes.
- Registered honest cloud capabilities and configuration state in the Provider catalog while keeping API keys and endpoints out of responses and logs.
- Added official Anthropic SDK dependency, empty-key environment examples, 14 Provider-focused tests, full backend/frontend regression, and local Qwen availability verification.

## v0.15.0-alpha.33

- Added a revisioned Prompt catalog with deterministic current/explicit revision resolution for Agent, Consistency, and Memory prompt identities.
- Recorded trusted system-prompt and fully assembled provider-visible request SHA-256 provenance without exposing prompt content.
- Propagated prompt provenance through Agent and Planner results, persisted Workflow step metadata, Consistency analysis responses, and extracted Memory metadata.
- Replaced client/provider-supplied provenance at the Agent boundary so audit identity cannot be forged through request or response metadata.
- Displayed selected Prompt revisions in Planner candidate and Workflow inspector views, with backend/frontend regression and real Qwen candidate-only acceptance.

## v0.15.0-alpha.32

- Added a backward-compatible Provider catalog that reports capabilities and distinguishes registered, configured, and currently available states.
- Added explicit, bounded, concurrent health probes with sanitized errors and no secret or endpoint disclosure.
- Made local Qwen endpoint/model and DeepSeek endpoint/model/key configuration authoritative; fixed the DeepSeek settings attribute mismatch and zero-temperature handling.
- Added Provider/Model catalog selection to the Vue Workflow form with configuration and live availability labels plus an offline fallback.
- Added Provider-focused backend and frontend coverage, real Ollama catalog acceptance, and production frontend image verification.

## v0.15.0-alpha.31

- Added opt-in Bearer authentication backed by operator-configured token-to-user and role mappings, with fail-closed validation when enabled.
- Bound declared request identity and existing Novel, Workflow Run, and Memory ownership to the authenticated user while hiding cross-user resources behind HTTP 404.
- Restricted global queue, Worker, dead-letter, operations, and Prometheus endpoints to the `admin` role and rejected unscoped project/Workflow listings.
- Added `/api/v1/auth/me`, OpenAPI Bearer security declarations, a public health exception, and a session-only workbench token input.
- Added Compose and `.env.example` configuration without committing secrets.

## v0.15.0-alpha.30

- Added Story Bible, Novel Plan, Story Arc, and Chapter Plan domain editors with structured fields, advanced JSON sections, revision display, and optimistic save semantics.
- Added local Qwen Planner candidate generation, editable candidate review, explicit acceptance, source revision display, and client-side stale/fixed-coordinate gates without bypassing backend validation.
- Added new Story Arc and Chapter Plan creation flows while keeping existing entities on their independent stable IDs and revisioned PUT APIs.
- Added a grounded single-chapter Workflow form that binds the exact fresh Chapter Plan revision and submits through the persistent async queue with idempotency and priority headers.
- Added deterministic planning payload/coordinate tests and async Workflow API tests, bringing the frontend suite to 14 tests.
- Fixed the frontend container healthcheck to use the explicit IPv4 loopback address and verified the production container reaches `healthy`.
- Verified real Qwen Novel Plan, Story Arc, and Chapter Plan candidate-only/accept flows plus direct stale propagation/repair and idempotent Workflow queueing through the Nginx workbench proxy.

## v0.15.0-alpha.29

- Added the Vue 3 creation workbench with user-scoped Project library, six-stage planning/production overview, and responsive desktop/mobile layouts.
- Added Chapter Plan, Workflow Run, and whole-novel Orchestration operations without bypassing freshness, quality, or human acceptance gates.
- Added Manuscript revision review, optimistic explicit acceptance, frozen fact display, per-sink projection checkpoints, and safe retry controls.
- Added a typed frontend API client, deterministic helpers, API/pure-function tests, and single-process Vue bundle verification.
- Added a reproducible Node/Vite-to-Nginx image, same-origin Backend proxy, SPA fallback, static caching, healthcheck, and Compose service on host port `18081`.
- Verified the retained 08D.3 Project through the workbench API surface, production Docker runtime, 8 frontend tests, and 434 backend regression tests.

## v0.15.0-alpha.28

- Froze reviewed candidate facts into immutable Manuscript revisions and atomically enqueued projection outbox items only when an approved revision was explicitly accepted.
- Added idempotent, checkpointed projection into Long-term Memory, FAISS Vector, and Temporal Graph with exact accepted-Manuscript provenance.
- Added retry, startup recovery, failed-sink repair, and safe retraction/reactivation when an accepted Manuscript revision is replaced or selected again.
- Added chapter-valid relationship, life-state, and location transition handling while keeping character belief isolated from world-state constraints.
- Added fact-projection status/retry APIs with strict novel/chapter/revision scope validation.
- Added real `qwen3:8b` Workflow-to-Manuscript acceptance, dual-lane retrieval, restart persistence, and 434-test regression coverage.

## v0.15.0-alpha.27

- Added bounded, provenance-preserving pre-writing constraints from Project, Story Bible, Canonical Entity Registry, and chapter-valid Temporal Graph state.
- Added structured Qwen candidate-fact extraction plus deterministic identity, relationship, life-state, location, timeline, evidence, and knowledge-scope checks.
- Added three candidate-only Consistency APIs with strict user/novel isolation and no Graph, Memory, Vector, Canon, or Manuscript writes.
- Integrated deterministic consistency conflicts into Chapter Review, Rewrite, and Re-review so confirmed blocking conflicts cannot pass the quality gate.
- Bound extractor and grounded Review chapter coordinates to the authoritative request/Chapter Plan coordinate.
- Added real `qwen3:8b` conflict acceptance and 408-test regression coverage.

## v0.15.0-alpha.26

- Added an independent SQLite Temporal Graph authority for events, relations, normalized participants, chapter-valid intervals, and immutable revision snapshots.
- Enforced canonical entity references plus exact Story Bible or accepted Manuscript source revisions without automatic fact extraction or persistence.
- Added current/historical Graph APIs, deterministic entity/time-aware retrieval, and optimistic concurrency with HTTP 409 conflicts.
- Replaced the placeholder Graph lane with the real Temporal Graph provider while preserving Vector-only degradation for unavailable scopes.
- Forwarded active entities and chapter coordinates through Memory Context, Chat, Novel Agent, and grounded specialized Agents.
- Added real Graph/Vector fusion and local `qwen3:8b` acceptance plus 390-test regression coverage.

## v0.15.0-alpha.25

- Added concurrent Vector/Graph retrieval lanes with independent timeout, failure isolation, and explicit degradation diagnostics.
- Added deterministic reciprocal-rank fusion, normalized-content deduplication, provenance, `top_k`, and character-budget enforcement.
- Reused Working/Long-term Hybrid Memory for the Vector lane while keeping Session Memory exact-scoped in SQLite.
- Integrated fused retrieval diagnostics into Memory Context, Novel Agent, Chat, and grounded specialized Agents.
- Kept Temporal Graph persistence out of Sprint 08C.3; the default Graph lane reports unavailable until Sprint 08D.1.
- Added real local Qwen Embedding and `qwen3:8b` acceptance plus 370-test regression coverage.

## v0.15.0-alpha.24

- Added a physically isolated External Knowledge SQLite database and FAISS namespace.
- Added scoped source CRUD, immutable revisions, deterministic chunks, optimistic concurrency, and startup index repair.
- Added traceable `EK:<source>:r<revision>:c<chunk>` citations with response-boundary normalization.
- Added opt-in P6 External Knowledge context for Novel Agent and Chat without contaminating novel Memory.
- Added real local Qwen Embedding/Qwen Agent acceptance for scope isolation, prompt-injection resistance, citations, and restart persistence.

## v0.15.0-alpha.23

- Added independent Session, Working, and Long-term lifecycle tiers without changing content-type taxonomy.
- Added stable memory revisions, append-only lifecycle events, adjacent promotion gates, TTL sweep, and session close.
- Kept Session memory out of FAISS while indexing Working and Long-term evidence with tier-aware retrieval/context.
- Migrated legacy memories to Long-term and preserved existing Memory/Agent API contracts.
- Fixed duplicate `MemoryExtractor` persistence and added real Qwen Embedding lifecycle acceptance coverage.

## v0.15.0-alpha.22

- Added persisted whole-novel orchestrations with frozen Chapter Plan revision order.
- Added one-chapter-at-a-time Workflow queueing, explicit reconciliation, and accepted-only continuity handoff.
- Preserved the Manuscript human gate: successful Workflow output is imported as a candidate but never auto-accepted.
- Added optimistic orchestration revisions, append-only events, pause/resume, retry, idempotent creation, and restart recovery.
- Added Orchestrator API/OpenAPI coverage plus real two-chapter external-worker `qwen3:8b` acceptance.

## v0.15.0-alpha.21

- Added stable Manuscript Chapter aggregates and append-only manuscript revisions.
- Added explicit import of successful quality-gated Workflow Runs as reviewed candidates.
- Added explicit, optimistic-concurrency Manuscript acceptance with transactional stale-source guards.
- Added accepted-only prior Manuscript continuity to bounded Chapter Workflow Grounding.
- Added Manuscript API, persistence, OpenAPI, restart, idempotency, and real `qwen3:8b` acceptance coverage.

## v0.15.0-alpha.20

- Bound every new Chapter Workflow execution to a fresh Chapter Plan revision.
- Added bounded Project/Bible/Plan/Arc/Chapter grounding for Chapter, Review, and Rewrite.
- Revalidated bindings during synchronous runs, resume, queue admission, and external Worker execution.
- Added safe Qwen Review retry behavior for truncated structured output.

## v0.15.0-alpha.19

- Added explicit legacy Story Bible character alignment to canonical entity IDs.
- Added transaction-safe ambiguity, duplicate binding, ID/name, and revision conflicts.
- Added canonical planning reference validation for Novel Plan, Story Arc, and Chapter Plan.
- Added bounded P0 Canon Context injection ahead of Memory/RAG evidence.
- Added Canon revision invalidation when canonical entities change.
- Revalidated all three Planner targets with real `qwen3:8b` and canonical IDs.

## v0.15.0-alpha.18

- Added the Sprint 08A.7 canonical Entity Registry with stable novel-scoped IDs.
- Added deterministic exact/normalized Alias Resolver results with explicit ambiguity candidates.
- Added entity revision conflicts, alias-index rebuilds, API routes, and restart persistence.
- Added the long-form consistency audit and phased P0/P1/P2 implementation route.

## v0.15.0-alpha.17

- Added explicit Planner candidate acceptance through `/planner/accept`.
- Added stale candidate source-revision conflicts and transaction-level source guards.
- Preserved candidate-only generation, fixed coordinates, stale gates, and no-Planner-table boundary.
- Added the canonical product and engineering Roadmap.
- Added the first explicit R7 post-acceptance action slice. Book Revision Branch assessments now expose a stable `assessment_digest`; `POST .../post-acceptance-assessment/actions` requires that digest and an idempotency key, revalidates current accepted state, and records every success/failure in an append-only action ledger. Supported actions are `refresh_book_review`, `retry_fact_projection`, `retry_story_state_projection`, `run_continuity_recheck`, and `replay_story_state`; only accepted revisions can reach projection/replay, stale assessments fail with 409, and no action accepts Manuscript or mutates planning authority. Added a branch-scoped read-only continuity report with a stable `report_digest` and frontend visibility for checked chapters, findings, and retry state.
- Added task-aware local Qwen routing: the 8B lane handles high-volume chapter drafts, information extraction, and memory updates; the configured strategic Q4 lane handles outlines, key reversals, chapter rewrites, and consistency checks. The default strategic tag is Ollama's `qwen3:14b-q4_K_M` (override with `QWEN_STRATEGIC_MODEL` for a custom 15B Q4 build), and every routed request records its role and resolved model without silently downgrading strategic work.
# Unreleased

- Sprint 10E 的 `-Isolated -PreflightOnly` 现在只读验证版本、兼容性、Compose 和生产数据库摘要，不创建隔离数据目录，也不尝试停止容器或移除镜像。
- 记录悬疑 naturalness v3 冻结样本的人工校准：作者确认复评报告六条 finding 全部有效。新增哈希绑定裁定证据，不改变历史正文、原始报告或评分。
- 强化 benchmark writer/rewrite/reviewer 的因果桥清单，覆盖地点跃迁、条件性怀疑、对话前提、证据推理、POV 边界和比喻连贯性；benchmark 专项回归 60/60。
- 将因果桥规则并入共享 `PROSE_NATURALNESS_CONTRACT`，正式章节生成、续写、改写、审核和 Prose Critic 与 benchmark 使用同一约束。
## 2026-12-06 — DeepSeek-only 策略不可关闭

- 将 `DEEPSEEK_ONLY` / `QWEN_CHAT_ENABLED` 配置约束为 `true` / `false` Literal；配置尝试打开其他文本模型会在启动配置校验时失败。
- 统一文本策略不再接受运行时 enabled override，`LLMManager` 移除了 DeepSeek-only 构造绕行参数；Qwen 文本请求在 Provider factory 执行前拒绝。Qwen embedding 检索通道不变。
- 改写 Qwen 路由与 reasoning 测试，不再模拟 Qwen 文本生成，只验证 legacy provider 在实例化前拒绝。验证：模型策略/Provider catalog/Qwen 拒绝专项 `25/25`，兼容拒绝专项 `13/13`；Backend full `1505 tests in 43.727s`、`OK (skipped=38)`；独立 `tests/llm/test_llm_core.py` `4 passed`。
