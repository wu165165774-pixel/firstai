# 自动规划到章节生产：部署与验收步骤

在 Windows PowerShell 中进入仓库根目录：

```powershell
Set-Location D:\AI\novel-ai
$composeFiles = @(
  "-f", ".\docker-compose.yml",
  "-f", ".\docker-compose.worker.yml"
)
```

## 1. 校验并部署最新前端

```powershell
docker-compose @composeFiles config --quiet
if ($LASTEXITCODE -ne 0) { throw "Compose validation failed" }

docker-compose @composeFiles build frontend
if ($LASTEXITCODE -ne 0) { throw "Frontend image build failed" }

docker-compose @composeFiles up -d --no-deps --force-recreate frontend
if ($LASTEXITCODE -ne 0) { throw "Frontend restart failed" }

docker-compose @composeFiles ps

$web = Invoke-WebRequest -UseBasicParsing http://localhost:18081/
"FRONTEND_HTTP_STATUS=$($web.StatusCode)"
```

浏览器关闭旧页面，重新打开：

```text
http://localhost:18081/?v=20260819-auto-production
```

然后按一次 `Ctrl+F5`。

## 2. 前端完整测试与构建

```powershell
Push-Location .\frontend

npm test
if ($LASTEXITCODE -ne 0) {
  Pop-Location
  throw "Frontend tests failed"
}

npm run build
if ($LASTEXITCODE -ne 0) {
  Pop-Location
  throw "Frontend build failed"
}

npm run verify:bundle
if ($LASTEXITCODE -ne 0) {
  Pop-Location
  throw "Frontend bundle verification failed"
}

Pop-Location
```

预期前端测试至少为：

```text
tests 31
pass 31
fail 0
```

## 3. Backend 完整回归

只读挂载源码，并单独给日志目录一个可写 tmpfs，避免只读文件系统错误：

```powershell
$backendSource = (Resolve-Path .\backend).Path
$testContainer = @(
  "run", "--rm",
  "--mount", "type=bind,source=$backendSource,target=/workspace,readonly",
  "--mount", "type=tmpfs,target=/workspace/logs",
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

New-Item -ItemType Directory -Force .\dist | Out-Null

docker @testContainer python -m unittest discover -s tests -v `
  2>&1 | Tee-Object -FilePath .\dist\backend-regression.log
$backendExit = $LASTEXITCODE

if ($backendExit -ne 0) {
  Get-Content .\dist\backend-regression.log -Tail 240
  throw "Full Backend regression failed"
}
```

## 4. 最终静态检查

```powershell
docker-compose @composeFiles config --quiet
if ($LASTEXITCODE -ne 0) { throw "Compose validation failed" }

git diff --check
if ($LASTEXITCODE -ne 0) { throw "git diff --check failed" }

git status --short
```

LF/CRLF warning 可以忽略，前提是 `git diff --check` 的退出码为 0。

## 5. 网页功能验收

1. 进入一个已经确认 Novel Plan 的项目。
2. 点击顶部“自动规划”。
3. 生成并接受一个 Story Arc 和本轮 Chapter Plan。
4. 完成页应显示三个选择：
   - 留在规划工作台
   - 仅进入章节生产
   - 进入并启动本轮生产
5. 点击“进入并启动本轮生产”。
6. “章节生产 → 全书任务”应出现任务，第一章进入队列。
7. Workflow 完成后点击任务的“同步进度”，通过质量门的正文候选应被导入。
8. 到“正文审核”人工接受正文。
9. 接受成功后，系统应自动推进编排并把下一章加入队列。
10. 正文不能被系统自动接受；最终导出仍只包含人工接受的章节。

## 6. 需要发回的结果

请发回以下几项即可：

```text
Frontend tests: pass/fail
Frontend build: pass/fail
Backend tests: Ran N tests / OK 或错误摘要
FRONTEND_HTTP_STATUS: 200/其他
网页功能验收: pass/fail
```
