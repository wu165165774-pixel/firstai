# Changelog

- Added optional book-revision coordinator Worker identity via `NOVELFORGE_BOOK_REVISION_COORDINATOR_WORKER_ID`. The identity is carried only in internal idempotency keys, private lease tokens, errors, and poll logs; SQLite compare-and-swap remains the cross-node ownership gate, with regression coverage for two-node contention.

- Added optional book-revision coordinator Worker identity via `NOVELFORGE_BOOK_REVISION_COORDINATOR_WORKER_ID`. The identity is carried only in internal idempotency keys, private lease tokens, errors, and poll logs; SQLite compare-and-swap remains the cross-node ownership gate, with regression coverage for two-node contention.

- Added configurable frozen Edition layout controls. The create request can freeze A4/A5/Letter page size, font family, font size, margins, line spacing, first-line indentation, alignment, chapter page breaks, and an optional table of contents. DOCX, EPUB, Markdown, and ZIP metadata render the same frozen layout, and explicit layouts are covered by the v3 payload seal; complex templates, headers/footers, and advanced pagination remain future work.
- Fixed bounded coordinator-worker scans so active waiting leases are skipped without starving later ready coordinators; each poll now walks `updated_at + coordinator_id` keyset pages up to 5000 rows while still advancing at most the configured batch size. Real SQLite cursor coverage and a 503-active-waiting pressure regression cover work beyond the first 500-row page.
- Added a fail-closed regression for the coordinator worker's 5000-row per-poll scan ceiling, preventing pathological backlogs from making one scheduler tick unbounded.
- Added an opt-in `book-revision-worker` Compose profile and reusable coordinator scheduler. It polls explicitly authorized, durable coordinators in fair update order, advances at most one action per coordinator per poll, skips active waiting/running leases, and resumes only expired coordinator leases through the existing authorization/source/revision gates. The worker never creates authorizations, enqueues Workflows, imports or accepts Manuscripts, and refuses to initialize branch storage until the novels schema is current.
- Added durable lease heartbeats for long-running Book Revision Action Coordinator steps. While a nested post-acceptance action is executing, a bounded async heartbeat renews the coordinator row lease without changing its optimistic revision; if renewal loses the compare-and-swap, the request fails closed and the next attempt can safely recover after expiry. Added a short-lease regression proving a slow step remains owned through completion.
- Added schema v8 durable Book Revision Action Coordinator. A coordinator freezes a dedicated authorization, assessment/plan digests, accepted-source fingerprint, ordered action allowlist, and bounded attempts; cross-request `GET/POST .../coordinators` plus `/advance` persist revision, lease, one-step checkpoints, retries, and blockers. Browser/request interruption is recoverable, authorization or source scope drift and concurrent leases fail closed, and the coordinator never enqueues, imports, or accepts Manuscript. The Edition workbench exposes explicit start/continue-one-step controls.
- Added optional frozen PNG/JPEG cover binaries to R7 Book Editions without a table migration. The create request accepts at most 5 MB, public Edition responses expose only media type/extension/length/hash/alt text, and the private bytes are bound to a v2 payload seal. ZIP includes the original cover and reader Markdown reference, DOCX embeds it through an image relationship, and EPUB publishes it as the package cover image. All formats revalidate type, length, hash, bytes, and seal before delivery; corrupt or seal-less cover payloads fail closed. The Edition workbench now validates, previews by filename, removes, and submits an optional cover, while the Nginx `/api/` route explicitly admits the bounded base64 JSON request with an 8 MB body limit.
- Added a dedicated, revocable R7 Book Revision action authorization scope in schema v7. Grants are limited to one branch, current assessment digest, current action-plan digest, ordered action allowlist, and a timezone-aware expiry capped at 24 hours. Authorized execution records the authorization ID/revision in the existing batch ledger, rechecks authorization before each step, remains fail-closed after revoke/expiry/scope drift, and never authorizes Manuscript acceptance. The Edition workbench can create a one-hour scope, execute it, list it, and revoke it while retaining the existing manual-confirmation path.
- Added deterministic title and copyright-page layout from frozen Edition publication metadata. Reader Markdown now carries subtitle, author, and copyright information; DOCX emits title/copyright pages with page breaks; EPUB emits title/copyright XHTML resources, navigation entries, manifest items, and spine order. Empty publication metadata keeps only a title page and never invents copyright text.
- Added a hidden v1 payload seal to newly frozen Book Editions without a table migration. ZIP, DOCX, and EPUB exports now validate the complete frozen payload, accepted正文 hashes, and frozen Book Review chapter coordinates before returning bytes; legacy Editions without a seal fall back to review-coordinate reconciliation. Malformed JSON and removed chapters fail closed with a generic HTTP 500 integrity response. Added a deterministic 24-chapter, roughly 700,000-character cross-format regression plus damaged-payload coverage.
- Added append-only retry attempts and cross-request per-chapter checkpoints for R7 post-acceptance actions. Failed or interrupted Fact Projection and Story State retry/replay attempts retain `processing`/failed audit evidence, persist chapter outcomes after each chapter, and a new retry resumes only unresolved chapters while completed/no-change/not-required chapters are not repeated.
- Added a 15-minute processing lease for post-acceptance actions. A fresh retry key observes an active attempt instead of starting a concurrent projection; an expired attempt is closed with an auditable blocker before checkpoint takeover.
- Renewed post-acceptance action leases on every persisted single-action and batch checkpoint. The hidden heartbeat supersedes the immutable creation time for concurrency and takeover checks, remains absent from API action results, and legacy ledger rows continue to fall back to `created_at` without a schema migration.
- Added a deterministic, read-only post-acceptance action plan endpoint and workbench panel. It orders Fact Projection, Story State projection, continuity recheck, Story State replay, and Book Review refresh with dependencies, chapter scope, and prior-attempt status; it never performs writes or authorization implicitly.
- Added an explicit, bounded post-acceptance batch executor at `.../post-acceptance-assessment/action-plan/execute`. The request must bind the current assessment digest, read-only plan digest, ordered action allowlist, and `confirm_plan=true`; each step refreshes the plan and reuses the existing single-action digest/source/lease/checkpoint gates. Failed or processing steps stop the batch, nested action rows remain auditable, and Manuscript acceptance is never performed.
- Changed the R7 workbench action key policy so the first request remains stably idempotent, failed attempts allocate deterministic `retry:N` keys, and completed attempts remain idempotently readable instead of being re-executed.
- Bound cross-assessment checkpoint reuse to a hidden accepted-source fingerprint; a refreshed assessment can resume safely when chapter IDs/revisions/hashes are unchanged, while source changes never inherit old progress.
- Hardened R7 multi-chapter post-acceptance actions with per-chapter status recording. Fact Projection and Story State retry/replay actions now continue after an individual chapter failure, persist `failed`/`blocked` chapter outcomes and blockers, and remain fail-closed at the action level; the workbench summary reports both failed and blocked chapter counts.
- Improved the R7 action history panel to show the first blocker messages alongside multi-chapter completion summaries, so failed recovery actions remain actionable after reload.
- Extended the R7 revision branch workspace with explicit post-acceptance action controls and audit history. Recommended `refresh_book_review`, projection retries, continuity recheck, and Story State replay actions are executable only with the current `assessment_digest`; stable per-branch/assessment/action idempotency keys and reloadable action history make multi-chapter outcomes visible as completed/failed chapter counts. No action auto-accepts Manuscript or bypasses existing projection/replay gates.
- Added a read-only R7 post-acceptance assessment for Book Revision Branches at `GET /api/v1/novels/{novel_id}/book-review/revision-branches/{branch_id}/post-acceptance-assessment`. It compares frozen accepted sources with current Manuscript revisions, identifies pending branch candidates and external accepted changes, reports Fact Projection and Story State outbox status, and exposes continuity/replay ranges plus recommended controlled actions. The assessment is fail-closed and never enqueues, accepts, reprojects, replays, or mutates authority.
- Tightened R7 manuscript review context. Chapter list/detail responses expose the read-only latest candidate Workflow binding; the manuscript reader labels book-revision versus ordinary candidates and shows bounded first-change snippets against the accepted baseline. Accepting a book-revision candidate never advances unrelated full-book orchestration, while ordinary orchestration advances only when its current step exactly matches the accepted manuscript chapter, candidate revision, and source Workflow run.
- Added read-only Workflow bindings to R7 revision task status. Workflow summaries expose only `generation_target`, branch ID, and task ID; the Edition workspace correlates the latest run, preserves the expanded branch across reloads, displays queued/running/resumable/failed/import-ready state, and reuses the existing explicit Manuscript import action without exposing frozen request metadata or changing authority.
- Added safe execution for ready R7 book revision tasks through the existing asynchronous Chapter Workflow queue. The enqueue route is branch/task bound and idempotent; Worker Grounding and Manuscript import both revalidate the frozen Project/planning revisions and accepted Manuscript revision/hash, while import and acceptance remain explicit and no projection occurs before acceptance.
- Changed revision execution-plan UI loading from workspace-wide N+1 requests to per-branch lazy loading with cached results and retryable failures.
- Added the first R7 book revision branch vertical slice. `POST /api/v1/novels/{novel_id}/book-review/revision-branches` creates a candidate-only, append-only branch bound to the exact Book Review snapshot, Project revision, accepted Manuscript revisions/hashes, planning revisions, and selected findings; deterministic impact analysis reports direct/downstream chapters, affected Arcs, continuity/fact-projection recheck ranges, Story State replay start, and planning refresh requirements. Idempotency, stale/conflict gates, list/detail reads, and finding selection UI are included; no正文, Canon, Memory, Temporal Graph, Story State, or Manuscript is mutated.
- Added an R7 Book Review finding handling ledger. Findings now have deterministic snapshot-bound IDs; explicit PATCH operations append optimistic-revision handling events for `open`, `acknowledged`, `resolved`, or `wont_fix`. Old snapshot records become stale, GET Book Review remains read-only, and author handling never changes machine review status or bypasses Edition freeze gates.

