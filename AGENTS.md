# NovelForge AGENTS.md

## Communication
- Work and report in Chinese.
- Be engineering-complete: explain changes, verification, and remaining work.
- Prefer repository inspection and tests over asking unnecessary questions.

## Environment
- Repo root: `D:\AI\novel-ai`
- Host: Windows PowerShell.
- Use `docker-compose`, not `docker compose`.
- Containers: `novelforge-backend`, `novelforge-worker`, `novelforge-ollama`.
- Backend: host `18080` -> container `8000`.
- Ollama: `http://ollama:11434`.
- Text models: DeepSeek only (read `DEEPSEEK_MODEL`); no Qwen generation,
  review, comparison runs, or project iterations. The user's current policy
  supersedes the historical Sprint 08A.5 Qwen defaults.
- Retrieval embedding: `qwen3-embedding:0.6b` only; not a text model.
- GPU: RTX 4070 SUPER 12 GB; GPU inference is already working.

## Workflow rules
1. Inspect `git status --short`, HEAD/tag, source, and tests before editing.
2. Preserve existing architecture unless concrete tests/runtime evidence require a change.
3. Prefer focused fixes over broad refactors.
4. Run focused tests, then full regression, Compose validation, and `git diff --check`.
5. LF -> CRLF warnings are acceptable when `git diff --check` exits 0.
6. Never claim PASS without actual command output.
7. Do not create release tags or publish before full acceptance passes. For Roadmap 2.1, the project owner has explicitly authorized the documented staged local provenance commits needed before formal 10E and Hosted CI can be verified. Keep those commits local until separately authorized to push, tag, or release.
8. Do not delete acceptance/database data merely to make tests pass.

## Released planning architecture
Stable chain:
`Novel Project -> Story Bible -> Novel Plan -> Story Arc -> Chapter Plan`

- Novel Plan: immutable revisions, optimistic concurrency, Project/Bible source revisions.
- Story Arc: independent persisted entity with stable `arc_id`; unique `(novel_id, volume_number, arc_number)`; Project/Bible/Plan source revisions.
- Chapter Plan: independent persisted entity; unique `(novel_id, chapter_number)`; stores `arc_id`.
- `chapter_plans` must NOT physically store `volume_number` or `arc_number`; those are derived from Story Arc by JOIN.
- `is_stale` is based on source revision mismatch.

## Sprint 08A.5 rules
Sprint 08A.5 introduced Planner Agent + structured planning; current text
generation uses DeepSeek under the user's newer model policy.

Critical boundary:
- `/planner/generate` returns a validated candidate only.
- It MUST NOT persist Novel Plan / Story Arc / Chapter Plan.
- Response keeps `persisted = false`.
- Persistence must continue through existing domain POST/PUT APIs.
- Do NOT add Planner persistence tables in this Sprint.

Targets:
- `novel_plan`
- `story_arc`
- `chapter_plan`

Defaults:
- provider `deepseek`
- model from `DEEPSEEK_MODEL`
- reasoning effort `medium`

Stale gates:
- Novel Plan candidate generation may run when current Novel Plan is stale.
- Story Arc candidate generation requires fresh Novel Plan.
- Chapter Plan candidate generation requires fresh Novel Plan and fresh selected Story Arc.
- Violations remain HTTP 409.

Fixed coordinates:
- Story Arc generation must preserve requested `volume_number` and `arc_number`.
- Chapter Plan generation must preserve requested `arc_id` and `chapter_number`.

Read `CODEX_HANDOFF.md` before changing Sprint 08A.5.
