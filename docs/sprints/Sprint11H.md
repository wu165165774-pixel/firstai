# Sprint 11H — R7 Book Edition 冻结与书级修订分支首个纵切

## 目标

在只读 Book Review 之后建立可审计、追加式的成书版本冻结边界。Edition 不是新的规划来源，也不接受候选正文；它只允许从通过 Book Review 的 accepted Manuscript 快照创建。

## 已完成

- 新增 `book_editions` 持久化表和 `BookEditionStorage`。
- 新增 `POST /api/v1/novels/{novel_id}/editions` 创建冻结版本。
- 新增 `GET /api/v1/novels/{novel_id}/editions` 列表和详情读取接口。
- 创建前重新运行书级审核，并要求请求中的 `snapshot_token` 精确匹配当前报告。
- 仅 `Book Review.status == pass` 且章节全部为 accepted 时允许冻结。
- Edition 快照保存 Project、Story Bible、Novel Plan、Story Arc、Chapter Plan 和 accepted Manuscript 的 revision/source 信息、正文及正文 hash。
- 冻结写入使用 SQLite `BEGIN IMMEDIATE` 和 Project revision 二次校验，防止审核完成到写入之间的竞态。
- 同一 `(novel_id, snapshot_token)` 重复请求幂等返回原 Edition；同快照不同标题返回冲突。
- 不修改 Canon、Memory、Temporal Graph、Story State、Manuscript 或任何候选规划。
- 前端新增“成书版本”入口，展示审核摘要、finding、snapshot token 摘要和已冻结 Edition，并提供通过门禁后的冻结动作。
- 新增 `GET /api/v1/novels/{novel_id}/editions/{edition_id}/export`，导出只读取冻结 Edition，不重新读取当前规划或 Manuscript；ZIP 内含 Edition 元数据、冻结 revision 引用、章节阅读 Markdown、逐章原始正文 `.txt`、逐成员 manifest 和 Edition snapshot token。
- 新增 Edition-bound `.../export/docx` 与 `.../export/epub`；两者使用 Python 标准库生成确定性包，携带 Edition manifest、章节坐标和 accepted 正文，EPUB 的 `mimetype` 未压缩且位于首项。
- Edition 冻结请求新增文本出版元数据（作者、副标题、简介、出版社、语言、版权声明）；元数据随 Edition 持久化，并进入 ZIP `book.json`、DOCX core properties 和 EPUB package metadata，旧请求默认保持兼容。
- Edition 导出校验每章正文 hash、章节坐标唯一性和 chapter_count；相同 Edition 重复导出字节一致，并返回 Edition ID/编号响应头。
- 新冻结 Edition 会在既有 `review_json` 中保存隐藏全载荷 seal，无需新增表或 schema migration；ZIP、DOCX、EPUB 返回前统一校验 seal、正文 hash 和冻结 Book Review 章节坐标。旧 Edition 无 seal 时兼容回退，删除章节和损坏 JSON 均 fail closed，API 仅返回通用完整性错误。
- 新增 24 章、约 70 万字符的大型冻结载荷回归，交叉核对 ZIP raw hash、DOCX XML、EPUB XHTML、三格式章节数和重复导出确定性。
- 冻结副标题、作者、出版社、简介和版权声明现在生成确定性基础版式：阅读 Markdown 含标题/版权信息，DOCX 含标题页、版权页与分页，EPUB 含 title/copyright XHTML、目录项、manifest 和 spine 顺序；空元数据只保留标题页。
- Book Review finding 现在具有绑定 `snapshot_token + code + path + evidence_digest` 的稳定 `finding_id`；人工处理状态独立记录为 `open` / `acknowledged` / `resolved` / `wont_fix`，每次变更使用 handling revision 乐观并发并追加事件审计。
- Book Review 读取会叠加当前快照的人工处理状态，同时保留旧快照 finding 为 `stale`；处理状态不会修改机器 finding、不会降低 Book Review status，也不能绕过 Edition 冻结门禁。
- 新增 finding 列表与 PATCH 处理 API，前端书级审核卡片可直接更新处理状态；快照变化后旧记录自动显示为 stale，必须重新生成审核确认。
- 新增 candidate-only、append-only `BookRevisionBranch`：分支冻结当前 Book Review snapshot、Project revision、accepted Manuscript revision/hash、Story Bible/Novel Plan/Story Arc/Chapter Plan 来源 revisions 和选定 findings。
- 分支创建使用 snapshot token 与 Project revision 双重门禁，并支持同输入幂等返回、冲突检测、列表/详情读取；不会直接修改正文、Canon、Memory、Temporal Graph、Story State 或 Manuscript。
- 影响分析确定性输出直接章节、下游章节、受影响 Arc、连续性复查范围、事实投影复查范围、Story State replay 起点、planning refresh 标志和全书复查要求；前端支持选择 finding 并创建分支、展示影响摘要。
- 执行计划改为按需读取：工作区刷新不再为所有历史分支发起 N+1 请求，作者展开分支时才读取并缓存最新门禁，失败可单分支重试。
- 新增 ready 修订任务入队接口：`POST /api/v1/novels/{novel_id}/book-review/revision-branches/{branch_id}/tasks/{task_id}/enqueue` 复用现有异步 Workflow 队列、幂等键和优先级；入队只创建 Workflow candidate，不写正文或权威状态。
- 修订 Workflow Grounding 携带冻结 accepted Manuscript 全文作为唯一修订基线，并校验真实 branch/task、规划 revisions 与 accepted hash；Manuscript import 前再次执行同一来源门禁。
- Workflow 列表只读摘要新增受限的 `generation_target`、修订分支 ID 和任务 ID，不暴露完整 request metadata 或冻结来源 hash；前端据此关联每个修订任务的最新运行。
- 入队后修订分支保持展开并刷新 Workflow 状态；任务可显示排队、运行、可恢复、失败和可导入正文，并复用现有显式 Manuscript import。工作区整体刷新时会为当前展开分支重新读取来源门禁，不恢复全量 N+1。
- 接受后多章事实投影、Story State 投影与 replay 动作现在按章节捕获成功、失败和阻断状态；单章异常不会丢弃已完成章节的结果，动作最终仍以 blocker fail-closed，并在审计历史中保留可恢复的逐章摘要。
- 接受后动作新增跨请求 checkpoint：请求开始先追加 `processing` action ledger，每章完成后更新同一 attempt 的逐章状态；新 retry attempt 会继承最近同 digest/action checkpoint，只重做失败、阻断或未记录章节，已完成、no-change、not-required 章节不重复执行。
- 前端首个 attempt 继续使用稳定幂等键；失败或中断后按已有审计记录确定性分配 `retry:N`，同一 retry 请求仍幂等，原失败记录不覆盖、不删除。
- checkpoint 另保存不出现在 API 的 accepted-source 指纹；Book Review 因投影状态变化而生成新 digest 时仍可安全续跑，若章节 ID、accepted revision 或正文 hash 改变则不会继承旧进度。
- 同一分支/动作的 processing attempt 现在持有 15 分钟租约；活动租约会让新的 retry 请求复用处理中证据，过期租约会追加 `action_lease_expired` blocker 后再从 checkpoint 接管，避免并发投影。
- 单动作逐章 checkpoint 与批量步骤 checkpoint 现在都会刷新隐藏租约心跳；租约检查优先使用最近心跳，旧 ledger 没有心跳时兼容回退到 `created_at`，内部字段不会暴露到 API `result`，且无需 schema migration。
- 新增只读 `.../post-acceptance-assessment/action-plan`：按事实投影、Story State 投影、连续性复查、Story State 重放、刷新审核的依赖顺序展示章节范围、历史 attempt 和阻断状态；计划本身 candidate-only，不 enqueue、不投影、不重放、不接受。
- 新增显式、有限范围的 `.../post-acceptance-assessment/action-plan/execute`：请求必须同时绑定当前 assessment digest、只读 plan digest、按计划排序的动作白名单和 `confirm_plan=true`。每一步都会重新读取计划并调用既有单动作 digest/来源/租约/checkpoint 门禁；失败或处理中立即停止，已完成步骤和嵌套 action ledger 均保留，绝不自动接受 Manuscript。该确认不是 Orchestrator 的生产授权替代品。

