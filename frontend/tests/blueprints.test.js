import assert from "node:assert/strict";
import test from "node:test";

import {
  blueprintAcceptPayload,
  blueprintArcBatchPayload,
  blueprintCandidateRestorePayload,
  blueprintCandidateUpdatePayload,
  blueprintChapterBatchPayload,
  blueprintControlPayload,
  blueprintCreatePayload,
  blueprintFullBookCompilationPayload,
  blueprintFullBookAcceptPayload,
  blueprintOptionalProposals,
  blueprintPlanningCandidateUpdatePayload,
  blueprintStages,
  blueprintStatusLabel,
  canAcceptBlueprint,
  canCancelBlueprint,
  canEditBlueprint,
  canRestoreBlueprintRevision,
  canRevalidateBlueprint,
  canResumeBlueprint,
  coverageIntentLabel,
  coverageMethodLabel,
  coverageStatusLabel,
  candidateChangeTypeLabel,
  candidateImpactLabel,
  candidateRevisionKindLabel,
  blueprintSemanticAdvisoryPayload,
  blueprintCriticAdvisoryPayload,
  needsBlueprintCoverageRevalidation,
  quickCreateBookBriefPayload,
  semanticAdvisoryStatusLabel,
  narrativeRhythmLabel,
  storyStageLabel,
} from "../src/lib/blueprints.js";

function run(overrides = {}) {
  return {
    status: "pending_story_bible",
    revision: 3,
    is_stale: false,
    story_bible_result: null,
    novel_plan_result: null,
    acceptance_complete: false,
    ...overrides,
  };
}

test("Blueprint actions follow candidate and acceptance boundaries", () => {
  assert.equal(canResumeBlueprint(run()), true);
  assert.equal(canCancelBlueprint(run()), true);
  assert.equal(canAcceptBlueprint(run()), false);

  const ready = run({
    status: "ready",
    candidate_revision: 2,
    story_bible_result: { candidate: {} },
    novel_plan_result: { candidate: {} },
    coverage: { validator_version: "intent_polarity_v2" },
  });
  assert.equal(canResumeBlueprint(ready), false);
  assert.equal(canAcceptBlueprint(ready), true);
  assert.equal(canEditBlueprint(ready), true);
  assert.equal(
    canRestoreBlueprintRevision(ready, { candidate_revision: 1 }),
    true,
  );
  assert.equal(
    canRestoreBlueprintRevision(ready, { candidate_revision: 2 }),
    false,
  );
  assert.equal(canRevalidateBlueprint(ready), true);
  assert.equal(needsBlueprintCoverageRevalidation(ready), false);
  assert.equal(canCancelBlueprint(ready), true);

  const unresolvedProposal = {
    proposal_id: "optional-world-rule",
    title: "可选规则",
    requires_author_approval: true,
  };
  const withProposal = {
    ...ready,
    story_bible_result: {
      candidate: { optional_proposals: [unresolvedProposal] },
    },
  };
  assert.deepEqual(blueprintOptionalProposals(withProposal), [unresolvedProposal]);
  assert.equal(canAcceptBlueprint(withProposal), false);
  assert.equal(
    canAcceptBlueprint({
      ...ready,
      candidate: { story_bible: { optional_proposals: [unresolvedProposal] } },
    }),
    false,
  );

  assert.equal(canAcceptBlueprint({ ...ready, is_stale: true }), false);
  assert.equal(canEditBlueprint({ ...ready, is_stale: true }), false);
  assert.equal(
    canEditBlueprint({ ...ready, authoritative_persisted: true }),
    false,
  );
  const legacy = {
    ...ready,
    coverage: { validator_version: "exact_text_v1" },
  };
  assert.equal(canAcceptBlueprint(legacy), false);
  assert.equal(canRevalidateBlueprint(legacy), true);
  assert.equal(needsBlueprintCoverageRevalidation(legacy), true);
  assert.equal(canCancelBlueprint(run({ status: "accepted" })), false);
  assert.equal(
    canAcceptBlueprint(run({ status: "pending_novel_plan_acceptance" })),
    true,
  );
});

