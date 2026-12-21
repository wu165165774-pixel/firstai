const STATUS = {
  pending_story_bible: ["等待生成故事圣经", "pending"],
  generating_story_bible: ["正在生成故事圣经", "running"],
  pending_novel_plan: ["等待生成小说大纲", "pending"],
  generating_novel_plan: ["正在生成小说大纲", "running"],
  ready: ["候选待审核", "review"],
  building_arc_candidates: ["正在生成故事弧候选", "running"],
  building_chapter_candidates: ["正在生成章节大纲候选", "running"],
  accepting_full_book: ["正在接受完整全书蓝图", "running"],
  accepting_story_bible: ["正在接受故事圣经", "running"],
  pending_novel_plan_acceptance: ["等待接受小说大纲", "warning"],
  accepting_novel_plan: ["正在接受小说大纲", "running"],
  accepted: ["已接受", "success"],
  cancelled: ["已取消", "muted"],
};

export const CURRENT_BLUEPRINT_COVERAGE_VALIDATOR = "intent_polarity_v2";

export function blueprintStatusLabel(status) {
  return STATUS[status]?.[0] || status || "未知状态";
}

export function blueprintStatusTone(status) {
  return STATUS[status]?.[1] || "muted";
}

export function canResumeBlueprint(run) {
  return Boolean(
    run &&
      !run.is_stale &&
      ["pending_story_bible", "pending_novel_plan"].includes(run.status),
  );
}

export function blueprintOptionalProposals(run) {
  const candidate =
    run?.candidate?.story_bible || run?.story_bible_result?.candidate;
  return Array.isArray(candidate?.optional_proposals)
    ? candidate.optional_proposals
    : [];
}

export function canAcceptBlueprint(run) {
  return Boolean(
    run &&
      !run.is_stale &&
      blueprintOptionalProposals(run).length === 0 &&
      (run.status === "pending_novel_plan_acceptance" ||
        (run.status === "ready" &&
          run.coverage?.validator_version ===
            CURRENT_BLUEPRINT_COVERAGE_VALIDATOR)),
  );
}

export function canRevalidateBlueprint(run) {
  return Boolean(
    run &&
      !run.is_stale &&
      !run.authoritative_persisted &&
      run.status === "ready" &&
      run.story_bible_result &&
      run.novel_plan_result,
  );
}

export function needsBlueprintCoverageRevalidation(run) {
  return Boolean(
    run?.status === "ready" &&
      run.coverage?.validator_version !==
        CURRENT_BLUEPRINT_COVERAGE_VALIDATOR,
  );
}

export function canEditBlueprint(run) {
  return Boolean(
    run &&
      !run.is_stale &&
      !run.authoritative_persisted &&
      ["pending_novel_plan", "ready"].includes(run.status) &&
      run.story_bible_result,
  );
}

export function canRestoreBlueprintRevision(run, candidateRevision) {
  return Boolean(
    run &&
      candidateRevision &&
      Number(candidateRevision.candidate_revision) !==
        Number(run.candidate_revision) &&
      !run.is_stale &&
      !run.authoritative_persisted &&
      ["pending_novel_plan", "ready"].includes(run.status),
  );
}

export function canCancelBlueprint(run) {
  return Boolean(
    run &&
      ["pending_story_bible", "pending_novel_plan", "ready"].includes(
        run.status,
      ),
  );
}

function stageState({ done, active, blocked }) {
  if (done) return "done";
  if (active) return "active";
  if (blocked) return "blocked";
  return "pending";
}

export function blueprintStages(run) {
  if (!run) return [];
  const status = run.status || "";
  return [
    {
      key: "story_bible",
      label: "故事圣经",
      state: stageState({
        done: Boolean(run.story_bible_result),
        active: status === "generating_story_bible",
        blocked: run.is_stale && !run.story_bible_result,
      }),
    },
    {
      key: "novel_plan",
      label: "小说大纲",
      state: stageState({
        done: Boolean(run.novel_plan_result),
        active: status === "generating_novel_plan",
        blocked: run.is_stale && !run.novel_plan_result,
      }),
    },
    {
      key: "acceptance",
      label: "统一接受",
      state: stageState({
        done: Boolean(run.acceptance_complete),
        active:
          status.startsWith("accepting_") ||
          status === "pending_novel_plan_acceptance",
        blocked: run.is_stale && !run.acceptance_complete,
      }),
    },
  ];
}

