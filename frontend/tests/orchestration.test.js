import assert from "node:assert/strict";
import test from "node:test";

import {
  buildOrchestrationPayload,
  canRetryOrchestration,
  orchestrationRecoveryHint,
} from "../src/lib/orchestration.js";

const workflow = {
  provider: "qwen_local",
  model: "qwen3:8b",
  auto_rewrite: true,
  max_revision_rounds: 2,
  review_max_tokens: 3600,
  minimum_overall_score: 80,
  critic_mode: "deterministic",
  critic_names: [
    "continuity",
    "character",
    "plot",
    "emotion",
    "pacing",
    "prose",
    "originality",
  ],
  critic_provider: "",
  critic_model: "",
  critic_reasoning_effort: "medium",
  critic_temperature: 0,
  critic_max_tokens: 1200,
  critic_timeout_ms: 30000,
  critic_budget_tokens: 0,
  priority: 4,
};

test("reviewed planning orchestration is scoped and keeps quality policy", () => {
  assert.deepEqual(
    buildOrchestrationPayload({
      userId: "writer",
      workflow,
      selection: {
        arcId: "arc-7",
        arcRevision: 3,
        chapterPlanIds: ["cp-8", "cp-9"],
        chapterPlanRevisions: [1, 2],
        startChapterNumber: 8,
        endChapterNumber: 9,
        targetWordCount: 3200,
      },
    }),
    {
      user_id: "writer",
      arc_ids: ["arc-7"],
      start_chapter_number: 8,
      end_chapter_number: 9,
      workflow: {
        provider: "qwen_local",
        model: "qwen3:8b",
        auto_rewrite: true,
        max_revision_rounds: 2,
        review_max_tokens: 3600,
        minimum_overall_score: 80,
        critic_mode: "deterministic",
        critic_names: [
          "continuity",
          "character",
          "plot",
          "emotion",
          "pacing",
          "prose",
          "originality",
        ],
        critic_provider: null,
        critic_model: null,
        critic_reasoning_effort: "medium",
        critic_temperature: 0,
        critic_max_tokens: 1200,
        critic_timeout_ms: 30000,
        critic_budget_tokens: 0,
      },
      queue: { priority: 4 },
      metadata: {
        source: "reviewed_auto_planning",
        chapter_plan_ids: ["cp-8", "cp-9"],
        chapter_plan_revisions: [1, 2],
        story_arc_revision: 3,
        target_word_count: 3200,
      },
    },
  );
});

test("production workbench orchestration selects all fresh chapter plans", () => {
  const payload = buildOrchestrationPayload({
    userId: "writer",
    workflow: { ...workflow, model: "" },
  });
  assert.deepEqual(payload.arc_ids, []);
  assert.equal(payload.start_chapter_number, null);
  assert.equal(payload.end_chapter_number, null);
  assert.equal(payload.workflow.model, null);
  assert.deepEqual(payload.metadata, { source: "production_workbench" });
});

test("hybrid critic policy is preserved for full-book orchestration", () => {
  const payload = buildOrchestrationPayload({
    userId: "writer",
    workflow: {
      ...workflow,
      critic_mode: "hybrid",
      critic_names: ["plot", "emotion"],
      critic_provider: "qwen_local",
      critic_model: "qwen3:8b",
      critic_reasoning_effort: "high",
      critic_temperature: 0.1,
      critic_max_tokens: 1800,
      critic_timeout_ms: 45000,
      critic_budget_tokens: 12000,
    },
  });
  assert.deepEqual(payload.workflow, {
    provider: "qwen_local",
    model: "qwen3:8b",
    auto_rewrite: true,
    max_revision_rounds: 2,
    review_max_tokens: 3600,
    minimum_overall_score: 80,
    critic_mode: "hybrid",
    critic_names: ["plot", "emotion"],
    critic_provider: "qwen_local",
    critic_model: "qwen3:8b",
    critic_reasoning_effort: "high",
    critic_temperature: 0.1,
    critic_max_tokens: 1800,
    critic_timeout_ms: 45000,
    critic_budget_tokens: 12000,
  });
});

test("critic pricing is carried as an auditable orchestration policy", () => {
  const payload = buildOrchestrationPayload({
    userId: "writer",
    workflow: {
      ...workflow,
      critic_mode: "hybrid",
      critic_input_cost_per_1k: 0.01,
      critic_output_cost_per_1k: 0.02,
      critic_cost_currency: "CNY",
    },
  });
  assert.equal(payload.workflow.critic_input_cost_per_1k, 0.01);
  assert.equal(payload.workflow.critic_output_cost_per_1k, 0.02);
  assert.equal(payload.workflow.critic_cost_currency, "CNY");
});

test("authorized production policy is explicit and preserves its hard thresholds", () => {
  const payload = buildOrchestrationPayload({
    userId: "writer",
    workflow: {
      ...workflow,
      production_mode: "authorized_auto",
      authorization_id: "approval-7",
      authorization_revision: 3,
      authorization_expires_at: "2030-01-01T00:00:00Z",
      auto_accept_minimum_overall_score: 91,
      auto_accept_minimum_dimension_score: 86,
      auto_accept_require_no_critic_failures: true,
      auto_accept_require_no_story_state_overdue: true,
    },
  });
  assert.equal(payload.workflow.production_mode, "authorized_auto");
  assert.equal(payload.workflow.authorization_id, "approval-7");
  assert.equal(payload.workflow.authorization_revision, 3);
  assert.equal(payload.workflow.auto_accept_minimum_overall_score, 91);
  assert.equal(payload.workflow.auto_accept_minimum_dimension_score, 86);
  assert.equal(payload.workflow.auto_accept_require_no_critic_failures, true);
  assert.equal(payload.workflow.authorization_expires_at, "2030-01-01T00:00:00.000Z");
});

