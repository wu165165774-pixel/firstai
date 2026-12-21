import assert from "node:assert/strict";
import test from "node:test";

import {
  BOOK_EDITION_COVER_MAX_BYTES,
  bookEditionCoverPayload,
  canImportWorkflow,
  chapterTitle,
  latestApprovedRevision,
  latestWorkflowForRevisionTask,
  manuscriptRevisionDiff,
  manuscriptRevisionStatus,
  orchestrationMatchesManuscriptRevision,
  pipelineStages,
  progressPercent,
  projectionTone,
  revisionAssessmentActionLabel,
  revisionAssessmentActionIdempotencyKey,
  revisionAssessmentActionSummary,
  revisionAssessmentBatchIdempotencyKey,
  revisionActionAuthorizationIdempotencyKey,
  revisionActionCoordinatorAdvanceIdempotencyKey,
  revisionActionCoordinatorLabel,
  revisionActionCoordinatorStartIdempotencyKey,
  revisionActionCoordinatorTone,
  revisionAuthorizedBatchIdempotencyKey,
  revisionAssessmentLabel,
  revisionAssessmentTone,
  revisionTaskStatus,
  statusLabel,
} from "../src/lib/workspace.js";

test("Book Edition cover payload validates bounded browser data URLs", () => {
  assert.deepEqual(
    bookEditionCoverPayload({
      dataUrl: "data:image/png;base64,iVBORw0KGgo=",
      mediaType: "image/png",
      byteLength: 8,
      altText: "  潮汐封面  ",
    }),
    {
      media_type: "image/png",
      data_base64: "iVBORw0KGgo=",
      alt_text: "潮汐封面",
    },
  );
  assert.throws(
    () =>
      bookEditionCoverPayload({
        dataUrl: "data:image/gif;base64,R0lGODlh",
        mediaType: "image/gif",
        byteLength: 6,
      }),
    /PNG 或 JPEG/,
  );
  assert.throws(
    () =>
      bookEditionCoverPayload({
        dataUrl: "data:image/jpeg;base64,/9j/",
        mediaType: "image/jpeg",
        byteLength: BOOK_EDITION_COVER_MAX_BYTES + 1,
      }),
    /不超过 5 MB/,
  );
  assert.throws(
    () =>
      bookEditionCoverPayload({
        dataUrl: "data:image/jpeg;base64,not_base64",
        mediaType: "image/jpeg",
        byteLength: 4,
      }),
    /编码无效/,
  );
});

test("pipeline stages expose stale and accepted state", () => {
  const stages = pipelineStages({
    project: { revision: 2, genre: "悬疑" },
    bible: { revision: 4, characters: [{}, {}] },
    plan: { revision: 3, is_stale: true },
    arcs: [{ is_stale: false }, { is_stale: true }],
    chapterPlans: [{ is_stale: false }],
    manuscripts: [{ accepted_revision: 2 }, { accepted_revision: null }],
  });
  assert.equal(stages.length, 6);
  assert.equal(stages[2].state, "warning");
  assert.equal(stages[3].detail, "1/2 个可用");
  assert.equal(stages[5].detail, "1/2 章已接受");
});

test("workflow cancellation status has a localized label", () => {
  assert.equal(statusLabel("cancelling"), "取消中");
  assert.equal(statusLabel("cancelled"), "已取消");
});

test("latest approved revision ignores superseded candidates", () => {
  const result = latestApprovedRevision([
    { revision: 3, review_status: "superseded" },
    { revision: 1, review_status: "approved" },
    { revision: 2, review_status: "approved" },
  ]);
  assert.equal(result.revision, 2);
});

test("workflow import requires the complete quality gate", () => {
  assert.equal(
    canImportWorkflow({
      execution_status: "succeeded",
      workflow_status: "completed",
      quality_gate_passed: true,
    }),
    true,
  );
  assert.equal(
    canImportWorkflow({
      execution_status: "succeeded",
      workflow_status: "completed",
      quality_gate_passed: false,
    }),
    false,
  );
});