test("Blueprint stage presentation reflects saved candidates", () => {
  assert.deepEqual(
    blueprintStages(
      run({
        status: "pending_novel_plan",
        story_bible_result: { candidate: { world: {} } },
      }),
    ).map(({ key, state }) => [key, state]),
    [
      ["story_bible", "done"],
      ["novel_plan", "pending"],
      ["acceptance", "pending"],
    ],
  );
  assert.deepEqual(
    blueprintStages(
      run({
        status: "accepted",
        story_bible_result: { candidate: {} },
        novel_plan_result: { candidate: {} },
        acceptance_complete: true,
      }),
    ).map(({ state }) => state),
    ["done", "done", "done"],
  );
});

test("Blueprint payloads preserve user and optimistic revision", () => {
  assert.deepEqual(
    blueprintCreatePayload({
      userId: " writer ",
      instruction: " 保持公平悬疑 ",
    }),
    {
      user_id: "writer",
      instruction: "保持公平悬疑",
      provider: "deepseek",
      use_memory: false,
      reasoning_effort: "medium",
      story_bible_temperature: 0.25,
      novel_plan_temperature: 0.2,
      story_bible_max_tokens: 6000,
      novel_plan_max_tokens: 5000,
      metadata: { source: "blueprint_studio" },
    },
  );
  assert.deepEqual(blueprintSemanticAdvisoryPayload(" writer "), {
    user_id: "writer",
    similarity_threshold: 0.72,
    max_evidence_strings: 300,
    max_matches_per_requirement: 3,
  });
  assert.deepEqual(
    blueprintFullBookCompilationPayload(run(), " writer ", {
      preferredArcChapterCount: 6,
      fallbackChapterWordCount: 3200,
      toleranceRatio: 0.08,
    }),
    {
      user_id: "writer",
      expected_revision: 3,
      preferred_arc_chapter_count: 6,
      fallback_chapter_word_count: 3200,
      tolerance_ratio: 0.08,
    },
  );
  assert.deepEqual(
    blueprintArcBatchPayload(run(), " writer ", {
      maxItems: 2,
      retryFailed: false,
      instruction: " 加强因果链 ",
      leaseSeconds: 600,
    }),
    {
      user_id: "writer",
      expected_revision: 3,
      max_items: 2,
      retry_failed: false,
      instruction: "加强因果链",
      lease_seconds: 600,
    },
  );
  assert.deepEqual(
    blueprintChapterBatchPayload(run(), " writer ", {
      maxItems: 4,
      retryFailed: true,
      instruction: " 保持场景状态变化 ",
      leaseSeconds: 700,
    }),
    {
      user_id: "writer",
      expected_revision: 3,
      max_items: 4,
      retry_failed: true,
      instruction: "保持场景状态变化",
      lease_seconds: 700,
    },
  );
  assert.deepEqual(
    blueprintCandidateRestorePayload(run(), " writer ", " 回到首版 "),
    {
      user_id: "writer",
      expected_revision: 3,
      edit_summary: "回到首版",
    },
  );
  assert.deepEqual(blueprintControlPayload(run(), " writer "), {
    user_id: "writer",
    expected_revision: 3,
  });
  assert.deepEqual(blueprintAcceptPayload(run(), "writer", true), {
    user_id: "writer",
    expected_revision: 3,
    confirm_unresolved_requirements: true,
  });
  assert.deepEqual(
    blueprintFullBookAcceptPayload(run(), " writer ", true, {
      leaseSeconds: 600,
    }),
    {
      user_id: "writer",
      expected_revision: 3,
      confirm_unresolved_requirements: true,
      lease_seconds: 600,
    },
  );
  assert.deepEqual(
    blueprintCandidateUpdatePayload(run({ status: "ready" }), " writer ", {
      storyBible: { world: { name: "雾城" } },
      editSummary: " 明确世界名称 ",
    }),
    {
      user_id: "writer",
      expected_revision: 3,
      edit_summary: "明确世界名称",
      story_bible: { world: { name: "雾城" } },
    },
  );
  assert.deepEqual(
    blueprintPlanningCandidateUpdatePayload(
      run(),
      " writer ",
      { title: "修订后的第一章" },
      " 明确章节目标 ",
    ),
    {
      user_id: "writer",
      expected_revision: 3,
      candidate: { title: "修订后的第一章" },
      edit_summary: "明确章节目标",
    },
  );
  assert.deepEqual(
    quickCreateBookBriefPayload({
      currentBrief: { project_revision: 6 },
      title: " 零号站 ",
      genre: " 悬疑 ",
      premise: " 地图上不存在的车站 ",
      targetWordCount: 120000,
      tones: ["冷峻", "克制"],
      audience: " 成年读者 ",
      povStrategy: " 双 POV 交替 ",
      chapterTargetWordCount: 3200,
      endingConstraint: " 主谜题闭环 ",
      additionalRequirements: ["合理反转"],
    }),
    {
      expected_project_revision: 6,
      title: "零号站",
      genre: "悬疑",
      premise: "地图上不存在的车站",
      target_word_count: 120000,
      tones: ["冷峻", "克制"],
      audience: "成年读者",
      pov_strategy: "双 POV 交替",
      chapter_target_word_count: 3200,
      ending_constraint: "主谜题闭环",
      additional_requirements: ["合理反转"],
    },
  );
});