test("importance routing preserves the configured core committee", () => {
  const payload = buildOrchestrationPayload({
    userId: "writer",
    workflow: {
      ...workflow,
      critic_mode: "hybrid",
      critic_routing: "importance",
      core_critic_names: ["continuity", "plot"],
    },
  });
  assert.equal(payload.workflow.critic_routing, "importance");
  assert.deepEqual(payload.workflow.core_critic_names, ["continuity", "plot"]);
});

test("failed and candidate-waiting orchestrations can be retried", () => {
  assert.equal(canRetryOrchestration("failed"), true);
  assert.equal(canRetryOrchestration("waiting_for_acceptance"), true);
  assert.equal(canRetryOrchestration("waiting_for_workflow"), false);
  assert.equal(canRetryOrchestration("completed"), false);
});

test("blocked chapters display actual score declines and no retry action", () => {
  const report = {
    reasons: ["workflow_review_required", "length_edit_quality_regression", "chapter_attempt_limit_reached"],
    evidence: {
      draft_non_whitespace_characters: 4989, chapter_hard_maximum: 4800,
      length_edit_regressions: ["length_edit:review:prose_quality:88->86",
        "length_edit:committee:prose_quality:88->86", "length_edit:committee:originality:88->86"],
    },
  };
  assert.equal(canRetryOrchestration("failed", report), false);
  assert.equal(canRetryOrchestration("failed", { retry_allowed: false }), false);
  assert.equal(canRetryOrchestration("waiting_for_acceptance", { retry_allowed: false }), true);
  const message = orchestrationRecoveryHint(report);
  assert.match(message, /文笔 88→86，原创性 88→86/);
  assert.match(message, /4989 字，超过 4800/);
  assert.equal(message.match(/文笔/g).length, 1);
  for (const code of ["specialist_review_scope_requires_human_review", "chapter_attempt_limit_reached"]) {
    assert.equal(canRetryOrchestration("failed", { reasons: [code] }), false);
    assert.doesNotMatch(orchestrationRecoveryHint({ reasons: [code] }), /可继续处理/);
  }
});

test("source edit explains both score baselines before budget or provider hints", () => {
  const report = {
    reasons: ["provider_insufficient_balance", "chapter_attempt_limit_reached", "continuity_edit_quality_regression"],
    evidence: {
      continuity_edit_regressions: ["continuity:primary:overall:90->79", "continuity:committee:overall:86->52",
        "continuity:primary:prose_quality:88->76", "continuity:committee:prose_quality:88->52"],
    },
  };
  const hint = orchestrationRecoveryHint(report);
  assert.match(hint, /前文校订稿未通过复审/);
  assert.match(hint, /主审总分 90→79，委员会总分 86→52/);
  assert.match(hint, /主审文笔 88→76，委员会文笔 88→52/);
  assert.doesNotMatch(hint, /额度恢复|已用完授权次数/);
  const stop = { reasons: ["continuity_edit_quality_regression"] };
  assert.equal(canRetryOrchestration("failed", stop), false);
  assert.equal(canRetryOrchestration("waiting_for_acceptance", stop), false);
  assert.match(orchestrationRecoveryHint(stop), /不能重试/);
});

test("a revised plan explains a fresh draft and retains all prior review stops", () => {
  const report = {
    retry_allowed: true,
    evidence: { replanned_draft: { from_revision: 1, to_revision: 3, remaining_attempts: 2 } },
    reasons: ["provider_insufficient_balance"],
  };
  const hint = orchestrationRecoveryHint(report);
  assert.match(hint, /恢复模型额度.*第 1 版更新到第 3 版.*重新起稿.*剩余 2 次/);
  assert.doesNotMatch(hint, /从草稿继续/);
  report.retry_allowed = false;
  report.reasons = ["workflow_review_required"];
  assert.match(orchestrationRecoveryHint(report), /旧稿仍需复核/);
  report.reasons = ["plan_rebind_authorization_required"];
  assert.match(orchestrationRecoveryHint(report), /撤销或到期/);
  assert.equal(canRetryOrchestration("failed", report), false);
  report.reasons = ["chapter_attempt_limit_reached"];
  assert.match(orchestrationRecoveryHint(report), /用完授权次数/);
});

test("provider balance recovery explains retained draft and failed quality gate", () => {
  assert.equal(
    orchestrationRecoveryHint({
      recommended_action: "retry",
      reasons: ["workflow_review_required", "provider_insufficient_balance"],
      evidence: { draft_resumable: true, draft_characters: 3200 },
    }),
    "文本模型额度不足。草稿已保留，但质量门未通过；额度恢复后点“重试”从草稿继续。",
  );
  assert.equal(
    orchestrationRecoveryHint({
      recommended_action: "retry",
      reasons: ["provider_insufficient_balance"],
      evidence: { draft_resumable: false, draft_characters: 0 },
    }),
    "文本模型额度不足。当前正文未通过质量门；额度恢复后点“重试”继续生成。",
  );
});

test("ordinary orchestration recovery keeps its existing action hints", () => {
  assert.equal(
    orchestrationRecoveryHint({ recommended_action: "accept_candidate" }),
    "等待作者接受候选",
  );
  assert.equal(
    orchestrationRecoveryHint({ recommended_action: "retry" }),
    "可继续处理",
  );
});
