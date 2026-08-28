import assert from "node:assert/strict";
import test from "node:test";

import {
  buildOrchestrationPayload,
  canRetryOrchestration,
} from "../src/lib/orchestration.js";

const workflow = {
  provider: "qwen_local",
  model: "qwen3:8b",
  auto_rewrite: true,
  max_revision_rounds: 2,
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
