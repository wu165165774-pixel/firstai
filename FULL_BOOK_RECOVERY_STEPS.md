# 全书生产“评审失败，可恢复”恢复步骤

适用运行：

```text
run_id: e8269d5a-8b62-4a4d-b267-8c82d958299f
orchestration_id: df9b0495-c699-45e4-b820-d9d0991ddea5
novel_id: ff5963df-4c77-491c-915d-e877858f36ed
chapter_number: 1
```

后续 attempt 2：

```text
run_id: f8182260-57aa-495b-8ecb-b0b4c42200b8
orchestration_id: 6ceb5701-ebef-42ee-b64f-40b30b595a15
status: review_parse_failed / resumable
error: life_state value must be alive or dead
```

已确认根因：章节正文已经生成，但 Review 两次都因 `max_tokens=1200`
截断 JSON，最终进入 `review_failed / resumable`。修复后的代码会把 Review
重试预算提高到至少 2400 tokens，并在全书任务同步时为当前章节创建新的
Workflow Run。

第二次失败不是 token 截断：模型把“突破命运枷锁”错误编码为
`life_state.value`。修复后的流程会在 Review 返回后立即执行完整 Pydantic
校验；字段语义非法时，把精确校验错误反馈给自动重试。`life_state` 只能使用
`alive/dead`，无法可靠编码的事实允许返回空列表，但不会绕过权威 schema。

## 1. 重载 backend 和 worker

在 `D:\AI\novel-ai` 的 PowerShell 中执行：

```powershell
docker-compose `
  -f .\docker-compose.yml `
  -f .\docker-compose.worker.yml `
  restart backend worker

if ($LASTEXITCODE -ne 0) {
  throw "Backend/worker restart failed"
}
```

如果提示 Docker 管道权限不足，请先退出并重新打开 Docker Desktop，然后再执行：

```powershell
docker-compose `
  -f .\docker-compose.yml `
  -f .\docker-compose.worker.yml `
  up -d backend worker

if ($LASTEXITCODE -ne 0) {
  throw "Backend/worker startup failed"
}
```

这些命令不会删除 `data` 数据库、小说、模型或旧运行记录。

## 2. 检查服务健康

```powershell
Invoke-RestMethod `
  -Uri "http://127.0.0.1:18080/api/v1/health"

Invoke-RestMethod `
  -Uri "http://127.0.0.1:18080/api/v1/workflows/workers/health" |
  ConvertTo-Json -Depth 8
```

预期：后端返回 `code = 0`，worker 的 `health_status` 为 `healthy`，并且
`accepting_workers` 至少为 1。

## 3. 在页面恢复当前全书任务

1. 刷新 NovelForge 页面。
2. 打开当前小说的“章节生产”。
3. 在右侧“全书任务”找到进度为 `0 / 3` 的任务。
4. 点击“同步进度”一次。
5. 系统会保留旧的可恢复运行，并为第 1 章建立新的运行；当前应为 attempt 3。
6. 新运行应依次显示“排队中”与“运行中”，不应继续停在旧 run。

不要对旧运行点击普通重试，也不要删除数据库。全书任务必须通过“同步进度”
更新自身绑定关系。

## 4. 用 API 确认新运行已经创建

点击“同步进度”后执行：

```powershell
$novelId = "ff5963df-4c77-491c-915d-e877858f36ed"
$orchestrationId = "df9b0495-c699-45e4-b820-d9d0991ddea5"

$response = Invoke-RestMethod `
  -Uri "http://127.0.0.1:18080/api/v1/novels/$novelId/orchestrations/$orchestrationId"

$orchestration = if ($response.data.orchestration) {
  $response.data.orchestration
} elseif ($response.data) {
  $response.data
} else {
  $response
}

$currentStep = $orchestration.steps |
  Where-Object { $_.sequence_no -eq $orchestration.current_sequence_no }

$orchestration |
  Select-Object orchestration_id, status, revision, accepted_chapters, total_chapters

$currentStep |
  Select-Object sequence_no, chapter_number, status, workflow_run_id, workflow_attempt
```

预期：

```text
status           = waiting_for_workflow
workflow_attempt = 3
workflow_run_id  != f8182260-57aa-495b-8ecb-b0b4c42200b8
```

## 5. 可选：运行聚焦后端回归

Docker 命令恢复后，可执行：

```powershell
$backendSource = (Resolve-Path .\backend).Path

$testContainer = @(
  "run", "--rm",
  "--mount", "type=bind,source=$backendSource,target=/workspace,readonly",
  "--mount", "type=tmpfs,destination=/workspace/logs",
  "--workdir", "/workspace",
  "--env", "PYTHONPATH=/workspace",
  "--env", "NOVELFORGE_NOVEL_DB_PATH=/tmp/novels.db",
  "--env", "NOVELFORGE_WORKFLOW_DB_PATH=/tmp/workflow-runs.db",
  "--env", "MEMORY_DB_PATH=/tmp/memory.db",
  "--env", "EXTERNAL_KNOWLEDGE_DB_PATH=/tmp/external-knowledge.db",
  "--env", "NOVELFORGE_TEMPORAL_GRAPH_DB_PATH=/tmp/temporal-graph.db",
  "--env", "FAISS_INDEX_DIR=/tmp/vector-db",
  "novel-ai-backend"
)

docker @testContainer python -m unittest discover `
  -s tests -p test_chapter_workflow.py -v

if ($LASTEXITCODE -ne 0) {
  throw "Chapter Workflow focused regression failed"
}

docker @testContainer python -m unittest discover `
  -s tests -p test_novel_orchestrator.py -v

if ($LASTEXITCODE -ne 0) {
  throw "Novel Orchestrator focused regression failed"
}
```
