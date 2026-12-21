# Sprint 10E - 完整产品旅程与 Go/No-Go

## 状态

```text
v1.0.0 的本地验收、Hosted CI 与 Hosted Release 属于历史版本证据
当前工作区尚未完成 Roadmap 2.1 验收，也未形成新版本发布证据
本次真人盲读评分已由项目负责人豁免
```

## 目标

不再增加业务能力，用一个可重复、可审计的真实本地 DeepSeek 产品旅程贯穿已发布领域边界，并让正式版准入由机器聚合历史 PASS 与当前旅程证据。Qwen 仅可用于 embedding。把“允许创建正式 tag”和“Hosted 分发已经成功”明确拆开。

## 产品旅程

```text
Novel Project
  -> Story Bible
  -> Canon Entity Alignment
  -> Planner generate (persisted=false)
  -> explicit Plan / Arc / Chapter acceptance
  -> idempotent async Worker Workflow
  -> complete quality gate
  -> Manuscript import candidate
  -> explicit Manuscript acceptance
  -> Memory / Vector / Temporal Graph projection
  -> deterministic Novel export
  -> Backend restart durability
  -> user-scope isolation
```

三次 Planner generation 必须保持 `persisted=false`，固定 Story Arc 和 Chapter Plan 坐标只能经现有 `/planner/accept` 进入领域存储。Workflow 必须通过独立 Worker、幂等 key 和完整质量门；import 不得自动接受正文。事实投影失败可通过既有 retry 修复，但最终必须 completed 且 failed count 为 0。

## Go/No-Go 契约

- `release-readiness.json` 要求 09C.1、09C.2、09C.3、09D、10A、10B、10C、10D、10E 九项 PASS。
- 10E 当前版本 acceptance 必须逐项记录 11 个 required journey check。
- `go-no-go` 缺失任何证据均 fail closed。
- 本地完整门禁通过返回 `local_decision=go`。
- Hosted CI/Release 未执行时分发决策保持 `pending_hosted_release`；不能冒充远程发布完成。
- 稳定版源码 package 在生成前强制复核 Go/No-Go，并在 manifest 写入 readiness 摘要。

## 验收脚本

```powershell
powershell -NoProfile -ExecutionPolicy Bypass `
  -File .\scripts\sprint10e_v1_release_drill.ps1 `
  -Isolated
```

若生产配置启用了 Bearer 鉴权，使用 `-AccessToken`；脚本会从 `/auth/me` 采用 token 绑定的用户，并验证伪造的其他用户声明被拒绝。默认最多执行两个独立 Workflow 尝试；失败尝试保留用于审计，不通过删除记录制造成功。

隔离运行会创建独立 Compose 项目、独立端口、`data/roadmap_10e_*` 数据目录和专用 Ollama 卷；仅在该目录中做 schema 备份与迁移。它会调用 DeepSeek 完成真实产品旅程，只拉取 `qwen3-embedding:0.6b` 作为检索模型。Backend 重启、导出复验和 production `novels.db` 前后摘要核对均针对隔离运行与现有生产库分别执行。通过的隔离旅程可如实记载 `production_data_modified=false`。证据先写入 `data/isolated_acceptance_runs/`。若来源工作区不干净，记录会标记为 rehearsal；只有从干净来源提交运行、且版本和质量证据通过登记核验的 PASS 记录，才可进入正式 acceptance。

### 注册干净来源上的 10E 记录

当前隔离运行证据不会自动成为稳定版 acceptance。正式运行应从一个干净的当前版本来源提交启动。运行完成后，脚本会将证据保存在被 Git 忽略的 `data/isolated_acceptance_runs/` 下，并记录来源提交、脚本摘要及 `rehearsal_only=false`。然后在仍处于同一干净来源提交时运行：

```powershell
Set-Location .\backend
python -B -m app.release_engineering.cli promote-10e-acceptance `
  --repo-root .. `
  --source data/isolated_acceptance_runs/10e-<run-stamp>.json
```

