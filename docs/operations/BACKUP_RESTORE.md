# NovelForge 离线备份与恢复

## 适用范围

Sprint 09C.1 的备份工具覆盖当前全部生产权威数据与派生向量索引：

- `novels.db`
- `workflow_runs.db`
- `memory.db`
- `external_knowledge.db`
- `temporal_graph.db`
- 存在时包含 `blueprint_runs.db`：蓝图候选、生成事件、不可变候选版本与接受检查点；它不是正式规划权威库，但恢复时应保留。
- `vector_db/memory.index` 与 `memory_ids.json`
- `vector_db/external_knowledge.index` 与 `external_knowledge_ids.json`

`novelforge.db` 是无运行时代码引用的历史文件，不属于当前权威集合。SQLite 是业务事实来源；FAISS 成对缺失时允许恢复后重建，单边缺失则拒绝创建备份。

使用自定义 `NOVELFORGE_BLUEPRINT_DB_PATH` 时，创建命令须显式加 `--blueprint-db <实际候选库路径>`。路径必须位于本次 `--data-root` 内，可写相对路径；备份和恢复统一命名为 `blueprint_runs.db`，恢复后的服务配置应指向该文件。显式指定的候选库缺失、越界、为符号链接或误指正式权威库时拒绝备份。历史备份没有候选库仍可校验与恢复，但不能据此声称候选任务可恢复。

## 一致性边界

schema v9 的 Book Brief 不可变修订与 Project 来源映射包含在 `novels.db` 内，随现有备份恢复；没有新增独立数据库。旧库必须显式离线迁移，只建立当前可证实的 baseline。版本语义与隔离演练见 [Book Brief 历史](BOOK_BRIEF_HISTORY.md)。

当前 SQLite 数据库没有共享事务锁，一致快照只能在全部写入者停写后创建。命令行参数 `--confirm-offline` 只表示操作员已确认。两个维护脚本共用 `scripts/sprint09c_writer_window.ps1`，会检查当前 Compose 项目中的 Backend、工作流、编排与全书修订服务。其他项目、独立命令及蓝图生成任务须另外停写。Frontend 与 Ollama 可以保持运行。

工具会对每个 SQLite 使用 SQLite Backup API，执行 `PRAGMA integrity_check`，并记录 schema 元数据；FAISS 会被实际加载，校验维度、向量数量和 ID 映射数量。Manifest 记录文件大小与 SHA-256，但不包含业务内容、源绝对路径或密钥。

## 创建备份

在已获授权的维护窗口，保持 Backend 运行到脚本接管。脚本读取该容器配置的候选库路径，自定义路径会显式传给备份工具。然后脚本停写、创建备份、恢复原有服务、复核备份并执行恢复预演、隔离恢复和健康检查。

```powershell
& .\scripts\sprint09c1_restore_drill.ps1
```

以下分步命令用于需要手工控制维护窗口的场景。

在仓库根目录的 PowerShell 中执行。请为每次演练使用新的 `$backupId`：

```powershell
$backupId = "manual-$(Get-Date -Format 'yyyyMMddTHHmmss')"

. .\scripts\sprint09c_writer_window.ps1
$window = Get-NovelForgeWriterWindow
try {
  Stop-NovelForgeWriters $window
  New-NovelForgeOfflineBackup $window $backupId
}
finally {
  Start-NovelForgeBackend $window
  Start-NovelForgeWorkers $window
}
```

成功输出应包含 `"result": "ok"`、`"consistency_mode": "offline_required"` 和校验文件数。备份保存在 `data/backups/<backup-id>`。

## 校验与恢复演练

校验备份：

```powershell
docker-compose exec -T backend `
  python -m app.backup.cli verify "/app/data/backups/$backupId"
```

恢复默认只做 dry-run，不写文件：

```powershell
docker-compose exec -T backend `
  python -m app.backup.cli restore "/app/data/backups/$backupId" `
    --target-root "/app/data/restore-drills/$backupId"
```

确认 dry-run 输出 `"dry_run": true` 后，恢复到一个不存在的新目录：

```powershell
docker-compose exec -T backend `
  python -m app.backup.cli restore "/app/data/backups/$backupId" `
    --target-root "/app/data/restore-drills/$backupId" `
    --execute
```

恢复工具不会覆盖现有目录，也不支持原地覆盖生产 `data`。正式灾难恢复应先恢复到新目录、完成校验，再通过受控部署切换数据目录。

## 单库 rollback-journal 恢复

当服务日志显示 SQLite hot rollback journal 导致只读启动预检失败时，不要删除 `*-journal`。仅在确认 Backend、Worker 和其他数据库写入者全部停止后，才考虑以下定向维护命令。它只支持 `AUTHORITIES` 白名单中的一个数据库；必须同时显式确认离线和允许 SQLite 回滚未提交事务。命令先在新建、不可覆盖的目录中逐字节备份数据库与 journal、核对两者 SHA-256，再由 SQLite 正常打开原库触发恢复，随后验证 `integrity_check`、`foreign_key_check`、schema version，并重跑启动阶段所用的只读 `user_version` 检查。原始 pair 保留在备份目录，Manifest 记录恢复和验证结果。

```powershell
$recoveryId = "workflow-journal-$(Get-Date -Format 'yyyyMMddTHHmmss')"
docker-compose -f .\docker-compose.yml -f .\docker-compose.worker.yml stop worker
docker-compose stop backend
docker-compose run --no-deps --rm backend `
  python -m app.schema_migrations.cli recover-rollback-journal `
    --data-root /app/data `
    --database workflow_runs.db `
    --backup-dir "/app/data/backups/$recoveryId" `
    --confirm-offline `
    --confirm-recovery
```

该命令会改写所选数据库并可能回滚尚未提交的 SQLite 事务；`--confirm-recovery` 不是普通诊断开关。失败时原始备份仍保留，先检查命令错误与 `recovery.json`，不要直接反复启动服务。只有命令返回 `recovered_and_verified` 且 `journal_remaining=false` 后，才可由操作员决定重新启动对应服务。不得用它处理 WAL/SHM 存在、损坏库或非权威数据库；这些情况需单独调查。

## 安全与保留

- Manifest 与数据文件必须一起放在受访问控制的存储中。SHA-256 能检测意外损坏，但本 Sprint 没有签名，不能抵御攻击者同时篡改文件和 Manifest。
- 备份可能包含小说正文、账号作用域元数据和 Provider 运行记录，应按敏感业务数据保护。
- 不要把 `data/backups` 或 `data/restore-drills` 提交到 Git。
- 不要删除生产数据库或已有验收数据来完成恢复演练。
- 异地复制、加密、签名、保留策略和自动调度属于后续发布工程范围。
