# CI、发布、升级与回滚

## RC 默认部署安全门禁

正式发布镜像必须保持宿主 Backend/Frontend/Ollama 端口为 loopback-only 默认绑定，Backend `DEBUG=false`，插件执行默认关闭。任何非 loopback 绑定都必须通过启动安全策略；面向不可信网络时继续使用本机 loopback，并在前方部署 HTTPS 反向代理和防火墙。发布验收必须核对实际 Docker HostIp，而不是只检查 Compose 文本。完整策略见 `docs/operations/DEPLOYMENT_SECURITY.md`。

## 自动化边界

CI 和 Release 的后端测试同时安装 `backend/requirements.lock` 与 `backend/requirements-test.lock`。在仓库根目录使用 `python -m pytest -q -rs -p no:cacheprovider backend/tests`，收集 unittest 测试类及 pytest 函数用例。测试使用临时存储和占位密钥，不能作为真实模型验收证据。生产镜像仍只安装运行依赖。

隔离 10E 使用相同的 pytest 收集方式，回归容器单独加载 `docker-compose.test-isolated.yml`，禁止联网。源码包包含前后端测试、测试锁文件、回放工具与 11H 多容器探针。源码 ZIP 可单独用于断网回归。正式 10E 还需要干净 Git 检出、本机配置及可核对的生产库只读摘要。旅程开始和结束时都须核对工作区状态及 HEAD，起点不干净或提交发生变化时只保留预演结果。

在具备本地后端基础镜像和测试镜像的机器上，解压后可执行以下检查。11H 通过专用 Compose 文件创建断网容器，仅挂载只读探针和本次独占的临时数据卷。测试结束后脚本清理本次创建的容器及数据卷。

```powershell
docker-compose -p novelforge-check -f docker-compose.test-isolated.yml run --rm --no-deps backend python -B -m pytest -q -rs -p no:cacheprovider tests
npm test --prefix frontend
./scripts/sprint11h_book_revision_multicontainer_drill.ps1
```

- `.github/workflows/ci.yml`：master push、Pull Request 和手工触发时执行 Backend 全量测试、Frontend 测试/构建/bundle 校验、两套 Compose 解析以及 Backend/Frontend/Worker 镜像构建。
- `.github/workflows/release.yml`：只对 `v*` tag 或显式指定的既有 tag 执行完整门禁，生成源码 ZIP、三镜像归档和 `SHA256SUMS`，上传 Actions artifact 并创建或更新 GitHub Release。
- Release workflow 不推送容器 registry；镜像以 `docker save` 归档交付，避免隐式依赖未配置的 registry 凭据。
- Backend/Worker 从完整 Python lock 安装，Frontend 使用 lockfile v3 和 `npm ci`；基础镜像使用 digest、Action 使用完整 commit。更新流程见 `docs/operations/DEPENDENCY_LOCKS.md`。

## 版本门禁

以下五处必须完全一致：

```text
backend/app/version.py
backend/pyproject.toml project.version
frontend/package.json
frontend/package-lock.json root version
frontend/package-lock.json packages[""].version
```

tag 必须是 `v{version}`，且 `data/sprint*_acceptance.json` 至少有一份同版本 `result=PASS` 记录。Compose build context 必须是仓库相对路径。任一条件不满足都拒绝制品生成。

发布校验还要求：

- Backend lock 精确、唯一、排序并覆盖全部直接依赖，`requirements.txt` 只能转发到 lock。
- Frontend lockfile v3 的 registry 包都包含 version/resolved/integrity。
- Python、Node、Nginx、Ollama 镜像均固定 SHA-256 digest。
- 所有 GitHub Action 均固定完整 40 位 commit。
- `release-compatibility.json` 的版本与 schema 常量一致，所有未知路径 fail closed。
- `release-readiness.json` 与正式版本一致，所有必需 Sprint 有 PASS 记录，完整产品旅程的每个检查均为 true。
- 在 Git checkout 中，`validate`、`go-no-go` 与 `package` 必须提供当前 HEAD 的完整 40 位 commit SHA；tag（若提供）必须解引用到该 commit。被打包源码及所有 Sprint acceptance 输入必须与 HEAD 一致，未提交的修改或未跟踪文件都会拒绝发布。

## 正式版 Go/No-Go

```powershell
python -m app.release_engineering.cli go-no-go `
  --repo-root . `
  --expected-version 1.1.0 `
  --commit (git rev-parse HEAD)
