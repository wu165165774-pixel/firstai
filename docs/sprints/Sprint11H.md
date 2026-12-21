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
- DOCX/EPUB 最终 ZIP 字节在交付前新增只读、fail-closed 的标准库包预检：共同检查成员名唯一且规范、无路径逃逸/加密、压缩方法与 CRC；DOCX 检查必需 OPC part、`[Content_Types].xml`、package/document relationships 及正文中的 relationship ID；EPUB 检查首项未压缩 `mimetype`、OCF rootfile、EPUB 3 metadata/manifest/spine、唯一 nav/TOC、XHTML 本地引用和 publication resources 完整声明。失败只向 API 暴露通用完整性错误，不改变 Edition、数据库或归档字节。
- 新增只读 reader-compatibility CLI：先对给定 DOCX/EPUB 执行上述内建预检，再调用 EPUBCheck（warnings 也阻断）和使用独立临时 profile 的 LibreOffice headless DOCX -> PDF 打开/渲染 smoke；校验生成 PDF 的文件边界后立即清理临时目录。报告记录有界工具版本、返回码和去路径诊断，工具缺失为 `pending_external`/exit 2，`--require-external` 下为 `blocked`，实际工具失败始终阻断；输入包、Edition 和数据库均不修改。
- Edition 冻结请求新增文本出版元数据（作者、副标题、简介、出版社、语言、版权声明）；元数据随 Edition 持久化，并进入 ZIP `book.json`、DOCX core properties 和 EPUB package metadata，旧请求默认保持兼容。
- Edition 导出校验每章正文 hash、章节坐标唯一性和 chapter_count；相同 Edition 重复导出字节一致，并返回 Edition ID/编号响应头。
- 新冻结 Edition 会在既有 `review_json` 中保存隐藏全载荷 seal，无需新增表或 schema migration；ZIP、DOCX、EPUB 返回前统一校验 seal、正文 hash 和冻结 Book Review 章节坐标。旧 Edition 无 seal 时兼容回退，删除章节和损坏 JSON 均 fail closed，API 仅返回通用完整性错误。
- 新增 24 章、约 70 万字符的大型冻结载荷回归，交叉核对 ZIP raw hash、DOCX XML、EPUB XHTML、三格式章节数和重复导出确定性。
- 冻结副标题、作者、出版社、简介和版权声明现在生成确定性基础版式：阅读 Markdown 含标题/版权信息，DOCX 含标题页、版权页与分页，EPUB 含 title/copyright XHTML、目录项、manifest 和 spine 顺序；空元数据只保留标题页。
- Edition 冻结请求现在支持可选版式配置：A4/A5/Letter 页面尺寸、字体、字号、边距、装订线、行距、首行缩进、对齐、章节换页、章节从右页（奇数页）开始、左右页差异页眉、章节起始页隐藏页眉、可选目录页、书名页眉、书名页脚、页码、页码置于装订外侧、首页隐藏运行内容、起始页码和孤行寡行保护。原版式写入 `_edition_layout_v1` 并保持 v3 payload seal 的 9 字段历史规范化；原有运行页眉/页脚/页码写入 `_edition_layout_v2` 并使用 v4 seal；首页/起始页码写入 `_edition_layout_v3` 并使用 v5 seal；孤行寡行保护写入 `_edition_layout_v4` 并使用 v6 seal；右页章节写入 `_edition_layout_v5` 并使用 v7 seal；依赖右页章节的左右页差异页眉写入 `_edition_layout_v6` 并使用 v8 seal；非零装订线写入 `_edition_layout_v7` 并使用 v9 seal；外侧页码写入 `_edition_layout_v8` 并使用 v10 seal；依赖右页章节和已启用页眉的章节起始页隐藏页眉写入 `_edition_layout_v9` 并使用 v11 seal。历史 v3-v10 始终按原 9/12/14/15/16/17/18/19 字段规范化，避免新增默认字段破坏旧 Edition 摘要与导出字节。DOCX 对章节正文写入 `w:widowControl`、对章节标题写入 `w:keepNext`，用原生 `oddPage` section 强制各章从奇数页开始，用 `w:evenAndOddHeaders` 实现左右页差异页眉或页脚，将外侧页码分别放在奇数/右页右侧和偶数/左页左侧，并用 `w:mirrorMargins` 与 section `w:gutter` 把装订空间放到内侧页边；章节首页另以 `w:titlePg` 和共享空白 first-header 抑制页眉，同时显式复用 default first-footer 保留页脚/页码。EPUB 保留完整冻结版式元数据，并只输出 EPUBCheck 可接受的可重排样式：页面尺寸/边距、非对称装订内侧边距、章节级 `widows`/`orphans`、标题避分页和 `break-before:right`；运行页眉/页脚/页码及其首页抑制不输出为兼容性不稳定的 CSS Paged Media margin box。Microsoft Word 人工打开/显示 smoke 已完成；复杂出版模板与实体阅读设备验证已按 2026-09-02 产品决策移出范围，不再作为 Sprint 或发布验收项。
- Edition 冻结请求可选接收 PNG/JPEG 封面，严格 base64 解码后最大 5 MB；公开读模型只暴露 media type、extension、byte length、content hash 和 alt text，原始 bytes 只保存在冻结 payload，不进入 API。
- Nginx `/api/` 显式设置 8 MB 请求体上限，覆盖 5 MB 封面的 base64 与 JSON 开销，同时保持后端 5 MB 解码后硬门。
- 含封面的 Edition 使用 v2 全载荷 seal；加载和导出统一核验扩展名、媒体类型、文件边界、长度、hash、bytes 与 seal。ZIP 写入 `assets/cover.*` 并在阅读 Markdown 引用，DOCX 使用 DrawingML image relationship，EPUB 写入 cover-image manifest/property 与标题页；损坏 bytes 或缺失 seal 均 fail closed。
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
- Schema v7 新增 `book_revision_action_authorizations` 专用授权 scope：授权绑定 novel/branch、当前 assessment digest、当前 plan digest、有序动作白名单、revision 与带时区 expiry（最长 24 小时），支持幂等创建、列表/详情、乐观撤销和授权批量执行。执行开始及每个步骤前复核授权，batch ledger 保存授权 ID/revision；过期、撤销、scope/revision 漂移均 fail closed，且授权固定不包含 Manuscript acceptance。前端保留手动确认，并新增一小时授权执行、授权历史与撤销入口。
- Schema v8 新增 `book_revision_action_coordinators`：启动时冻结专用授权、assessment/plan digest、accepted-source 指纹、动作白名单和最大尝试次数；跨请求 `/coordinators` 与 `/advance` 状态持久化 revision、attempt、lease、逐步 checkpoint 和 blocker，每次最多推进一个动作。浏览器关闭/HTTP 中断后可从最新状态恢复；长耗时嵌套动作由有界异步心跳续租，心跳丢失会在最终 compare-and-swap 处 fail closed；授权撤销/过期、来源/范围漂移、并发 lease 和乐观 revision 冲突均 fail closed。新增 opt-in `book-revision-worker` Compose profile，按 `updated_at + coordinator_id` keyset cursor 公平分页扫描已授权协调器，单轮最多扫描 5000 条，每轮每个协调器最多推进一步，活动 waiting/running lease 跳过、过期 lease 走现有恢复门禁，并在 novels schema 未 current 时不初始化 branch storage。协调器不 enqueue、import 或 accept Manuscript；前端工作台可启动协调器并显式“继续一步”。
- 独立 Worker 仅在显式完成 Schema migration 后启用：`docker-compose --profile book-revision -f docker-compose.yml -f docker-compose.worker.yml up -d book-revision-worker`。默认 Compose 不启动该 profile，避免未迁移的实际 `data/novels.db` 被读取初始化。多节点部署可为每个 Worker 设置唯一 `NOVELFORGE_BOOK_REVISION_COORDINATOR_WORKER_ID`（例如 `region-a/revision-01`）；该身份只用于内部可观测性和幂等键/lease token，SQLite compare-and-swap 仍是唯一抢占门。
- Worker 使用的 `(updated_at, coordinator_id)` keyset 索引已纳入 schema v8 显式 migration 和 required-index verification，缺失时 schema verify fail closed，不再依赖运行期 storage 初始化补建。
- 新增共享 SQLite 的四路独立进程抢占与重启接管回归：同一 revision 只有一个进程获得 lease，原进程退出后替代进程只能在租约过期后接管，并保持同一 action attempt/checkpoint。
- 新增 64 行共享 backlog 的跨进程压力回归：四个进程同时遍历同一批协调器时每行恰好一个赢家；整批 lease 过期后由三个替代进程再次竞争，每行 revision 从 2 推进到 3，已有 action attempt 不重复递增。该新增用例已由 Worker 容器专项覆盖。
- 新增隔离多容器 drill Compose 与 PowerShell 编排：drill service 只挂载唯一命名卷 `/app/drill-data`，所有 authority 和 FAISS 路径均被重定向，不读取或写入实际 `./data`。脚本启动 4 个首轮容器共同竞争 64 行，验证 1 个提前替代容器在活动 lease 下零接管；首轮容器退出且租约过期后，再由 3 个替代容器整批竞争并核对 revision 3/action attempt 1。脚本不启停现有服务，finally 仅清理精确命名的本次容器和卷。

