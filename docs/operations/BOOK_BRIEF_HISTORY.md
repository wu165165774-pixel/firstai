# Book Brief 独立版本历史（schema v9）

## 版本含义

当前 `GET/PATCH /api/v1/novels/{novel_id}/book-brief` 仍兼容原有 Project 投影与 `expected_project_revision` 并发门；冻结 Blueprint 的 BookBrief 格式、digest 不变。没有给旧冻结对象补写新字段。

`book_brief_revisions` 保存独立递增的 Brief revision、首次来源 Project revision、内容 SHA-256、完整快照及快照 SHA-256。13 个作者字段（标题、类型、前提、语言、总字数、风格、约束、读者、基调、POV、章字数、结局限制、附加要求）变化才追加 Brief 版本；时间戳和 Project revision 不参与内容哈希。内容改回旧值仍追加一个新版本，不复用历史版本。

`book_brief_project_sources` 不可变记录每次 Project revision 对应的 Brief revision。只改状态或无关 metadata 会增加 Project revision，但不增加 Brief 内容版本。快照中的 `project_revision` 是该内容首次记录时的来源；查询后来 Project revision 的来源请使用 sources 端点，不能据快照猜测。

直接 PATCH Project 和 typed Brief PATCH 均在原有 `BEGIN IMMEDIATE` 事务内原子记录历史与来源；冲突或历史写入失败时全部回滚。SQL UPDATE/DELETE 受四个不可变触发器保护（显式删除整个 Project 时允许生命周期级联）。来源追踪只改变作者意图记录，不自动修改或接受 Bible、Plan、Arc、Chapter Plan、正文或 Edition。

## 只读 API 与界面

- `GET .../book-brief/revisions?limit=20&offset=0`：按 Brief revision 倒序分页；limit 1–100。
- `GET .../book-brief/revisions/{revision}`：完整不可变快照。
- `GET .../book-brief/sources/{project_revision}`：准确来源对应关系。

返回标准 `data` envelope。不存在为 404；缺少显式迁移、不可变触发器或快照完整性校验失败为 409。历史读取不回填、不重建、不写数据库。没有历史覆盖或一键恢复接口。

工作台“创作总览 → 创作意图版本”可查看当前对应关系、分页历史和只读快照。切换项目或关闭面板会使旧请求失效，迟到响应不得显示成当前项目历史。

## 旧库迁移边界

先按 [备份恢复说明](BACKUP_RESTORE.md) 停止所有写入者、备份并显式运行 schema upgrade。不得为了启动而删除旧库、ledger 或 SQLite journal。仅 Storage 初始化不会为既有数据库偷偷迁移 Brief 历史；迁移前读取当前投影仍兼容，新增/修改 Project 会明确返回 409。

v9 迁移只把当前可证实的 Project 记录为 Brief r1，`origin=legacy_baseline`，映射到当前 Project revision。过去无记录的 Project revision 返回 404，不能凭空补造历史。DDL、baseline、ledger v9 在同一迁移事务内；重复迁移不新增历史。schema 契约要求两张表、两个索引、四个不可变触发器。

v8 演练不证明 v9；发布门仍必须核验当前 schema 的迁移证据。降级不能通过修改 `user_version` 或删表完成，必须恢复迁移前的备份到新目录。

## 隔离演练

命令 `python -m scripts.run_brief_history_migration_drill --source-root <绝对隔离源路径> --output <全新独立证据路径> --confirm-isolated-source` 只支持完整 v8 隔离源；应在断网容器中只读挂载源，单独可写挂载证据目录。不要指向生产。源有 SQLite sidecar、已含 Brief 历史或目标已存在时拒绝。

演练创建迁移前备份 → 恢复到新副本 → v9 迁移/幂等/既有行保留/基线校验 → 新版备份与另目录恢复 → 原 v8 备份回滚/逐文件哈希验证。它不启动文本模型、不修改源、不接受小说、不部署生产，也不构成最终发布验收。

候选库不是默认文件名时，必须显式传 `--blueprint-db <隔离源内的绝对文件路径>`，例如时间戳候选库；脚本不猜测最新文件。备份恢复后统一为 `blueprint_runs.db`。越界或指向正式权威库的候选库路径会被拒绝。

2026-12-12 实跑证据：`data/roadmap21_brief_history_v9_20261212/drill01/`。81 个项目基线、10 个源文件 hash 不变，v9 历史恢复一致、覆盖恢复被拒、v8 回滚 hash 一致。没有据此把历史 Qwen 内容当作当前 DeepSeek 文学质量证据；本演练只验 schema 与数据恢复。

## 恢复后的实际启动与 HTTP 验证

命令 `python -m scripts.run_restored_brief_runtime_drill --backup-dir <绝对隔离备份路径> --output <全新独立证据路径> --confirm-isolated-backup` 要求已经过校验的 v9 备份，且包含 frozen Blueprint 候选库。仍应断网运行、源备份只读挂载、证据目录单独可写；不发布容器端口。

它先恢复到新目录，再用 loopback 随机端口启动临时 Uvicorn：校验 health、DeepSeek-only catalog；逐项目用 HTTP 比较当前 Brief 内容 hash、历史快照与来源映射；逐 Blueprint 对照原 frozen Brief 的完整 JSON 字段和值、上游 revision、run/candidate/compilation revision 及接受检查点。OpenAI 兼容传输若承载 DeepSeek 模型仍按现有策略允许，不能把传输协议误当写作模型。子进程 DeepSeek key 固定为离线占位，无关 API key 清空，只读 GET，不探测外部模型。

正常与失败路径均停止临时服务；检查前后小说/蓝图表行摘要一致、源备份全部文件 hash 不变。它不启动 Worker，不接受或生成小说，也不证明最终发布完成。

实跑证据：

- `data/roadmap21_brief_history_v9_20261212/runtime01/`：81项目、1个历史蓝图，实际启动与HTTP检查通过。
- `data/roadmap21_brief_history_fantasy_v9_20261212/drill01/`：当前DeepSeek源的1项目/10文件v8→v9迁移、恢复、回滚通过；原时间戳候选库被显式包含。
- `data/roadmap21_brief_history_fantasy_v9_20261212/runtime02/`：强化内容hash/来源一致性检查后，当前DeepSeek候选实际启动通过；run88/candidate3/compilation2、is_stale=false，frozen Brief原样。runtime01是该样本的初步检查，保留不覆盖。

所有结果均 `production_written=false`、`text_model_calls=0`、`release_acceptance=false`；临时服务已停止。当前小说候选仍是review_required，不能用这些工程检查替代成书或质量接受。