## Unreleased
- Added cross-format Edition export reconciliation coverage: ZIP, DOCX, and EPUB manifests must agree on chapter coordinates, titles, and frozen content hashes, while the generated document payloads are checked for the frozen chapter text and ZIP raw files are rehashed.
- Added typed Edition publication metadata for author, subtitle, description, publisher, language, and copyright notice. Metadata is frozen with the Edition without changing the schema version, remains backward-compatible for existing rows, and is emitted to ZIP `book.json`, DOCX core properties, and EPUB package metadata; basic frozen layout controls are now covered separately above.

- Added Edition-bound ZIP export at `GET /api/v1/novels/{novel_id}/editions/{edition_id}/export`. It reads only the frozen Edition payload, validates chapter coordinates/counts and content hashes, emits both reader Markdown and raw per-chapter text files for exact hash reconciliation, emits a source-bound manifest with snapshot token and frozen revisions, is byte-deterministic for repeated exports, and returns Edition identity headers. The existing current-authority `/export` route remains backward compatible.
- Added deterministic standard-library Edition-bound DOCX and EPUB exports at `/editions/{edition_id}/export/docx` and `/editions/{edition_id}/export/epub`. Both packages include the frozen Edition manifest, chapter order/titles, and accepted正文; EPUB keeps the required uncompressed `mimetype` entry first, and DOCX includes stable core metadata. Basic layout controls are now covered by the configurable Edition layout slice.
- Added the first R7 Book Edition freeze vertical slice. A passing, revision-bound Book Review can be frozen through `POST /api/v1/novels/{novel_id}/editions` into an append-only Edition containing accepted chapter content, hashes, planning revisions, Story Arc revisions, Workflow provenance, and the review snapshot. The request is token-bound, rechecks Project revision inside `BEGIN IMMEDIATE`, is idempotent for the same snapshot, and never writes Canon, Memory, Temporal Graph, Story State, Manuscript, or planning candidates. Added the “成书版本” workbench view and read/list APIs; Edition-bound DOCX/EPUB are now available in the same R7 slice.
- Added an opt-in romance benchmark fixture profile for cross-topic Qwen stability checks while keeping short/medium/long scenario coordinates stable; empty benchmark selections no longer silently run the default suite. Recorded `data/qwen_chapter_benchmark_romance_short_v2.json` as machine-only `review_required` evidence (1/3 scenes, state-change hard-gate failures, no authoritative writes).
- Calibrated romance fixture state-change evidence to natural relationship/revelation markers (`相信/信任`, `刻痕/改写`) without weakening length, future-information, or repetition gates; recorded `data/qwen_chapter_benchmark_romance_short_v3.json` as machine `pass` (3/3 scenes, 1581/1200 characters, overall 85, no authoritative writes). Human acceptance remains absent.
- Recorded the romance medium retest `data/qwen_chapter_benchmark_romance_medium_v1.json` as machine `pass` (3/3 scenes, 2769/2400 characters, overall 84, 27,190 tokens, no authoritative writes); this is cross-length machine evidence only.
- Added machine-score-free benchmark blind-review export and offline rating merge. `--blind-from-report` never calls the provider, `--merge-report` computes explicit machine-minus-human deltas from an existing artifact, and unknown sample IDs fail closed; recorded `data/qwen_chapter_benchmark_romance_short_v3_blind.json` as the first blind packet.

