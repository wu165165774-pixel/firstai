# Node 22 CI 修复提交与重跑

在 `D:\AI\novel-ai` 执行以下命令。不要加入 `AGENTS.md`、`CODEX_HANDOFF.md` 或任何 `RELEASE_*_STEPS.md` 文件。

```powershell
git add -- `
  frontend/package.json `
  data/sprint10e_acceptance.json `
  docs/CHANGELOG.md `
  docs/CURRENT_IMPLEMENTATION.md `
  docs/operations/RELEASE.md

git diff --cached --check
git status --short

git commit -m "ci: support Node 22 frontend tests"

$releaseCommit = git rev-parse HEAD
"RELEASE_COMMIT=$releaseCommit"
```

确认远端仍没有正式 tag：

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

把尚未推送的本地 tag 移到新提交，然后只推送 master：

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

git push origin master
```

查询新提交对应的 Hosted CI：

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

如果查询暂时无输出，等待约一分钟后重新执行查询。把结果发给 Codex。

在 CI 明确显示 `completed / success` 前，不要执行 `git push origin v1.0.0`。