export function coverageStatusLabel(status) {
  return {
    covered: "已覆盖",
    conflict: "存在冲突",
    unresolved: "待人工确认",
  }[status] || status || "未知";
}

export function coverageIntentLabel(intent) {
  return {
    forbid: "禁止项",
    require: "必须项",
    preference: "偏好项",
  }[intent] || intent || "未分类";
}

export function coverageMethodLabel(method) {
  return {
    exact_text: "整句证据",
    intent_phrase: "意图短语",
    cross_requirement: "要求互相冲突",
    none: "无确定性证据",
  }[method] || method || "未知方法";
}

export function candidateRevisionKindLabel(kind) {
  return {
    generated_story_bible: "生成 Story Bible",
    generated_novel_plan: "生成 Novel Plan",
    edited: "作者修订",
    revalidated: "重新校验",
    restored: "版本恢复",
    legacy_baseline: "旧工作区基线",
  }[kind] || kind || "未知版本";
}

export function candidateChangeTypeLabel(changeType) {
  return {
    added: "新增",
    removed: "删除",
    replaced: "修改",
  }[changeType] || changeType || "变化";
}

export function candidateImpactLabel(target) {
  return {
    story_bible_candidate: "Story Bible 候选",
    novel_plan_candidate: "Novel Plan 候选",
    novel_plan_candidate_review: "Novel Plan 复核",
    story_arc: "下游 Story Arc",
    chapter_plan: "下游 Chapter Plan",
    acceptance_review: "接受门禁复核",
  }[target] || target || "未知影响";
}

export function semanticAdvisoryStatusLabel(status) {
  return {
    possible_match: "可能相关",
    no_match: "未找到相似证据",
  }[status] || status || "未知辅助状态";
}

export function storyStageLabel(stage) {
  return {
    setup: "建立世界与主冲突",
    rise: "第一次上升",
    first_failure: "第一次重大失败",
    revelation: "关系变化与秘密揭露",
    reversal: "局势反转",
    low_point: "最低谷",
    final_push: "终局推进",
    climax_resolution: "高潮与收束",
  }[stage] || stage || "未知阶段";
}

export function narrativeRhythmLabel(rhythm) {
  return {
    quiet: "静",
    build: "蓄",
    tension: "压",
    release: "释",
    revelation: "揭",
    aftermath: "余",
    climax: "峰",
  }[rhythm] || rhythm || "?";
}

export function blueprintCreatePayload({
  userId,
  instruction = "",
  provider = "deepseek",
  model = "",
  source = "blueprint_studio",
} = {}) {
  const payload = {
    user_id: String(userId || "").trim(),
    instruction: String(instruction || "").trim(),
    provider: provider || "deepseek",
    use_memory: false,
    reasoning_effort: "medium",
    story_bible_temperature: 0.25,
    novel_plan_temperature: 0.2,
    story_bible_max_tokens: 6000,
    novel_plan_max_tokens: 5000,
    metadata: { source },
  };
  if (model) payload.model = model;
  return payload;
}

export function quickCreateBookBriefPayload({
  currentBrief,
  title = "",
  genre = "",
  premise = "",
  targetWordCount = 0,
  tones = [],
  audience = "",
  povStrategy = "",
  chapterTargetWordCount = 0,
  endingConstraint = "",
  additionalRequirements = [],
  } = {}) {
  return {
    expected_project_revision: Number(currentBrief?.project_revision),
    title: String(title || "").trim(),
    genre: String(genre || "").trim(),
    premise: String(premise || "").trim(),
    target_word_count: Number(targetWordCount),
    tones: [...tones],
    audience: String(audience || "").trim(),
    pov_strategy: String(povStrategy || "").trim(),
    chapter_target_word_count: Number(chapterTargetWordCount || 0),
    ending_constraint: String(endingConstraint || "").trim(),
    additional_requirements: [...additionalRequirements],
  };
}