- Tightened the read-only chapter benchmark's Writer information boundary after Qwen evidence: `reserved_terms` remains available to the deterministic future-leakage validator but is removed from Writer-visible Scene Contract JSON and explicit marker fields. Added prompt-boundary regression coverage and recorded short/medium v5/v3 Compose retests; all reports remain candidate-only with no human acceptance implied.
- Recorded the long `qwen3:8b` boundary retest (`data/qwen_chapter_benchmark_long_v3.json`): 3/3 scenes, 5613/4800 non-whitespace characters, overall 84, no future-information hard-gate failure, and no authoritative writes. The report remains machine-only evidence; repeated prose and over-forward plot movement still require human calibration.
- Added a deterministic exact-repetition hard gate to the read-only benchmark: 80 repeated non-whitespace characters block a candidate at chapter or scene scope, while semantic similarity remains advisory. The clean fake-provider fixture and short Qwen v6 pass with the gate; retrospective inspection marks the prior long v3 artifact as containing a 441-character repeated passage, so it must not be treated as an unqualified machine pass under the new gate.
- Tightened the read-only chapter benchmark after real Qwen evidence: each scene now has a bounded three-call completion/continuation loop, explicit required/state-change evidence prompts, an abstract future-scene information boundary, and a deterministic 90% per-scene length hard gate. Short candidates can no longer receive a false `pass` from a clean model Review; reports expose the bound and ratio in metadata.
- Added a read-only `backend/app/benchmarks` chapter-quality benchmark vertical slice. Fixed short/medium/long Scene Contract fixtures run Draft/Review/Rewrite/Re-review in memory and emit auditable stage latency, token, validator, Committee/Quality Vector, review-required, and configured cost-estimate fields. Reports and samples enforce `persisted=false`/`writes_performed=false`; optional `HumanRating` values remain separate from machine scores and produce explicit calibration deltas. The CLI writes only an experiment JSON artifact and never Canon, Manuscript, Story State, or Orchestration state.
- Added the first R6 Orchestration Recovery Assessment at `GET /api/v1/novels/{novel_id}/orchestrations/{orchestration_id}/recovery`. It is revision-bound and fail-closed: it reports the current chapter, Workflow/Committee blockers, stale planning bindings, prior accepted checkpoint, affected following chapters, Arc Review requirement, and a recommended controlled action without mutating state. The matching `POST` endpoint only permits an assessment-approved `retry`, `advance`, or `resume`; successful actions append `orchestration_recovery_action` audit events, while candidate acceptance, plan refresh, and Arc Review remain separate domain actions. The production workbench displays the assessment and checkpoint evidence.
- Added the first read-only R6 Arc Review vertical slice at `GET /api/v1/novels/{novel_id}/arcs/{arc_id}/review`. It deterministically audits Arc/Chapter Plan freshness, accepted-only Manuscript coverage and source bindings, target/actual word counts, per-chapter Committee quality evidence and Critic failures, plus Story State due/overdue obligations; it returns `pass`, `review_required`, or `not_ready` with path-level findings and an optional optimistic `expected_arc_revision` guard. It does not mutate plans, Manuscripts, Canon, Story State, or Orchestration state.
- Added the first R6 Production Authorization vertical slice: `supervised` remains the default, while `authorized_auto` requires an explicit authorization ID/revision and timezone-aware expiry. Auto-accept now fails closed unless the completed Workflow, committee decision, hard gates, critic/story-state evidence, full quality vector thresholds, fresh grounding source revisions, and exact Manuscript candidate binding all match; blocked decisions remain `waiting_for_acceptance` with audit events, and successful acceptance reuses Manuscript projection boundaries while recording authorization and quality evidence.
- Added the R6 authorization lifecycle update route: supervision can be granted automatic production, active authorization can be rotated only with a strictly increasing authorization revision and future timezone-aware expiry, and every grant/update is append-only audited without changing candidate, accepted Manuscript, or Story State data.
- Bound queued Workflow attempts to the exact production authorization snapshot; revocation/regrant or rotation cannot retroactively authorize a candidate generated under a different authorization, and blocked imports retain an auditable fail-closed reason.
- Added Story State obligation Grounding and Committee enforcement: current-chapter foreshadow, question, and thread due/overdue issues are injected into full and scene-scoped Writer/Critic context; overdue items without a matching proposal become deterministic hard gates, high-importance resolution overdue items fail closed to `review_required`, and due-window items remain advisory. Planned obligations remain separate from occurred state, and projects without a Story State plan use an explicit non-blocking `no_plan` mode.
- Added targeted Critic re-review after scene-scoped rewrites: only the affected specialists are called again, protected quality dimensions are carried forward, and any threshold regression fails closed to `review_required` with explicit regression evidence.
- Added cross-chapter orchestration quality metrics with cumulative Critic calls, failures, prompt/completion/total tokens, latency, and configurable input/output price estimates; summaries and the workbench expose `quality_metrics` without treating estimates as billing or allowing any Canon write.
- Added deterministic importance-based Critic routing for full-book orchestration: configured full committees remain the default, while routine chapters can use a configured core set and first/last/Story Arc-boundary or explicitly listed chapters use the full committee; every request records the selected route.
- Extended hybrid Critic configuration through the full-book Orchestration and workbench, including per-Workflow token hard budgets, preflight reservation, cumulative usage/latency audit, fail-closed budget exhaustion, and deterministic `rewrite_scope` impact boundaries consumed by Rewrite and shown in the run inspector.
- Added the first hybrid Review Committee vertical slice with independently routed Continuity, Character, Plot, Emotion, Pacing, Prose, and Originality Critic Agents, strict JSON evidence contracts, per-critic provider/model/token/latency/prompt provenance, bounded timeouts, and fail-closed `review_required` handling; deterministic mode remains the default and no Critic/Judge path writes Canon.
- Added Dynamic Story State schema v2 with immutable accepted-only ChapterStateDelta/NovelStateSnapshot replay, a recoverable Manuscript-acceptance outbox, exact evidence and Canon-entity validation, accepted-revision replacement/revalidation, read APIs, and fail-closed Chapter Grounding.
- Added immutable StoryStatePlan registries derived from an accepted full-book Global Director, including canonical character alignment, narrative threads, foreshadow/payoff windows, narrative-question windows, idempotent recovery, and deterministic due/overdue obligation reports.
- Added a strict Review `story_state_proposal` contract for evidence-backed CharacterState, directional RelationshipState, Foreshadow, Narrative Question, and Thread changes; accepted projection derives before-values from the prior Snapshot and enforces plan windows/state machines before committing.
- Added the first deterministic Scene Engine vertical slice: Chapter Plan scene beats compile into stable Scene Contracts with exact word budgets, POV/participants/location, rhythm, objectives, conflict/reveal, turning point, opening/exit state, and required state changes; Chapter Grounding now carries the contracts without allowing direct prose or Canon writes.
- Added deterministic Scene Contract validation for explicit POV/location/participant markers, required and forbidden terms, future-scene leakage, state-change evidence, and closing-state markers; segmented drafting now retries only the failing scene within a bounded budget and commits a candidate only after validation.
- Added append-only workflow scene revision persistence with stable IDs, candidate hashes, validation evidence, restart-safe read APIs, and idempotent finalize behavior; scene candidates remain separate from Manuscript revisions and Canon projection.
- Added the first deterministic Review Committee/Quality Vector layer: model ReviewReport issues are normalized into critic findings, latest Scene Contract retry results become blocking hard-gate findings, and each review round records a pass/targeted-rewrite/review-required decision plus a scoped rewrite plan without mutating prose or Canon.
- Added a replayable seven-dimension Critic Panel adapter that maps deterministic gate evidence to Continuity, Character, Plot, Emotion, Pacing, Prose, and Originality scores/findings without introducing extra model calls or authoritative writes.
- Added cross-Workflow scene checkpoint recovery: exact parent lineage and Chapter Plan/source-digest matching select the longest contiguous validated scene prefix, resumable segmented-draft runs continue at the next scene, explicit scene ID/order overrides are supported, and checkpoint provenance remains audit-only.
- Added a restart-persistent, non-authoritative Blueprint candidate workspace with two-stage Story Bible/Novel Plan generation, candidate-context planning, optimistic operation leases, strict idempotency and ownership, source staleness, event history, deterministic requirement evidence, and explicit zero-write separation from authoritative planning.
- Added recoverable aggregate Blueprint acceptance that rebinds Novel Plan to the newly accepted Story Bible revision, reuses existing domain acceptance services, records candidate digests for crash-safe retries, gates unresolved requirements, and prevents duplicate or concurrent authoritative writes.
- Added Story Bible entity alignment inside aggregate acceptance and deterministic Novel Plan character-reference rebinding; unresolved candidate references now fail closed before Novel Plan persistence.
- Added a structured Blueprint review workspace with resumable run navigation, Story Bible and Novel Plan cards, requirement coverage confirmation, audit events, aggregate acceptance controls, and Quick Create handoff that no longer accepts Story Bible prematurely.
- Added optimistic Blueprint candidate editing with structured author forms, strict schema and cross-candidate character-reference validation, deterministic coverage recalculation, edit audit metadata/events, and zero authoritative writes before aggregate acceptance.
- Added deterministic Blueprint requirement coverage v2 with forbid/require/preference intent parsing, subject and polarity evidence, cross-requirement and candidate conflict gates, metadata exclusion, evidence excerpts, and explicit legacy-report revalidation.
- Added independent append-only Blueprint Candidate revisions with legacy workspace baselines, owner-scoped history/detail/diff APIs, deterministic downstream impact, complete or partial restore-as-new-version semantics, acceptance impact analysis, and structured UI review without authoritative planning writes.
- Added non-blocking Blueprint semantic coverage advisory using bounded embedding cosine matches for unresolved requirements; reports explicitly preserve deterministic hard-gate status and all Run/Candidate/authoritative revisions.
- Started R2 with a candidate-only deterministic full-book compiler that allocates exact Volume/Arc/Chapter coordinates and word budgets, eight global story stages, and a non-uniform per-chapter Narrative Rhythm with terminal build/tension/climax/aftermath/release visualization.
- Added append-only full-book Compilation artifacts with an independent cN revision, optimistic Run concurrency, Candidate revision binding, explicit stale detection, restart-persistent UI recovery, and zero authoritative Arc/Chapter writes.
- Added a typed `global_story_director_v1` initial control plan inside each compilation, covering mainline/conflict/question, climax coordinates, plot and character milestones, foreshadow windows, stage emotion/rhythm directives, and fail-closed coordinate validation without pretending runtime Story State exists.
- Added recoverable Blueprint Story Arc batches using internal candidate Bible/Plan grounding, fixed compilation coordinates and chapter ranges, append-only per-coordinate attempt revisions, leases, retryable failures, stale propagation, UI progress, and zero authoritative Story Arc writes.
- Added recoverable Blueprint Chapter Plan batches gated by ready Arc candidates, with deterministic temporary candidate Arc IDs, candidate Bible/Plan/Arc/prior-Chapter grounding, fixed chapter/word/stage/rhythm contracts, scene/state-change gates, append-only retries, UI progress, and zero authoritative Chapter Plan writes.
- Added a read-only full-book Blueprint validator with explainable path-level issues and hard gates for stale sources, complete Arc/Chapter coordinate coverage, revision binding, word budgets, Director contracts, scene/state changes, coverage conflicts, and candidate-only persistence boundaries.
- Added append-only Story Arc and Chapter candidate review histories with author edits, per-coordinate field diffs, restore-as-new-revision behavior, explicit Chapter invalidation after Arc revision changes, and structured Blueprint Studio review controls.
- Added recoverable full-book Blueprint acceptance that reuses all authoritative domain services, rebinds candidate character/location/Arc references, checkpoints each accepted Arc/Chapter by candidate digest, reconciles writes after checkpoint failure, prevents duplicates, and exposes a validator-gated one-click UI action.
- Added a typed Book Brief view and optimistic-concurrency update API over Novel Project, including outline readiness/advisory fields, chapter-count estimation, non-destructive metadata merging, and downstream stale behavior without writing authoritative planning candidates; Quick Create now saves this contract before generation, only requires a story idea plus target word count, and exposes optional audience, POV, chapter-length, and ending constraints.
- Adopted the Automatic High-quality Novel Roadmap 2.1, centered on Book Brief, full-book Blueprint, Director layers, Dynamic Story State, Scene Engine, Critic Committee, Quality Judge, autonomous production, and book-level editions.
- Added Quick Create with review-only Story Bible generation, explicit Story Bible acceptance/entity alignment, followed by review-only Novel Plan generation.
- Added a reviewed Auto Planning Wizard that creates one Story Arc and a deterministic Chapter Plan range, then optionally starts a range-scoped Novel Orchestration without bypassing planning acceptance.
- Added bounded structured-output regeneration for Story Bible and Planner candidates while preserving `persisted=false`, source revisions, fixed coordinates, and strict schema validation.
- Added request-scoped Provider connection tests for Ollama, OpenAI-compatible, and Anthropic protocols without persisting credentials or changing Workflow configuration.
- Improved Orchestrator recovery for resumable Workflow Runs and exposed safe production synchronization/retry behavior in the workbench.
- Hardened Chapter Workflow grounding and generation with accepted-ending continuity, scene-beat segmented drafting, deterministic scene contracts, repetition/overlap cleanup, plan-boundary checks, and auditable fail-safe results.
- Replaced duplicated historical implementation snapshots with a current `v1.0.0` plus post-release development status and marked the pre-1.0 Roadmap as historical.
- Fixed Hosted Release checksum verification to append and verify every `SHA256SUMS` member from the `dist` directory; the immutable `v1.0.0` tag then completed its manual Hosted Release rerun with all three assets published.