## 验证

- `test_book_review.py`: checkpoint/断点续跑、action plan 与显式批量执行用例通过，25/25
- `test_schema_migrations.py`: 11/11
- `test_release_engineering.py`: 15/15
- `test_book_edition.py`: 12/12
- Backend full regression: 762/762 (284.472s)
- Frontend tests: 70/70
- `python -m compileall -q backend`: passed
- `docker-compose config --quiet`: passed
- `docker-compose -f docker-compose.yml -f docker-compose.worker.yml config --quiet`: passed
- `npm run verify:bundle`: passed, 766997 bytes
- `git diff --check`: exit 0

## 未完成

- 当前已提供 Edition-bound ZIP、DOCX、EPUB、Markdown、raw hash manifest、文本出版元数据、基础标题页/版权页、全载荷 seal、旧 Edition 兼容对账和大型/损坏载荷回归；封面二进制和可配置高级版式仍待补。
- 封面二进制、可配置高级版式，以及 accepted 后受影响章节的自动复查、事实重投影和 Story State replay 编排仍待补；当前修订任务已能安全进入既有 Workflow，但仍必须显式 Manuscript import 和人工/授权 accept。
- 多章动作已有跨请求逐章 checkpoint、显式 retry 断点续跑、checkpoint 租约续期和超时接管；自动编排、单个长耗时步骤的独立 worker 心跳和更大规模恢复压测仍待补。
- 当前已提供显式计划确认的有限批量执行；现有 Orchestrator 授权只覆盖绑定章节 Workflow 的候选自动接受，不能直接授权书级投影/replay。后续需先定义绑定 branch、plan digest 和动作白名单的专用授权 scope，再接入自动编排，并补跨请求批量恢复和压力验证。