命令只接受当前版本、当前来源提交和当前脚本产生的完整 PASS 记录。它会核对全部应用版本一致、候选章节质量分数与字数门、显式规划和正文接受、事实投影、确定性导出、DeepSeek 配置、当前 schema 迁移与备份编号、生产库摘要及敏感数据标记，并拒绝 rehearsal、脏工作区、路径越界或重复 JSON 键。若目标文件已包含与当前 HEAD 字节完全一致的旧版本 10E PASS，命令才会以新版本证据原字节替换该文件，保留旧版记录在 Git 历史中；当前版本记录、未跟踪或已修改的旧记录都不能被覆盖。随后该验收记录应作为唯一差异进入后续 acceptance-only 提交，Go/No-Go 会再核对来源提交祖先关系和变更范围。此命令不运行旅程、不代替本地完整回归、迁移演练或最终发布门禁，也不推送或打 tag。

如果 registry manifest 请求因容器网络返回 EOF，可用 `-ReuseOllamaVolumeName` 指定先前保留的 10E Ollama 卷。脚本只接受名称及 Compose 标签匹配的 10E 隔离卷，并验证 embedding manifest、配置 blob 和权重 blob 的固定 SHA-256 与文件大小。复用时不再访问 registry，也不复用上次的数据库目录。生产 Ollama 卷不符合复用条件。

不带 `-Isolated` 时脚本会拒绝启动。只有执行者明确提供 `-AllowProductionMutation` 才会进入历史生产验收路径。失败的隔离数据库、备份和验收证据保留，不会为重跑或达到门槛而删除。

## 当前验证

2026-12-17 的本地复核已将 production data flag 改为接受严格布尔值。隔离产品旅程报告 `production_data_modified=false`，旧的 v1.0.0 历史记录仍为 `true` 并继续兼容。Release Engineering 定向回归 27 项通过；后端全量回归 2,192 项通过、13 项跳过。

本轮修正 `-Isolated -PreflightOnly` 的资源边界。只读预检不创建 `data/roadmap_10e_*` 目录，不运行 `docker-compose down`，也不尝试移除镜像。Windows 实际预检返回 `ISOLATED_PREFLIGHT=PASS`、`PRODUCTION_DATA_MODIFIED=false`、`ISOLATED_DATA_CREATED=false` 和 `ISOLATED_RESOURCE_CLEANUP=not_required`，且没有新增隔离数据目录。该结果只验证预检与 Compose 配置，不代表启动容器或完成产品旅程。

2026-12-17 的历史复核曾因 Docker Desktop containerd metadata 只读而无法创建临时容器。随后负责人授权重启 Docker Desktop/WSL，服务已恢复。此处记录的是当时的阻断状态，不再代表当前环境。

## 2026-12-18 当前状态

隔离 10E 产品旅程于 2026-12-18 17:16 完整通过，记录为 `data/isolated_acceptance_runs/10e-20261218T171648.json`，运行目录为 `data/roadmap_10e_20261218T171648`。Backend 全量回归为 2,184 项通过、13 项跳过，Frontend 为 95 项通过。DeepSeek `deepseek-flash` 完成单章旅程，正文 3,778 个非空白字符，质量综合分 88、节奏分 84，质量门通过。规划候选经显式接受，事实投影、确定性导出、重启持久性和用户隔离均通过。该记录仍是 `rehearsal_only=true`，因为工作树尚未形成正式干净发行提交。

Hosted CI/Release 工作流另行修复了后端测试辅助模块导入路径。Logger 现在可在干净 checkout 自动建立文件日志目录，在只读源码下退回控制台日志。覆盖这些修复的 Backend 全量回归为 2,183 项通过、13 项跳过，1,612 个子测试通过；前端 95 项通过，生产构建和 bundle 检查通过。这些是本地隔离验证，尚不是新提交对应的 Hosted CI 结果。