## v1.0.0

- Added a fail-closed release-readiness contract and `go-no-go` CLI that aggregate required acceptance evidence while keeping local release admission distinct from pending Hosted CI/Release distribution.
- Added a real local-Qwen product journey drill covering Project/Story Bible/Canon alignment, candidate-only Planner generation, explicit planning acceptance, idempotent async Workflow, quality gate, explicit Manuscript acceptance, fact projection, deterministic export, restart durability, and user-scope isolation.
- Promoted the five application/package identities to `1.0.0` without changing schema v1 or the released planning, manuscript, plugin, authentication, deployment, or dependency boundaries.
- Recorded a 15/15 local release drill and post-CI-fix verification with 535/535 Backend tests, 21/21 Frontend tests, complete real-Qwen journey evidence, deterministic export, and `local_decision=go`; Hosted distribution remains pending until CI and GitHub Release actually succeed.
- Replaced invalid job-level `runner.temp` expressions in Hosted CI/Release with isolated Ubuntu temporary paths and made release validation reject this pre-job workflow failure mode; corrected the Frontend test command to use Node 22's `--experimental-test-isolation` spelling.

## v1.0.0-rc.2

- Locked the accepted Backend Linux/Python runtime to 34 exact distributions and made Docker/CI install from the lock with `pip check` instead of resolving broad project ranges.
- Pinned Python, Node, Nginx, Ollama, and every GitHub Action to immutable SHA-256 or commit references; added automated lock, integrity, and mutable-reference release gates.
- Added a machine-readable schema-aware upgrade/rollback matrix, fail-closed compatibility assessment CLI, isolated RC1 rollback probe, and dependency update runbook.