export function blueprintControlPayload(run, userId) {
  return {
    user_id: String(userId || "").trim(),
    expected_revision: Number(run?.revision),
  };
}

export function blueprintAcceptPayload(run, userId, confirmUnresolved = false) {
  return {
    ...blueprintControlPayload(run, userId),
    confirm_unresolved_requirements: Boolean(confirmUnresolved),
  };
}

export function blueprintFullBookAcceptPayload(
  run,
  userId,
  confirmUnresolved = false,
  { leaseSeconds = 900 } = {},
) {
  return {
    ...blueprintAcceptPayload(run, userId, confirmUnresolved),
    lease_seconds: Number(leaseSeconds),
  };
}

export function blueprintCandidateUpdatePayload(
  run,
  userId,
  { storyBible, novelPlan, editSummary = "" } = {},
) {
  const payload = {
    ...blueprintControlPayload(run, userId),
    edit_summary: String(editSummary || "").trim(),
  };
  if (storyBible !== undefined) payload.story_bible = storyBible;
  if (novelPlan !== undefined) payload.novel_plan = novelPlan;
  return payload;
}

export function blueprintCandidateRestorePayload(
  run,
  userId,
  editSummary = "",
) {
  return {
    ...blueprintControlPayload(run, userId),
    edit_summary: String(editSummary || "").trim(),
  };
}

export function blueprintSemanticAdvisoryPayload(
  userId,
  {
    similarityThreshold = 0.72,
    maxEvidenceStrings = 300,
    maxMatchesPerRequirement = 3,
  } = {},
) {
  return {
    user_id: String(userId || "").trim(),
    similarity_threshold: Number(similarityThreshold),
    max_evidence_strings: Number(maxEvidenceStrings),
    max_matches_per_requirement: Number(maxMatchesPerRequirement),
  };
}

export function blueprintCriticAdvisoryPayload(userId, scope = "full_book") {
  if (!["foundation", "full_book"].includes(scope)) {
    throw new Error("Unknown Blueprint Critic review scope");
  }
  return { user_id: String(userId || "").trim(), scope };
}

export function blueprintFullBookCompilationPayload(
  run,
  userId,
  {
    preferredArcChapterCount = 8,
    fallbackChapterWordCount = 3000,
    toleranceRatio = 0.05,
  } = {},
) {
  return {
    ...blueprintControlPayload(run, userId),
    preferred_arc_chapter_count: Number(preferredArcChapterCount),
    fallback_chapter_word_count: Number(fallbackChapterWordCount),
    tolerance_ratio: Number(toleranceRatio),
  };
}

export function blueprintArcBatchPayload(
  run,
  userId,
  {
    maxItems = 3,
    retryFailed = true,
    instruction = "",
    leaseSeconds = 900,
  } = {},
) {
  return {
    ...blueprintControlPayload(run, userId),
    max_items: Number(maxItems),
    retry_failed: Boolean(retryFailed),
    instruction: String(instruction || "").trim(),
    lease_seconds: Number(leaseSeconds),
  };
}

export function blueprintChapterBatchPayload(
  run,
  userId,
  {
    maxItems = 5,
    retryFailed = true,
    instruction = "",
    leaseSeconds = 900,
  } = {},
) {
  return {
    ...blueprintControlPayload(run, userId),
    max_items: Number(maxItems),
    retry_failed: Boolean(retryFailed),
    instruction: String(instruction || "").trim(),
    lease_seconds: Number(leaseSeconds),
  };
}

export function blueprintPlanningCandidateUpdatePayload(
  run,
  userId,
  candidate,
  editSummary = "",
) {
  return {
    ...blueprintControlPayload(run, userId),
    candidate,
    edit_summary: String(editSummary || "").trim(),
  };
}