test("revision tasks resolve the newest bound workflow", () => {
  const workflows = [
    {
      run_id: "new",
      book_revision_branch_id: "branch-1",
      book_revision_task_id: "task-1",
      execution_status: "succeeded",
      workflow_status: "completed",
      quality_gate_passed: true,
      updated_at: "2026-08-27T02:00:00Z",
    },
    {
      run_id: "old",
      book_revision_branch_id: "branch-1",
      book_revision_task_id: "task-1",
      execution_status: "queued",
      updated_at: "2026-08-27T01:00:00Z",
    },
  ];
  const workflow = latestWorkflowForRevisionTask(workflows, "branch-1", "task-1");
  assert.equal(workflow.run_id, "new");
  assert.equal(revisionTaskStatus({ status: "ready" }, workflow), "ready_to_import");
  assert.equal(
    latestWorkflowForRevisionTask(workflows, "branch-2", "task-1"),
    null,
  );
});

test("presentation helpers remain deterministic", () => {
  assert.equal(progressPercent(2, 3), 67);
  assert.equal(progressPercent(1, 0), 0);
  assert.equal(projectionTone("failed"), "danger");
  assert.equal(statusLabel("waiting_for_acceptance"), "待接受");
  assert.equal(
    chapterTitle(
      { chapter_number: 5, chapter_plan_id: "cp-1" },
      [{ chapter_plan_id: "cp-1", title: "潮汐回声" }],
    ),
    "潮汐回声",
  );
});

test("revision assessment presentation distinguishes blocked replay", () => {
  assert.equal(revisionAssessmentTone("blocked"), "danger");
  assert.equal(revisionAssessmentTone("recheck_required"), "active");
  assert.equal(revisionAssessmentLabel("awaiting_acceptance"), "等待接受候选");
  assert.equal(revisionAssessmentActionLabel("replay_story_state"), "重放 Story State");
});

test("revision assessment action summary aggregates multi-chapter outcomes", () => {
  assert.equal(
    revisionAssessmentActionSummary({ status: "processing", result: {} }),
    "处理中 · 已保存 checkpoint",
  );
  assert.equal(
    revisionAssessmentActionSummary({
      result: { projection_status: { "1": "completed", "2": "failed", "3": "no_change" } },
    }),
    "章节 2/3 完成 · 1 章失败",
  );
  assert.equal(
    revisionAssessmentActionSummary({
      result: { projection_status: { "1": "completed", "2": "blocked" } },
    }),
    "章节 1/2 完成 · 1 章阻断",
  );
  assert.equal(
    revisionAssessmentActionSummary({
      result: { checked_chapters: [1, 2], finding_count: 1 },
    }),
    "检查 2 章 · 1 个问题",
  );
  assert.equal(
    revisionAssessmentActionSummary({
      result: {
        steps: [
          { status: "completed" },
          { status: "skipped" },
          { status: "failed" },
          { status: "blocked" },
        ],
      },
    }),
    "步骤 2/4 完成 · 1 步失败 · 1 步阻断",
  );
});