## 验证

- `test_book_review.py`: checkpoint/断点续跑、action plan、显式批量执行、专用授权生命周期、协调器重试与租约心跳用例通过，32/32
- `test_book_revision_worker.py`: 独立 Worker 禁用边界、冲突隔离、租约跳过、真实 SQLite keyset cursor、503 条 active waiting 跨页不挤占 ready 调度、超过 5000 条 backlog 时的单轮扫描上限、Worker identity 和双节点抢占回归通过，10/10
- `test_schema_migrations.py`: 11/11
- `test_release_engineering.py`: 15/15
- `test_book_edition.py`: 15/15
- Backend full regression: 779/779 (304.046s)
- Frontend tests: 76/76
- `python -m compileall -q backend`: passed
- `docker-compose config --quiet`: passed
- `docker-compose -f docker-compose.yml -f docker-compose.worker.yml config --quiet`: passed
- `npm run verify:bundle`: passed, 810053 bytes
- `git diff --check`: exit 0
- Worker identity / two-node lease contention regression: passed

当前工作区增量验证（2026-08-31）：

- 本机真实 SQLite 并发/过期接管与 v8 keyset 索引专项：passed
- Book Revision Worker 容器专项：11/11 passed
- Schema migration 容器专项：运行 12 项，修正前只有新增错误文本断言失败；migration/index 行为本身通过
- Backend full regression：运行 784 项，修正前只有同一新增断言失败
- 新增断言已改为分别检查 `status.detail=missing_index:...` 与 `verify()` 的公开 `schema_incomplete`；本机完整 novels v8 migration/status/verify 隔离路径：passed
- 修正后作者实际重跑 Backend full regression：784/784 passed（305.709s）
- 此后新增 64 行 backlog 跨进程/整批重启接管用例；Book Revision Worker 容器专项 12/12 passed（14.493s），Backend full regression 785/785 passed（304.954s），Python `py_compile` 与 `git diff --check` 已通过
- Frontend tests: 76/76 passed
- `npm run verify:bundle`: passed, 810053 bytes
- `python -m compileall -q backend`: exit 0（无权限历史临时目录仅输出 `Can't list`）
- 两套 `docker-compose ... config --quiet`: passed
- `git diff --check`: exit 0
- 本轮前段沙箱访问 Docker Desktop named pipe 曾被拒绝；Worker 12/12 与 Backend full 785/785 由作者实际执行，后续权限恢复后已由当前会话直接完成 Edition 专项、相邻导出回归、Compose production build 和 Backend full 790/790
- 多容器 probe 的 Python `py_compile`、PowerShell AST parse 和隔离 Compose merge config：passed
- 真实多容器共享卷 drill：`BOOK_REVISION_MULTICONTAINER_DRILL=OK`，64 coordinators / 4 first-wave containers / 3 restart containers
- 新增 Probe 契约单测：2/2 passed（1.483s）
- Backend full regression：787/787 passed（312.588s）
- Book Edition 容器专项：18/18 passed（15.196s）
- Novel Export 容器专项：7/7 passed（5.801s）
- Frontend tests：76/76 passed；Compose frontend production build：passed（JS 297.15 kB / CSS 57.82 kB）
- 新增 v4 running-matter 后 Backend full regression：788/788 passed（322.593s）
- 新增 v5 高级分页后 Backend full regression：789/789 passed（327.983s）
- 新增 v6 孤行寡行保护后 Backend full regression：790/790 passed（303.652s）
- 新增 v7 章节右页起始后：Book Edition 19/19 passed（17.186s），Novel Export 7/7 passed（5.735s），Frontend 76/76 passed，Backend full regression 791/791 passed（334.288s），三套 Compose config passed
- 本轮 production build 未记 PASS：Docker Build/Buildx 被 Windows named-pipe/lock 权限拒绝，宿主 Vite 启动 esbuild 时 `spawn EPERM`；上一轮 v6 容器生产构建证据保留但不替代 v7 构建
- 新增 v8 左右页差异页眉后：Book Edition 20/20 passed（16.983s），Novel Export 7/7 passed（5.755s），Frontend 76/76 passed，Backend full regression 792/792 passed（292.223s），三套 Compose config passed，bundle verification passed（816896 bytes），Compose frontend production build passed（JS 297.83 kB / CSS 57.82 kB）
- 新增 v9 镜像装订线后：Book Edition 21/21 passed（18.098s），Novel Export 7/7 passed（5.692s），Frontend 76/76 passed，Backend full regression 793/793 passed（337.547s），三套 Compose config passed，bundle verification passed（817870 bytes），Compose frontend production build passed（JS 298.07 kB / CSS 57.82 kB）
- 新增 v10 装订外侧页码后：Book Edition 22/22 passed（12.688s），Novel Export 7/7 passed（1.615s），Frontend 76/76 passed，Backend full regression 794/794 passed（318.112s），三套 Compose config passed，Python compileall passed，bundle verification passed（818860 bytes），Compose frontend production build passed（JS 298.42 kB / CSS 57.82 kB）
- 新增 v11 章节起始页隐藏页眉后：Book Edition 23/23 passed（20.656s），Novel Export 7/7 passed（5.696s），Frontend 76/76 passed，Backend full regression 795/795 passed（337.645s），三套 Compose config passed，Python compileall passed，bundle verification passed（820232 bytes），Compose frontend production build passed（JS 298.97 kB / CSS 57.82 kB）
- 新增最终 reader-package 结构预检后：Book Edition + Novel Export 31/31 passed（24.679s），Backend full regression 796/796 passed（334.789s），Frontend 76/76 passed，三套 Compose config、Python compileall、bundle verification（820232 bytes）和 Compose frontend production build 均通过；缺失 DOCX styles、缺失 EPUB manifest resource、压缩 EPUB `mimetype` 的篡改回归均 fail closed。
- 新增外部 reader-compatibility 探针后：探针专项 5/5 passed（4.152s），Book Edition 24/24（21.056s），Novel Export 7/7（5.830s），Backend full regression 801/801 passed（338.677s）；Frontend 76/76、bundle verification（820232 bytes）、三套 Compose config、Python compileall 和 Compose frontend production build 均通过。测试覆盖工具缺失不误报、required 缺失阻断、内建预检先于子进程、两工具成功审计、外部失败和有界/去路径诊断。该阶段工具尚未安装，因此当时未把 mock 契约测试冒充真实兼容认证；后续真实工具结果见下一项。
- 2026-09-01 安装真实工具后，以两章 v11 高级版式样书执行验收：首次 EPUBCheck 5.3.0 暴露嵌套分页 margin-box CSS 错误；移除 EPUB 中不具备稳定阅读器支持的运行页眉/页脚/页码规则后，Book Edition 专项 24/24 passed（19.640s），内建 DOCX/EPUB 预检通过，EPUBCheck 5.3.0 为 0 fatal / 0 error / 0 warning，LibreOffice 26.8.0.3 成功将 DOCX 转换为 75,724-byte PDF，且 `%PDF-` 头和 `%%EOF` 尾均通过。该阶段证据本身不等同于 Microsoft Word 或实体阅读设备认证；Word 实机结果见下项。
- EPUB 兼容修复后的完整验收：Reader compatibility 5/5（1.147s）、Novel Export 7/7（1.779s）、Backend full 801/801（325.804s）、Frontend 76/76、bundle verification 820232 bytes、Python compileall、三套 Compose config 和无缓存 Compose frontend production build（JS 298.97 kB / CSS 57.82 kB）均已实际通过；宿主 Vite 仍因本机 esbuild `spawn EPERM` 失败，不替代容器构建结果。
- 2026-09-02 使用生产导出路径重新生成两章 v11 高级版式 DOCX 样书，并在真实 Microsoft Word 桌面应用中执行人工 smoke：Word 成功打开且未提示“无法读取内容”或修复文档，人工确认封面、目录和两章正文显示正常。自动化进程与交互式 Office 位于不同桌面/COM 会话，未取得 Word 版本、分页统计或 Word PDF 导出，因此不宣称这些指标。