## v1.0.0-rc.1

- Changed Backend, Frontend, and Ollama host-port defaults to loopback-only bindings and disabled Backend debug mode by default.
- Added a startup deployment-security gate that rejects unauthenticated or debug-enabled non-loopback exposure unless the operator explicitly accepts the risk.
- Added baseline Nginx browser security headers, repository-level deployment contract tests, live binding/header verification, and Backend Python package version identity to the release gate.

## v0.16.0-alpha.2

- Added an opt-in trusted local plugin runtime with Manifest v2 entry-point SHA-256 verification, single-read verified source execution, explicit permission admission, and default-off Compose configuration.
- Added capability-scoped, plugin-namespaced transactional extension registration plus sealed activation contexts, synchronous/asynchronous lifecycle hooks, reverse-order rollback, and sanitized failure states.
- Integrated activation and guaranteed teardown into Backend and Worker lifecycles, including startup cancellation and worker failure, while retaining Manifest v1 as catalog-only and exposing no upload, remote-install, or hot-reload API.

## v0.16.0-alpha.1

- Added a versioned, strict plugin manifest contract with explicit capabilities, permissions, entry point metadata, Plugin API compatibility, and inclusive/exclusive Core SemVer bounds.
- Added deterministic read-only plugin discovery, exact environment allow-list enablement, duplicate/missing/incompatible fail-closed validation, and an administrator-only catalog API.
- Mounted the operator-managed plugin root read-only in Backend and Worker while intentionally keeping third-party code execution and upload/install APIs disabled for this phase.