《灯下有春山》的断网只读书级复核通过，20 章共 84,698 个非空白字符，机器均分 85.35，最低章节总分 82，ZIP、DOCX、EPUB 可重建且相互一致。负责人已豁免真人盲读评分。

使用当前源码对隔离数据库的完整迁移、恢复、重启和回滚演练已于 `drill_r4_current_source_20261218` 通过，schema 目标为 v9，重复迁移幂等，源文件未变且模型调用为零。该演练也是 `rehearsal_only=true`。后续 r6 另行通过只读恢复运行时检查，核对 Brief 历史与冻结 Blueprint 字段，未改动恢复记录。

Roadmap 2.1 仍未完成。当前工作区 HEAD 为 1.0.0/schema v8 的旧提交，未提交源码为 1.1.0/schema v9，工作树约有 1,096 项更改或未跟踪路径。当前 10E PASS 尚未进入稳定版 Go/No-Go 所读取的 `data/sprint*_acceptance.json` 正式输入。已有运行记录为 `rehearsal_only=true`，不能由新命令登记。仍缺当前版本干净来源提交上的正式 10E 运行与 acceptance-only 后续提交、绑定最终发布提交的迁移/回滚/恢复证据、该提交的 Hosted CI/Release 证据以及 `roadmap-2.1-acceptance.json`。不得把隔离 rehearsal 改写成正式证据，也不得跳过质量门。

以下记录仅说明 2026-08-17 v1.0.0 的历史验收，不能作为当前工作区的验收结论。

```text
Version identity: 1.0.0 across five locations
Schema version: unchanged at 1
RC2 -> 1.0 upgrade: direct
1.0 -> RC2 rollback at schema v1: direct
Newer-schema rollback: restore_backup
Readiness requirements: 9 acceptance capabilities / 11 journey checks
PowerShell drill syntax passed
Frontend regression: 21/21 passed
Backend focused regression: Release Engineering 15/15, Dependency Lock 3/3, Schema Migration 10/10, Plugin Catalog 9/9, Plugin Runtime 12/12
Backend full regression: 535/535 passed in 130.724s
Production image locks: Backend 34 packages / Frontend 80 packages
Real product journey: 15/15 passed
Local decision: go
Distribution decision: go
```

本地正式旅程使用独立用户 `v1-release-journey-20260817T174054` 和小说 `3ae59779-ef4e-47d5-ad9a-3232bd98acbf`。三次 Planner generation 共使用 9168 tokens，均保持 candidate-only 并经显式接受；首次 Workflow 因 `review_parse_failed` 保留为可恢复审计记录，第二次完成完整质量门。Manuscript revision 1 经显式接受后完成 2/2 事实投影；10 文件导出两次字节一致，manifest SHA-256 为 `f98d40b92f7b98868f3fa905543ba83ee92e83490042ac8544eae423c72f3e19`，Backend 重启后仍可读取且跨用户访问被隔离。

本轮构建的 Backend、Frontend、Worker 镜像分别为 `sha256:fcd06025639d2619266e96b331c61985ffe53940a2f6b58a74f6d664a74aeecc`、`sha256:0b62f0ccd32be029ee473a54653fce402891d8b3642189cb0b7e91ff84f462bc`、`sha256:5348bf1f56f05a3ba33304b29e947e0596cdbd922d707aff03714c350bd1179b`。Hosted CI run `32040818117` 与 Hosted Release run `32043329937` 均成功；正式 tag 解引用提交保持 `f8e49e483d8015d8296dc9358c43ee4588da2516`，GitHub Release 非 draft、非 prerelease，三个交付资产齐全，因此最终 `distribution_decision=go`。

## 非目标

- 不增加数据库表或迁移。
- 不改变 Planner candidate-only、显式接受、stale gate 或 fixed coordinates。
- 不降低 Workflow 质量门以接受失败正文。
- 不把本地演练声明为 Hosted CI/Release。
- 不删除失败尝试、验收小说或已有生产数据。