验收入口（在 Backend 工作目录运行）：

```powershell
python -m app.novel_exports.reader_compatibility `
  --docx <frozen-edition.docx> `
  --epub <frozen-edition.epub> `
  --require-external
```

EPUBCheck 可由 PATH 中的 `epubcheck` 提供，也可传 `--epubcheck-jar <path>`（配合 PATH 中或 `--java` 指定的 Java）；LibreOffice 可由 PATH 中的 `soffice` / `libreoffice` 或 `--libreoffice <path>` 提供。只有两项外部验证都实际执行并通过时 CLI 才返回 exit 0 和 `decision=pass`。

## 未完成

- 当前 Edition-bound ZIP/DOCX/EPUB、冻结版式、内建结构预检、真实 EPUBCheck/LibreOffice 自动验收及 Microsoft Word 人工实机 smoke 已满足本 Sprint 的成书导出范围。复杂出版模板与实体阅读设备 smoke 已按产品决策取消，不是未完成项，也不记为已验证能力。
- accepted 后受影响章节的自动复查、事实重投影和 Story State replay 编排仍待补；当前修订任务已能安全进入既有 Workflow，但仍必须显式 Manuscript import 和人工/授权 accept。
- 多章动作已有跨请求逐章 checkpoint、显式 retry 断点续跑、checkpoint 租约续期和超时接管；协调器单步长耗时动作已有请求内持久化 lease heartbeat，独立 worker 已使用 `updated_at + coordinator_id` keyset cursor 跨页调度，单轮 5000 条上限、503 条 active waiting、64 行跨进程整批恢复和隔离多容器共享卷接管均已验证。
- 当前已提供显式计划确认的有限批量执行、绑定 branch/assessment/plan/actions/expiry 的专用授权 scope，以及 schema v8 跨请求单步协调器；现有章节 Orchestrator 授权仍只覆盖绑定 Chapter Workflow 的候选自动接受，不能用于书级投影/replay。后续补跨节点批量恢复和更大规模压力验证。
- Worker 已具备节点身份、双节点抢占可观测性和独立进程共享 SQLite/过期接管回归；64 行 backlog 整批重启用例、隔离真实多容器共享挂载/替代容器接管 drill、Probe 契约单测和 787 项 full regression 均已通过。本纵切恢复压力门禁已收口。