## v0.15.0-alpha.38

- Added PR/push CI for full Backend regression, Frontend test/build verification, portable Compose validation, and all production image builds.
- Added tag-gated release automation that produces a deterministic verified source archive, a three-image archive, `SHA256SUMS`, Actions artifacts, and a GitHub Release.
- Added fail-closed Backend/Frontend/lock/tag/acceptance version validation, artifact member manifests, independent verification, and tamper rejection.
- Replaced the host-specific Backend Compose context with `./backend` and documented backup-gated upgrades, schema-aware rollback, and local release rehearsal.

## v0.15.0-alpha.37

- Added deterministic, in-memory novel ZIP exports containing current Project, Story Bible, entity registry, Novel Plan, Story Arcs, Chapter Plans, and accepted Manuscript only.
- Added a versioned manifest with per-member byte counts and SHA-256 hashes, accepted-source revision provenance, and an out-of-band manifest checksum response header.
- Added optimistic snapshot conflict detection, accepted-content integrity validation, strict novel/user isolation, and candidate Manuscript exclusion.
- Added an authenticated workbench download action and a production HTTP export drill that verifies every member and repeat-download determinism without retaining temporary archives.

## v0.15.0-alpha.36

- Added explicit schema version 1 contracts for all five authoritative SQLite databases, covering complete business table, column, and named-index sets.
- Added read-only status, backup-gated offline upgrade, strict verification, per-authority migration ledgers, fixed checksums, and idempotent reruns.
- Added historical schema bootstrap, transactional per-database rollback, incomplete-schema and tampered-ledger rejection, and newer-database fail-closed startup guards.
- Added a PowerShell maintenance workflow that rehearses migration on an isolated restored copy before upgrading production authorities.

## v0.15.0-alpha.35

- Added an offline multi-store backup CLI for the five authoritative SQLite databases and two FAISS index/mapping pairs.
- Added strict manifests with SHA-256, SQLite integrity/schema metadata, load-tested FAISS dimension/count metadata, and explicit rebuild state.
- Added fail-closed path/layout validation, backup verification, dry-run-by-default restore, and new-directory-only recovery without in-place production overwrite.
- Added a manifest-last finalization fallback for Windows bind mounts that reject atomic directory replacement.
- Added backup/restore operator documentation and focused tests while centralizing the Backend application version.

## v0.15.0-alpha.34

- Added configurable OpenAI, Anthropic Claude, and Alibaba Cloud Model Studio/DashScope chat Provider adapters without changing business-layer contracts.
- Added async non-streaming and SSE streaming mappings, token usage normalization, model overrides, and bounded non-billable Models API health probes.
- Registered honest cloud capabilities and configuration state in the Provider catalog while keeping API keys and endpoints out of responses and logs.
- Added official Anthropic SDK dependency, empty-key environment examples, 14 Provider-focused tests, full backend/frontend regression, and local Qwen availability verification.

## v0.15.0-alpha.33