test("revision assessment actions keep idempotency while allocating safe retry attempts", () => {
  const branchId = "branch-1";
  const digest = "a".repeat(64);
  const action = "retry_fact_projection";
  const base = `book-revision-action:${branchId}:${digest}:${action}`;
  assert.equal(
    revisionAssessmentActionIdempotencyKey(branchId, digest, action, []),
    base,
  );
  assert.equal(
    revisionAssessmentActionIdempotencyKey(branchId, digest, action, [
      {
        action,
        assessment_digest: digest,
        idempotency_key: base,
        status: "failed",
        created_at: "2026-08-28T10:00:00Z",
      },
    ]),
    `${base}:retry:1`,
  );
  assert.equal(
    revisionAssessmentActionIdempotencyKey(branchId, digest, action, [
      {
        action,
        assessment_digest: digest,
        idempotency_key: `${base}:retry:2`,
        status: "processing",
        created_at: "2026-08-28T12:00:00Z",
      },
      {
        action,
        assessment_digest: digest,
        idempotency_key: `${base}:retry:1`,
        status: "failed",
        created_at: "2026-08-28T11:00:00Z",
      },
    ]),
    `${base}:retry:3`,
  );
  assert.equal(
    revisionAssessmentActionIdempotencyKey(branchId, digest, action, [
      {
        action,
        assessment_digest: digest,
        idempotency_key: `${base}:retry:1`,
        status: "failed",
        created_at: "2026-08-28T11:00:00Z",
      },
      {
        action,
        assessment_digest: digest,
        idempotency_key: base,
        status: "failed",
        created_at: "2026-08-28T10:00:00Z",
      },
    ]),
    `${base}:retry:2`,
  );
  assert.equal(
    revisionAssessmentActionIdempotencyKey(branchId, digest, action, [
      {
        action,
        assessment_digest: digest,
        idempotency_key: `${base}:retry:1`,
        status: "completed",
        created_at: "2026-08-28T11:00:00Z",
      },
    ]),
    `${base}:retry:1`,
  );
  assert.equal(
    revisionAssessmentActionIdempotencyKey(branchId, digest, action, [
      {
        action,
        assessment_digest: digest,
        idempotency_key: `${base}:retry:2`,
        status: "failed",
        created_at: "2026-08-28T12:00:00Z",
      },
      {
        action,
        assessment_digest: digest,
        idempotency_key: `${base}:retry:1`,
        status: "completed",
        created_at: "2026-08-28T11:00:00Z",
      },
    ]),
    `${base}:retry:1`,
  );
});

test("revision assessment batch keys stay idempotent and allocate retry attempts", () => {
  const branchId = "branch-1";
  const planDigest = "b".repeat(64);
  const actions = ["retry_fact_projection", "refresh_book_review"];
  const base = `book-revision-batch:${branchId}:${planDigest}:${actions.join(",")}`;
  assert.equal(
    revisionAssessmentBatchIdempotencyKey(branchId, planDigest, actions, []),
    base,
  );
  assert.equal(
    revisionAssessmentBatchIdempotencyKey(branchId, planDigest, actions, [
      {
        action: "run_post_acceptance_batch",
        result: { plan_digest: planDigest, actions },
        idempotency_key: base,
        status: "failed",
        created_at: "2026-08-28T10:00:00Z",
      },
    ]),
    `${base}:retry:1`,
  );
  assert.equal(
    revisionAssessmentBatchIdempotencyKey(branchId, planDigest, actions, [
      {
        action: "run_post_acceptance_batch",
        result: { plan_digest: planDigest, actions },
        idempotency_key: `${base}:retry:1`,
        status: "completed",
        created_at: "2026-08-28T11:00:00Z",
      },
    ]),
    `${base}:retry:1`,
  );
});

