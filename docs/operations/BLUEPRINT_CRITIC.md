# Blueprint DeepSeek Critic：只读辅助审读

Critic 比较冻结 Book Brief 与候选规划，不写小说域、Canon、Story State 或接受状态。引文有效只表示来源匹配，不证明意见语义正确，也不证明小说质量通过。

## 工作台与 API

- Blueprint Studio 提供基础候选和完整全书两种显式审读。
- `POST /api/v1/novels/{novel_id}/blueprints/runs/{run_id}/candidate/critic-advisory`，请求为 `{"user_id":"...","scope":"full_book"}`；默认 `full_book`，可显式选择 `foundation`。
- 基础范围只读 Brief / Bible / Novel Plan；完整范围还要求当前 compilation 和全部 fresh/ready Arc、Chapter 候选。缺章、缺弧、旧引用或调用中版本变化均拒绝，不能悄悄降为基础审读。
- 固定 DeepSeek，模型读取 `DEEPSEEK_MODEL`，禁用 memory/canon；没有 Qwen 文本回退。拒绝坏 JSON、截断、空/假引文和未知需求编号。
- `source_ids_v1` 在可引用原文上附短编号，由程序还原准确路径并核对逐字引文。旧路径也必须准确；不会到其他字段搜索原文并替模型纠错。
- `review_required` 需要逐条核实；`no_additional_finding` 也不是接受。`advisory_only=true`、`persisted=false`、`semantic_correctness_verified=false` 始终不变。

## 可复现的一次性命令

`python -m scripts.run_blueprint_critic_advisory` 对显式数据库使用 SQLite `mode=ro` 与 `query_only=ON`，跳过 Storage 初始化，不迁移或修复数据库。完整范围必须提供源数据库哈希和 run / candidate / compilation 版本；所有者须匹配，候选不得已接受或部分接受。

每次最多一次 Agent 执行，无质量重试。命令调用真实 DeepSeek 时产生费用；不要把真实调用放进离线测试。默认范围始终是完整全书。

下面示例针对已核对的隔离 Fantasy revision 88 / candidate 3 / compilation 2。若源已变化，先只读核实新版本与哈希，不沿用旧坐标。输出目录必须是新目录；重复运行须使用新的证据目录，不能删旧证据来重试。

```powershell
$criticSource = 'D:/AI/novel-ai/data/r8_roadmap21_fantasy_book1_20261212'
$criticEvidence = 'D:/AI/novel-ai/data/critic_once_new_attempt'
$criticNovelHash = (Get-FileHash -Algorithm SHA256 -LiteralPath "$criticSource/novels.db").Hash
$criticBlueprintHash = (Get-FileHash -Algorithm SHA256 -LiteralPath "$criticSource/blueprint_runs_20261212T051055.db").Hash
New-Item -ItemType Directory -Path $criticEvidence -ErrorAction Stop | Out-Null

docker run --rm --read-only --network bridge `
  --env-file backend/.env `
  --mount "type=bind,source=D:/AI/novel-ai/backend,target=/app,readonly" `
  --mount "type=bind,source=$criticSource,target=/source,readonly" `
  --mount "type=bind,source=$criticEvidence,target=/evidence" `
  --tmpfs /app/data --tmpfs /app/logs --tmpfs /tmp `
  -e DEEPSEEK_ONLY=true -e QWEN_CHAT_ENABLED=false -e PYTHONDONTWRITEBYTECODE=1 `
  -w /app novelforge-backend-test:local `
  python -m scripts.run_blueprint_critic_advisory `
  --novel-db /source/novels.db `
  --blueprint-db /source/blueprint_runs_20261212T051055.db `
  --evidence-dir /evidence/run-01 `
  --novel-id 253a2aea-d03c-41cc-ad04-4df698b9811b `
  --run-id f2fdf84d-aa82-45b0-8f6a-7fdf42fc1556 `
  --user-id r8-brief-edition-20260903T211056 `
  --expected-novel-sha256 $criticNovelHash `
  --expected-blueprint-sha256 $criticBlueprintHash `
  --expected-run-revision 88 `
  --expected-candidate-revision 3 `
  --expected-compilation-revision 2
```

此处使用本地测试镜像和当前只读源码，不代表正式发布构建或部署。凭据从 `.env` 读取，不放进命令参数或输出。必须给数据库提供只读挂载，并将输出挂载限制到明确的新证据目录。

## 结果和失败证据

- `preflight.json`：冻结坐标、源哈希、实际范围和一次调用预算。
- `input.json`：实际 AgentContext、请求摘要与源哈希；包含创作材料，应按私人资料保管。
- `raw_response.json`：响应一旦收到即先保存，后续校验失败也保留；不修补原文。
- `report.json` 与 `result.json`：仅在严格校验和源哈希复核通过后生成。`result=completed` 仅表示辅助审读协议完成，不表示质量、接受或 Roadmap 通过。
- `failure.json`：记录失败类型、调用次数、是否收到响应、源前后哈希。外部异常消息不直接回显，避免凭据泄漏；失败不自动重试。

预检遇到 `-wal` / `-shm` / `-journal` 时停止。不要删除边车文件；应通过现有备份/恢复流程获得一致的离线副本。源数据库在审读中发生字节变化或新增边车时，拒绝出具有效报告。

已有证据目录会在模型调用前拒绝，且不会覆盖其中任何文件。准备阶段失败可能没有请求/响应；这不等于模型失败。

## 当前校准证据

`data/r8_roadmap21_fantasy_book1_20261212/critic_fullbook_deepseek_v4_sourceids_20261212/` 是来源编号协议的第一次真实全书有效响应：DeepSeek `deepseek-flash`，6弧/20章，78,632 prompt tokens / 1,555 completion tokens，6条引文全部验证，结论仍是 `review_required`。这是单个样本，不证明跨书稳定性或语义正确。

其中 `supervisor_adjudication.json` 是虚拟主管复核，不是独立真人盲评：2项明确支持、2项部分支持、2项不足以要求改稿；另列第20章裁决表述矛盾。未接受蓝图或改写小说。

`critic_runner_replay_v4_20261212/` 使用保存的真实响应在断网容器重放新命令：报告完全一致，24处复核引文/值机械验证通过，新增模型调用0次。重放报告中的 token 和延迟属于原请求历史，不是重放消耗或新的真实模型证据。