- Added a revisioned Prompt catalog with deterministic current/explicit revision resolution for Agent, Consistency, and Memory prompt identities.
- Recorded trusted system-prompt and fully assembled provider-visible request SHA-256 provenance without exposing prompt content.
- Propagated prompt provenance through Agent and Planner results, persisted Workflow step metadata, Consistency analysis responses, and extracted Memory metadata.
- Replaced client/provider-supplied provenance at the Agent boundary so audit identity cannot be forged through request or response metadata.
- Displayed selected Prompt revisions in Planner candidate and Workflow inspector views, with backend/frontend regression and real Qwen candidate-only acceptance.

## v0.15.0-alpha.32

- Added a backward-compatible Provider catalog that reports capabilities and distinguishes registered, configured, and currently available states.
- Added explicit, bounded, concurrent health probes with sanitized errors and no secret or endpoint disclosure.
- Made local Qwen endpoint/model and DeepSeek endpoint/model/key configuration authoritative; fixed the DeepSeek settings attribute mismatch and zero-temperature handling.
- Added Provider/Model catalog selection to the Vue Workflow form with configuration and live availability labels plus an offline fallback.
- Added Provider-focused backend and frontend coverage, real Ollama catalog acceptance, and production frontend image verification.

## v0.15.0-alpha.31

- Added opt-in Bearer authentication backed by operator-configured token-to-user and role mappings, with fail-closed validation when enabled.
- Bound declared request identity and existing Novel, Workflow Run, and Memory ownership to the authenticated user while hiding cross-user resources behind HTTP 404.
- Restricted global queue, Worker, dead-letter, operations, and Prometheus endpoints to the `admin` role and rejected unscoped project/Workflow listings.
- Added `/api/v1/auth/me`, OpenAPI Bearer security declarations, a public health exception, and a session-only workbench token input.
- Added Compose and `.env.example` configuration without committing secrets.

## v0.15.0-alpha.30

- Added Story Bible, Novel Plan, Story Arc, and Chapter Plan domain editors with structured fields, advanced JSON sections, revision display, and optimistic save semantics.
- Added local Qwen Planner candidate generation, editable candidate review, explicit acceptance, source revision display, and client-side stale/fixed-coordinate gates without bypassing backend validation.
- Added new Story Arc and Chapter Plan creation flows while keeping existing entities on their independent stable IDs and revisioned PUT APIs.
- Added a grounded single-chapter Workflow form that binds the exact fresh Chapter Plan revision and submits through the persistent async queue with idempotency and priority headers.
- Added deterministic planning payload/coordinate tests and async Workflow API tests, bringing the frontend suite to 14 tests.
- Fixed the frontend container healthcheck to use the explicit IPv4 loopback address and verified the production container reaches `healthy`.
- Verified real Qwen Novel Plan, Story Arc, and Chapter Plan candidate-only/accept flows plus direct stale propagation/repair and idempotent Workflow queueing through the Nginx workbench proxy.

## v0.15.0-alpha.29

- Added the Vue 3 creation workbench with user-scoped Project library, six-stage planning/production overview, and responsive desktop/mobile layouts.
- Added Chapter Plan, Workflow Run, and whole-novel Orchestration operations without bypassing freshness, quality, or human acceptance gates.
- Added Manuscript revision review, optimistic explicit acceptance, frozen fact display, per-sink projection checkpoints, and safe retry controls.
- Added a typed frontend API client, deterministic helpers, API/pure-function tests, and single-process Vue bundle verification.
- Added a reproducible Node/Vite-to-Nginx image, same-origin Backend proxy, SPA fallback, static caching, healthcheck, and Compose service on host port `18081`.
- Verified the retained 08D.3 Project through the workbench API surface, production Docker runtime, 8 frontend tests, and 434 backend regression tests.

## v0.15.0-alpha.28

- Froze reviewed candidate facts into immutable Manuscript revisions and atomically enqueued projection outbox items only when an approved revision was explicitly accepted.
- Added idempotent, checkpointed projection into Long-term Memory, FAISS Vector, and Temporal Graph with exact accepted-Manuscript provenance.
- Added retry, startup recovery, failed-sink repair, and safe retraction/reactivation when an accepted Manuscript revision is replaced or selected again.
- Added chapter-valid relationship, life-state, and location transition handling while keeping character belief isolated from world-state constraints.
- Added fact-projection status/retry APIs with strict novel/chapter/revision scope validation.
- Added real `qwen3:8b` Workflow-to-Manuscript acceptance, dual-lane retrieval, restart persistence, and 434-test regression coverage.

## v0.15.0-alpha.27

- Added bounded, provenance-preserving pre-writing constraints from Project, Story Bible, Canonical Entity Registry, and chapter-valid Temporal Graph state.
- Added structured Qwen candidate-fact extraction plus deterministic identity, relationship, life-state, location, timeline, evidence, and knowledge-scope checks.
- Added three candidate-only Consistency APIs with strict user/novel isolation and no Graph, Memory, Vector, Canon, or Manuscript writes.
- Integrated deterministic consistency conflicts into Chapter Review, Rewrite, and Re-review so confirmed blocking conflicts cannot pass the quality gate.
- Bound extractor and grounded Review chapter coordinates to the authoritative request/Chapter Plan coordinate.
- Added real `qwen3:8b` conflict acceptance and 408-test regression coverage.

## v0.15.0-alpha.26