test("Blueprint defaults defer model selection to the configured Provider", () => {
  const payload = blueprintCreatePayload({ userId: "writer" });
  assert.equal(payload.provider, "deepseek");
  assert.equal(Object.hasOwn(payload, "model"), false);
  assert.equal(
    blueprintCreatePayload({
      userId: "writer",
      provider: "qwen_local",
      model: "qwen3:8b",
    }).model,
    "qwen3:8b",
  );
});

test("Blueprint labels expose review and coverage states", () => {
  assert.equal(blueprintStatusLabel("ready"), "候选待审核");
  assert.equal(
    blueprintStatusLabel("accepting_full_book"),
    "正在接受完整全书蓝图",
  );
  assert.equal(coverageStatusLabel("covered"), "已覆盖");
  assert.equal(coverageStatusLabel("conflict"), "存在冲突");
  assert.equal(coverageStatusLabel("unresolved"), "待人工确认");
  assert.equal(coverageIntentLabel("forbid"), "禁止项");
  assert.equal(coverageIntentLabel("require"), "必须项");
  assert.equal(coverageMethodLabel("intent_phrase"), "意图短语");
  assert.equal(
    coverageMethodLabel("cross_requirement"),
    "要求互相冲突",
  );
  assert.equal(candidateRevisionKindLabel("edited"), "作者修订");
  assert.equal(candidateChangeTypeLabel("replaced"), "修改");
  assert.equal(candidateImpactLabel("story_arc"), "下游 Story Arc");
  assert.equal(
    semanticAdvisoryStatusLabel("possible_match"),
    "可能相关",
  );
  assert.equal(storyStageLabel("low_point"), "最低谷");
  assert.equal(narrativeRhythmLabel("aftermath"), "余");
});

test("Blueprint Critic advisory payload is scoped to the current user", () => {
  assert.deepEqual(
    blueprintCriticAdvisoryPayload("  writer  "),
    { user_id: "writer", scope: "full_book" },
  );
  assert.deepEqual(
    blueprintCriticAdvisoryPayload("writer", "foundation"),
    { user_id: "writer", scope: "foundation" },
  );
  assert.throws(() => blueprintCriticAdvisoryPayload("writer", "unknown"));
});
