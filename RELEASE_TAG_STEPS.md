# 推送 v1.0.0 tag 并查询 Release

本地 HEAD 与 `v1.0.0` 已确认同时指向通过 Hosted CI 的提交：

```text
f8e49e483d8015d8296dc9358c43ee4588da2516
```

在 `D:\AI\novel-ai` 执行：

```powershell
$releaseCommit = git rev-parse HEAD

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

git push origin v1.0.0

if ($LASTEXITCODE -ne 0) {
  throw "v1.0.0 tag push failed"
}
```

查询 Release workflow：

```powershell
$releaseUri = "https://api.github.com/repos/wu165165774-pixel/firstai/actions/workflows/release.yml/runs?event=push&per_page=10"

(Invoke-RestMethod `
  -Uri $releaseUri `
  -Headers @{
    Accept = "application/vnd.github+json"
    "User-Agent" = "NovelForge-release-check"
  }).workflow_runs |
  Where-Object { $_.head_sha -eq $releaseCommit } |
  Select-Object -First 1 name, head_sha, status, conclusion, html_url
```

如果暂时没有输出，等待约一分钟后重新查询。把查询结果发给 Codex。

不要修改或强制重推已经上传的正式 tag。