```

`local_decision=go` 表示历史能力验收和当前完整产品旅程足以允许创建正式 tag。`distribution_decision=pending_hosted_release` 表示 tag 尚未完成 Hosted CI 与 GitHub Release；它不是失败，也不能被描述成远端已发布。只有验收记录明确证明两项远端自动化实际成功时，分发决策才为 `go`。

正式稳定版源码 package 会再次执行 Go/No-Go，并把无密钥、无业务正文的 readiness 摘要写入 release manifest。缺少必需 Sprint、当前版本产品旅程、任一 required check 或 automation 结构时均拒绝打包。`validate` / `go-no-go` / `package` 的 Git 身份检查使用相同 commit；本地运行前应先提交全部发布输入并确保其干净，不能把工作区候选文件冒充该 commit 的发布内容。

`go-no-go` 的 v1.0.0 历史结果只证明该版本发布范围，不证明 Roadmap 2.1 的长篇完成。Roadmap 2.1 使用独立的 `roadmap-go-no-go`，不会回写旧版 acceptance 或绕开常规发布门：

按下方的 [Roadmap 2.1 验收说明](ROADMAP_2_1_ACCEPTANCE.md) 使用只读仓库与 evidence 挂载执行 `roadmap-go-no-go`。

该命令只读 `roadmap-readiness.json` 和 evidence root 下的 `roadmap-2.1-acceptance.json`，要求当前干净 HEAD 与对应版本 tag 完全一致。Manifest 必须引用并以 SHA-256 固定 DeepSeek 80,000 字 Brief→Edition run、ZIP/DOCX/EPUB、冻结 Edition 及其可复核的读者包与 organizer mapping、隔离 migration/rollback/recovery JSON，以及该提交对应的 Hosted CI/Release 证据。项目负责人已豁免真人盲读评分，不要求提交读者评分或 organizer 评分核验。该豁免不改变机器书审、接受来源、连续性硬门或发布门禁。所有引用必须存在于显式隔离 evidence root 内；旧 v1.0.0 Hosted Release 或单章旅程不能满足此门。完整字段与校验范围见 [Roadmap 2.1 验收说明](ROADMAP_2_1_ACCEPTANCE.md)；没有可核验的完整 evidence 时命令失败关闭。

当前 `v1.0.0` 本地 15/15 演练、九项历史 PASS 聚合、Hosted CI run `32040818117` 与 Hosted Release run `32043329937` 均已成功。远端 annotated tag 解引用提交保持 `f8e49e483d8015d8296dc9358c43ee4588da2516`，非 draft、非 prerelease GitHub Release 已发布源码 ZIP、三镜像归档与 `SHA256SUMS`，最终分发状态为 `distribution_decision=go`。tag 继续保持不可变；发布后的 workflow 修复只存在于 master。

## 制品

```text
novelforge-v{version}-source.zip
novelforge-v{version}-images.tar.gz
SHA256SUMS
```

源码 ZIP 使用固定成员顺序、时间戳和压缩级别；`release-manifest.json` 记录每个成员的字节数和 SHA-256，并记录当前版本验收文件的 path/sprint/PASS 摘要。原始 acceptance JSON 不进入制品，避免生产标识与制品哈希自引用。ZIP 只收录运行源码、Compose、Dockerfile、运维/Sprint 文档和维护脚本，不收录 `.env`、密钥、数据库、FAISS、日志、缓存或本地交接文件。

## 本地发布演练

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\sprint09d_release_drill.ps1
```

输出位于忽略目录 `dist/release-drill`。脚本验证版本/验收、Go/No-Go、Compose、制品 manifest，并重复生成以证明字节级确定性。

## 升级

1. 阅读目标 release notes、`CURRENT_IMPLEMENTATION.md` 和相关 Sprint 文档。
2. 执行 Sprint 09C.1 离线备份/恢复演练，保留 `BACKUP_ID`；涉及 schema 版本变化时先在隔离副本执行迁移。
3. 使用目标 release 的 `assess --operation upgrade` 对来源应用版本和 schema 版本判定；只有 `direct`/`migrate` 可继续，`blocked` 必须停止。
4. 使用 `SHA256SUMS` 验证下载制品，运行 release CLI `verify` 验证源码 ZIP 内部 manifest。
5. 加载镜像归档：`docker load -i novelforge-v{version}-images.tar`；若为 `.gz`，先在可信目录解压。
6. 停止 Worker writer，再停止 Backend；应用目标 Compose/环境配置。
7. 启动 Backend，验证 schema compatibility、OpenAPI 版本和 health；再启动 Worker 与 Frontend。
8. 执行目标版本 smoke/drill，确认 Worker accepting、Frontend 200，最后才结束维护窗口。

禁止用删除数据库、清空 acceptance 数据或重建权威库来绕过升级失败。

## 回滚

1. 先停止 Worker 与 Backend，保存失败版本日志和当前数据副本。
2. 使用当前 release 的 `assess --operation rollback` 检查明确目标与当前 schema；`blocked` 禁止继续，`restore_backup` 禁止直接启动旧 Backend。
3. schema 兼容时，可加载上一版本镜像并重建 Backend/Worker/Frontend，随后验证 health、OpenAPI 和 Worker。
4. schema 不兼容或数据迁移有破坏性时，只能恢复升级前 09C.1 完整备份到隔离目录，验证通过后按维护流程切换；不得原地覆盖生产目录。
5. 回滚不会撤销升级期间产生的外部 Provider 请求；涉及外部副作用时单独审计。

当前 schema v1 的兼容范围由目标版本的启动门禁决定，不能仅凭应用版本号推测。
