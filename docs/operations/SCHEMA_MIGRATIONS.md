# NovelForge Schema Migration

## 版本模型

Sprint 09C.2 为五个 SQLite authority 建立统一显式版本：

- `novels.db`
- `workflow_runs.db`
- `memory.db`
- `external_knowledge.db`
- `temporal_graph.db`

SQLite `PRAGMA user_version` 是当前物理库版本，`novelforge_schema_migrations` 是逐版本审计 ledger。每条记录包含 authority、version、migration name、固定 checksum、UTC 应用时间与应用版本。

目标版本以运行镜像中 `app.schema_version.CURRENT_SCHEMA_VERSION` 为准。当前代码为 v9，迁移名称见 `SchemaMigrationService.MIGRATION_NAMES`。

- v0 是 09C.2 之前的 legacy schema。运行时允许完整的 v0 契约，便于先部署兼容代码再执行维护窗口。
- v1 表示完整表/列/索引契约、integrity check、foreign key check 与 migration ledger 均通过。
- v2 至 v4 依次引入已接受故事状态、场景修订历史和全书审读问题记录。
- v5 至 v8 依次支持修订分支、评估动作、动作授权和修订协调器。
- v9 保存不可变的创作简报修订历史。
- 高于当前程序支持版本的数据库会在业务模块初始化前 fail closed，防止旧程序打开新 schema。

## 安全边界

- `status` 是只读操作，可在线执行。
- `upgrade` 必须明确传入 `--confirm-offline`，且必须提供通过 09C.1 verify 的备份目录。
- 停止 Backend、工作流、编排和全书修订服务的写入。Frontend 与 Ollama 可以继续运行。脚本只检查当前 Compose 项目中的这四个服务。使用同一数据目录的其他项目、独立命令和定时任务也要先停写，维护期间避免外部自动拉起。
- 每个 authority 的版本写入在独立 `BEGIN IMMEDIATE` 事务中完成；单库失败会回滚该库的 ledger、DDL 与 `user_version`。
- SQLite 不支持五库共享事务。跨库中断后，已完成库保持目标版本，未完成库可能停留在不同的旧版本。检查每个库后可以幂等续跑，或使用维护前备份恢复整个数据集合。
- 不要手工降低 `PRAGMA user_version`、删除 ledger 或只恢复其中一个 authority。

## 状态与校验

在线只读状态：

```powershell
docker-compose exec -T backend `
  python -m app.schema_migrations.cli status `
  --data-root /app/data
```

升级后的严格校验：

```powershell
docker-compose exec -T backend `
  python -m app.schema_migrations.cli verify `
  --data-root /app/data
```

`verify` 要求五库全部为 current，并执行完整 SQLite integrity、foreign-key、表、列、索引和 ledger checksum 检查。

## 生产维护窗口

以下脚本会实际停写和升级当前项目。仅在获准的维护窗口使用。只做隔离预演时请使用 [Roadmap 隔离恢复流程](ROADMAP_2_1_ACCEPTANCE.md)。脚本要求 Backend 已启动，使用默认五库路径，按下列顺序执行。

```text
记录在运行的服务，在线 status
  -> 停止原有 Worker 和 Backend，检查停写
  -> 创建并 verify 09C.1 备份
  -> 恢复到全新 migration-drills 目录
  -> 隔离副本 upgrade + verify
  -> 再次检查停写，生产五库 upgrade + verify
  -> 启动原有 Backend，检查 HTTP health 和在线 verify
  -> 仅启动维护前在运行的 Worker
```

在仓库根目录运行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass `
  -File .\scripts\sprint09c2_schema_migration.ps1
```

脚本保留 `data/backups/<id>` 与 `data/migration-drills/<id>`。备份前和两次升级前都会检查运行中、重启中和暂停的服务。无法确认停写就中止。副本、生产离线和在线三次校验需同时确认就绪且目标版本相同，成功时输出实际的 `SCHEMA_VERSION`。

- 生产升级开始前失败，脚本尝试用 `start` 恢复维护前运行的服务，不创建新容器。
- 生产升级已经开始且离线验证未通过，脚本不重启服务。保留现场，核查五库和备份，再决定续跑或回退。
- Backend 恢复后健康检查或在线验证未通过，Worker 保持停止。先查 Backend 状态和迁移日志，再决定如何恢复。

## 手工升级命令

只有在已经停写且备份通过 verify 后，才能直接运行：

```powershell
docker-compose run --rm --no-deps backend `
  python -m app.schema_migrations.cli upgrade `
  --data-root /app/data `
  --backup-dir /app/data/backups/<backup-id> `
  --confirm-offline
```

重复执行是幂等的：已是 current 的 authority 会进入 `already_current`，不会新增重复 ledger。

## 回退

回退时停止全部写入者，把整个维护前备份恢复到全新目录，使用与备份版本兼容的程序验证，再通过受控部署切换数据根目录。不要在正在使用的生产目录原地拼接或覆盖数据库。