test("book revision authorization keys reuse active grants and preserve retries", () => {
  const branchId = "branch-1";
  const planDigest = "c".repeat(64);
  const actions = ["retry_fact_projection", "refresh_book_review"];
  const base = `book-revision-authorization:${branchId}:${planDigest}:${actions.join(",")}`;
  assert.equal(
    revisionActionAuthorizationIdempotencyKey(branchId, planDigest, actions, []),
    base,
  );
  const active = {
    authorization_id: "authorization-1",
    revision: 1,
    status: "active",
    plan_digest: planDigest,
    actions,
    idempotency_key: base,
    created_at: "2026-08-28T10:00:00Z",
  };
  assert.equal(
    revisionActionAuthorizationIdempotencyKey(
      branchId,
      planDigest,
      actions,
      [active],
    ),
    base,
  );
  assert.equal(
    revisionActionAuthorizationIdempotencyKey(
      branchId,
      planDigest,
      actions,
      [{ ...active, status: "revoked" }],
    ),
    `${base}:retry:1`,
  );

  const executionBase = "book-revision-authorized-batch:authorization-1:r1";
  assert.equal(revisionAuthorizedBatchIdempotencyKey(active, []), executionBase);
  assert.equal(
    revisionAuthorizedBatchIdempotencyKey(active, [{
      action: "run_post_acceptance_batch",
      status: "failed",
      result: {
        execution_mode: "authorized",
        authorization_id: "authorization-1",
        authorization_revision: 1,
      },
      idempotency_key: executionBase,
      created_at: "2026-08-28T10:01:00Z",
    }]),
    `${executionBase}:retry:1`,
  );
  assert.equal(
    revisionAuthorizedBatchIdempotencyKey(active, [{
      action: "run_post_acceptance_batch",
      status: "completed",
      result: {
        execution_mode: "authorized",
        authorization_id: "authorization-1",
        authorization_revision: 1,
      },
      idempotency_key: `${executionBase}:retry:1`,
      created_at: "2026-08-28T10:02:00Z",
    }]),
    `${executionBase}:retry:1`,
  );
});

test("book revision coordinator keys and status presentation are deterministic", () => {
  const authorization = { authorization_id: "authorization-1", revision: 2 };
  assert.equal(
    revisionActionCoordinatorStartIdempotencyKey("branch-1", authorization, ["retry_fact_projection"]),
    "book-revision-coordinator:branch-1:authorization-1:r2:retry_fact_projection",
  );
  assert.equal(
    revisionActionCoordinatorAdvanceIdempotencyKey({ coordinator_id: "c1", revision: 3, current_action_index: 1, current_action_attempt: 1 }),
    "book-revision-coordinator-advance:c1:r3:i1:a2",
  );
  assert.equal(revisionActionCoordinatorLabel("waiting"), "等待动作完成");
  assert.equal(revisionActionCoordinatorTone("failed"), "danger");
});

test("manuscript revision diff returns bounded first-change snippets", () => {
  const diff = manuscriptRevisionDiff(
    { content: "开头保持。旧冲突。结尾保持。" },
    { content: "开头保持。新冲突。结尾保持。" },
    { maxSnippetLength: 20 },
  );
  assert.equal(diff.changed, true);
  assert.equal(diff.firstChangeIndex, 5);
  assert.equal(diff.baselineLength, 14);
  assert.equal(diff.candidateLength, 14);
  assert.match(diff.baselineSnippet, /旧/);
  assert.match(diff.candidateSnippet, /新/);
  assert.equal(
    manuscriptRevisionDiff({ content: "相同" }, { content: "相同" }).changed,
    false,
  );
});

test("manuscript revision status distinguishes accepted candidates", () => {
  assert.equal(
    manuscriptRevisionStatus({ revision: 3, review_status: "approved" }, 2),
    "pending_acceptance",
  );
  assert.equal(
    manuscriptRevisionStatus({ revision: 2, review_status: "approved" }, 2),
    "accepted",
  );
  assert.equal(
    manuscriptRevisionStatus({ revision: 1, review_status: "superseded" }, 2),
    "superseded",
  );
});

test("orchestration matching requires the exact current candidate binding", () => {
  const detail = {
    current_sequence_no: 2,
    steps: [
      {
        sequence_no: 2,
        status: "waiting_for_acceptance",
        manuscript_chapter_id: "mc-2",
        candidate_revision: 4,
        workflow_run_id: "run-2",
      },
    ],
  };
  assert.equal(
    orchestrationMatchesManuscriptRevision(detail, {
      manuscriptChapterId: "mc-2",
      revision: 4,
      workflowRunId: "run-2",
    }),
    true,
  );
  assert.equal(
    orchestrationMatchesManuscriptRevision(detail, {
      manuscriptChapterId: "mc-2",
      revision: 4,
      workflowRunId: "book-revision-run",
    }),
    false,
  );
});
