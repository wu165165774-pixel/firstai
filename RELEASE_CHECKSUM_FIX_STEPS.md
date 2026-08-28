# Release checksum 修复与既有 tag 重跑

远端 `v1.0.0` tag 已存在且必须保持不可变。不要删除、移动或强推 tag，也不要点击旧失败 run 的 Re-run jobs。

## 1. 提交 master workflow 修复

```powershell
git add -- `
  .github/workflows/release.yml `
  docs/CHANGELOG.md `
  docs/CURRENT_IMPLEMENTATION.md `
  docs/operations/RELEASE.md

git diff --cached --check
git status --short

git commit -m "ci: verify release checksums from artifact directory"

$workflowCommit = git rev-parse HEAD
"WORKFLOW_COMMIT=$workflowCommit"

git push origin master
```

不要加入 `AGENTS.md`、`CODEX_HANDOFF.md` 或任何 `RELEASE_*_STEPS.md` 文件。

## 2. 等待这个 master 提交的 CI 成功

```powershell
$ciUri = "https://api.github.com/repos/wu165165774-pixel/firstai/actions/workflows/ci.yml/runs?branch=master&event=push&per_page=10"

(Invoke-RestMethod `
  -Uri $ciUri `
  -Headers @{
    Accept = "application/vnd.github+json"
    "User-Agent" = "NovelForge-release-check"
  }).workflow_runs |
  Where-Object { $_.head_sha -eq $workflowCommit } |
  Select-Object -First 1 name, head_sha, status, conclusion, html_url
```

如果暂时没有输出，等待约一分钟后重新查询。必须看到：

```text
status     = completed
conclusion = success
```

## 3. CI 成功后，从 master 手工发布既有 tag

不要重跑旧失败 run。打开 GitHub：

```text
Actions -> Release -> Run workflow
Use workflow from: master
Existing v-prefixed tag to package: v1.0.0
```

然后点击 `Run workflow`。

如果已经安装并登录 GitHub CLI，也可以执行：

```powershell
gh workflow run release.yml `
  --ref master `
  -f tag=v1.0.0
```

## 4. 查询手工 Release 结果

```powershell
$releaseUri = "https://api.github.com/repos/wu165165774-pixel/firstai/actions/workflows/release.yml/runs?event=workflow_dispatch&per_page=10"

(Invoke-RestMethod `
  -Uri $releaseUri `
  -Headers @{
    Accept = "application/vnd.github+json"
    "User-Agent" = "NovelForge-release-check"
  }).workflow_runs |
  Where-Object { $_.head_branch -eq "master" } |
  Select-Object -First 1 name, event, head_sha, status, conclusion, html_url
```

把 CI 或 Release 查询结果发给 Codex。

