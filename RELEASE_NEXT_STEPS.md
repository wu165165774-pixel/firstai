# NovelForge v1.0.0 后续发布步骤

当前阶段只提交 CI 修复并推送 `master`。在 Hosted CI 成功之前，不要推送 `v1.0.0` tag。

## 第一步：暂存指定的 9 个文件

在 `D:\AI\novel-ai` 中执行：

```powershell
git add -- `
  .github/workflows/ci.yml `
  .github/workflows/release.yml `
  backend/app/release_engineering/service.py `
  backend/tests/test_release_engineering.py `
  data/sprint10e_acceptance.json `
  docs/CHANGELOG.md `
  docs/CURRENT_IMPLEMENTATION.md `
  docs/operations/RELEASE.md `
  docs/sprints/Sprint10E.md

git diff --cached --check
git status --short
```

`AGENTS.md`、`CODEX_HANDOFF.md` 和本文件 `RELEASE_NEXT_STEPS.md` 应继续显示为未跟踪文件，不要把它们加入提交。

## 第二步：创建修复提交

```powershell
git commit -m "ci: fix hosted workflow context validation"

$releaseCommit = git rev-parse HEAD
$releaseCommit
```

## 第三步：确认远端没有 v1.0.0 tag

```powershell
$remoteV1 = @(
  git ls-remote --tags origin `
    "refs/tags/v1.0.0" `
    "refs/tags/v1.0.0^{}"
)

if ($LASTEXITCODE -ne 0) {
  throw "Unable to verify remote tag"
}

if ($remoteV1.Count -gt 0) {
  $remoteV1
  throw "Remote v1.0.0 already exists; stop here"
}
```

如果这里抛出 `Remote v1.0.0 already exists`，立即停止并把输出发给 Codex。

## 第四步：把本地 tag 移到新提交

仅在第三步确认远端没有该 tag 后执行：

```powershell
git tag -d v1.0.0

git tag -a v1.0.0 `
  -m "NovelForge v1.0.0" `
  $releaseCommit

$headCommit = git rev-parse HEAD
$tagCommit = git rev-parse "v1.0.0^{commit}"

"HEAD=$headCommit"
"TAG=$tagCommit"

if ($headCommit -ne $tagCommit) {
  throw "v1.0.0 does not point at HEAD"
}
```

## 第五步：只推送 master

```powershell
git push origin master
```

此时不要运行 `git push origin v1.0.0`。

## 第六步：查询本次 Hosted CI

```powershell
$uri = "https://api.github.com/repos/wu165165774-pixel/firstai/actions/workflows/ci.yml/runs?branch=master&event=push&per_page=10"

(Invoke-RestMethod `
  -Uri $uri `
  -Headers @{
    Accept = "application/vnd.github+json"
    "User-Agent" = "NovelForge-release-check"
  }).workflow_runs |
  Where-Object { $_.head_sha -eq $releaseCommit } |
  Select-Object -First 1 name, head_sha, status, conclusion, html_url
```

如果暂时没有输出，等待约一分钟后重新执行第六步。

## 停止点

把第六步输出发给 Codex。只有状态明确为以下结果时，才进入 tag 发布：

```text
status     = completed
conclusion = success
```

在 Codex 确认之前，不要推送 `v1.0.0` tag。