- Added an independent SQLite Temporal Graph authority for events, relations, normalized participants, chapter-valid intervals, and immutable revision snapshots.
- Enforced canonical entity references plus exact Story Bible or accepted Manuscript source revisions without automatic fact extraction or persistence.
- Added current/historical Graph APIs, deterministic entity/time-aware retrieval, and optimistic concurrency with HTTP 409 conflicts.
- Replaced the placeholder Graph lane with the real Temporal Graph provider while preserving Vector-only degradation for unavailable scopes.
- Forwarded active entities and chapter coordinates through Memory Context, Chat, Novel Agent, and grounded specialized Agents.
- Added real Graph/Vector fusion and local `qwen3:8b` acceptance plus 390-test regression coverage.

## v0.15.0-alpha.25

- Added concurrent Vector/Graph retrieval lanes with independent timeout, failure isolation, and explicit degradation diagnostics.
- Added deterministic reciprocal-rank fusion, normalized-content deduplication, provenance, `top_k`, and character-budget enforcement.
- Reused Working/Long-term Hybrid Memory for the Vector lane while keeping Session Memory exact-scoped in SQLite.
- Integrated fused retrieval diagnostics into Memory Context, Novel Agent, Chat, and grounded specialized Agents.
- Kept Temporal Graph persistence out of Sprint 08C.3; the default Graph lane reports unavailable until Sprint 08D.1.
- Added real local Qwen Embedding and `qwen3:8b` acceptance plus 370-test regression coverage.

## v0.15.0-alpha.24

- Added a physically isolated External Knowledge SQLite database and FAISS namespace.
- Added scoped source CRUD, immutable revisions, deterministic chunks, optimistic concurrency, and startup index repair.
- Added traceable `EK:<source>:r<revision>:c<chunk>` citations with response-boundary normalization.
- Added opt-in P6 External Knowledge context for Novel Agent and Chat without contaminating novel Memory.
- Added real local Qwen Embedding/Qwen Agent acceptance for scope isolation, prompt-injection resistance, citations, and restart persistence.

## v0.15.0-alpha.23

- Added independent Session, Working, and Long-term lifecycle tiers without changing content-type taxonomy.
- Added stable memory revisions, append-only lifecycle events, adjacent promotion gates, TTL sweep, and session close.
- Kept Session memory out of FAISS while indexing Working and Long-term evidence with tier-aware retrieval/context.
- Migrated legacy memories to Long-term and preserved existing Memory/Agent API contracts.
- Fixed duplicate `MemoryExtractor` persistence and added real Qwen Embedding lifecycle acceptance coverage.

## v0.15.0-alpha.22

- Added persisted whole-novel orchestrations with frozen Chapter Plan revision order.
- Added one-chapter-at-a-time Workflow queueing, explicit reconciliation, and accepted-only continuity handoff.
- Preserved the Manuscript human gate: successful Workflow output is imported as a candidate but never auto-accepted.
- Added optimistic orchestration revisions, append-only events, pause/resume, retry, idempotent creation, and restart recovery.
- Added Orchestrator API/OpenAPI coverage plus real two-chapter external-worker `qwen3:8b` acceptance.

## v0.15.0-alpha.21

- Added stable Manuscript Chapter aggregates and append-only manuscript revisions.
- Added explicit import of successful quality-gated Workflow Runs as reviewed candidates.
- Added explicit, optimistic-concurrency Manuscript acceptance with transactional stale-source guards.
- Added accepted-only prior Manuscript continuity to bounded Chapter Workflow Grounding.
- Added Manuscript API, persistence, OpenAPI, restart, idempotency, and real `qwen3:8b` acceptance coverage.

## v0.15.0-alpha.20

- Bound every new Chapter Workflow execution to a fresh Chapter Plan revision.
- Added bounded Project/Bible/Plan/Arc/Chapter grounding for Chapter, Review, and Rewrite.
- Revalidated bindings during synchronous runs, resume, queue admission, and external Worker execution.
- Added safe Qwen Review retry behavior for truncated structured output.

## v0.15.0-alpha.19

- Added explicit legacy Story Bible character alignment to canonical entity IDs.
- Added transaction-safe ambiguity, duplicate binding, ID/name, and revision conflicts.
- Added canonical planning reference validation for Novel Plan, Story Arc, and Chapter Plan.
- Added bounded P0 Canon Context injection ahead of Memory/RAG evidence.
- Added Canon revision invalidation when canonical entities change.
- Revalidated all three Planner targets with real `qwen3:8b` and canonical IDs.

## v0.15.0-alpha.18

- Added the Sprint 08A.7 canonical Entity Registry with stable novel-scoped IDs.
- Added deterministic exact/normalized Alias Resolver results with explicit ambiguity candidates.
- Added entity revision conflicts, alias-index rebuilds, API routes, and restart persistence.
- Added the long-form consistency audit and phased P0/P1/P2 implementation route.

## v0.15.0-alpha.17

- Added explicit Planner candidate acceptance through `/planner/accept`.
- Added stale candidate source-revision conflicts and transaction-level source guards.
- Preserved candidate-only generation, fixed coordinates, stale gates, and no-Planner-table boundary.
- Added the canonical product and engineering Roadmap.
- Added the first explicit R7 post-acceptance action slice. Book Revision Branch assessments now expose a stable `assessment_digest`; `POST .../post-acceptance-assessment/actions` requires that digest and an idempotency key, revalidates current accepted state, and records every success/failure in an append-only action ledger. Supported actions are `refresh_book_review`, `retry_fact_projection`, `retry_story_state_projection`, `run_continuity_recheck`, and `replay_story_state`; only accepted revisions can reach projection/replay, stale assessments fail with 409, and no action accepts Manuscript or mutates planning authority. Added a branch-scoped read-only continuity report with a stable `report_digest` and frontend visibility for checked chapters, findings, and retry state.
