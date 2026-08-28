# v1.0.0 Hosted Release 证据封板

正式 `v1.0.0` tag 已发布并保持不可变。本步骤只把发布成功证据提交到 master，不移动、不删除、不强推 tag。

## 1. 提交 5 个证据文件

```powershell
git add -- `
  data/sprint10e_acceptance.json `
  docs/CHANGELOG.md `
  docs/CURRENT_IMPLEMENTATION.md `
  docs/operations/RELEASE.md `
  docs/sprints/Sprint10E.md

git diff --cached --check
git status --short

git commit -m "docs: record v1.0.0 hosted release evidence"

$evidenceCommit = git rev-parse HEAD
"EVIDENCE_COMMIT=$evidenceCommit"

git push origin master
```

不要加入 `AGENTS.md`、`CODEX_HANDOFF.md` 或任何 `RELEASE_*_STEPS.md` 文件。

## 2. 确认 tag 没有变化

```powershell
git rev-parse "v1.0.0^{commit}"

git ls-remote --tags origin `
  "refs/tags/v1.0.0" `
  "refs/tags/v1.0.0^{}"
```

解引用提交必须仍为：

```text
f8e49e483d8015d8296dc9358c43ee4588da2516
```

## 3. 查询证据提交的 master CI

```powershell
$ciUri = "https://api.github.com/repos/wu165165774-pixel/firstai/actions/workflows/ci.yml/runs?branch=master&event=push&per_page=10"

(Invoke-RestMethod `
  -Uri $ciUri `
  -Headers @{
    Accept = "application/vnd.github+json"
    "User-Agent" = "NovelForge-release-check"
  }).workflow_runs |
  Where-Object { $_.head_sha -eq $evidenceCommit } |
  Select-Object -First 1 name, head_sha, status, conclusion, html_url
```

如果暂时没有输出，等待约一分钟后重新查询。把结果发给 Codex。

