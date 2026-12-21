export function buildOrchestrationPayload({
  userId,
  workflow,
  selection = null,
}) {
  const scoped = Boolean(selection?.arcId);
  const pricing = {};
  if (Object.prototype.hasOwnProperty.call(workflow, "critic_input_cost_per_1k")) {
    pricing.critic_input_cost_per_1k = Number(workflow.critic_input_cost_per_1k ?? 0);
    pricing.critic_output_cost_per_1k = Number(workflow.critic_output_cost_per_1k ?? 0);
    pricing.critic_cost_currency = String(workflow.critic_cost_currency || "USD").trim() || "USD";
  }
  const routing = {};
  if (Object.prototype.hasOwnProperty.call(workflow, "critic_routing")) {
    routing.critic_routing = workflow.critic_routing || "configured";
    routing.core_critic_names = Array.isArray(workflow.core_critic_names)
      ? [...workflow.core_critic_names]
      : ["continuity", "character", "plot", "pacing"];
  }
  const production = {};
  if (Object.prototype.hasOwnProperty.call(workflow, "production_mode")) {
    production.production_mode = workflow.production_mode || "supervised";
    if (production.production_mode === "authorized_auto") {
      production.authorization_id = String(workflow.authorization_id || "").trim();
      production.authorization_revision = Number(workflow.authorization_revision);
      production.authorization_expires_at = workflow.authorization_expires_at
        ? new Date(workflow.authorization_expires_at).toISOString()
        : null;
      production.auto_accept_minimum_overall_score = Number(
        workflow.auto_accept_minimum_overall_score ?? workflow.minimum_overall_score,
      );
      production.auto_accept_minimum_dimension_score = Number(
        workflow.auto_accept_minimum_dimension_score ?? 70,
      );
      production.auto_accept_require_no_critic_failures =
        workflow.auto_accept_require_no_critic_failures !== false;
      production.auto_accept_require_no_story_state_overdue =
        workflow.auto_accept_require_no_story_state_overdue !== false;
    }
  }
  return {
    user_id: userId,
    arc_ids: scoped ? [selection.arcId] : [],
    start_chapter_number: scoped ? selection.startChapterNumber : null,
    end_chapter_number: scoped ? selection.endChapterNumber : null,
    workflow: {
      provider: workflow.provider,
      model: workflow.model || null,
      auto_rewrite: Boolean(workflow.auto_rewrite),
      max_revision_rounds: Number(workflow.max_revision_rounds),
      review_max_tokens: Number(workflow.review_max_tokens ?? 3600),
      minimum_overall_score: Number(workflow.minimum_overall_score),
      critic_mode: workflow.critic_mode || "deterministic",
      critic_names: Array.isArray(workflow.critic_names)
        ? [...workflow.critic_names]
        : [
            "continuity",
            "character",
            "plot",
            "emotion",
            "pacing",
            "prose",
            "originality",
          ],
      critic_provider: workflow.critic_provider || null,
      critic_model: workflow.critic_model || null,
      critic_reasoning_effort: workflow.critic_reasoning_effort || "medium",
      critic_temperature: Number(workflow.critic_temperature ?? 0),
      critic_max_tokens: Number(workflow.critic_max_tokens ?? 1200),
      critic_timeout_ms: Number(workflow.critic_timeout_ms ?? 30000),
      critic_budget_tokens: Number(workflow.critic_budget_tokens ?? 0),
      ...pricing,
      ...routing,
      ...production,
    },
    queue: { priority: Number(workflow.priority) },
    metadata: scoped
      ? {
          source: "reviewed_auto_planning",
          chapter_plan_ids: [...selection.chapterPlanIds],
          chapter_plan_revisions: [...selection.chapterPlanRevisions],
          story_arc_revision: Number(selection.arcRevision),
          target_word_count: Number(selection.targetWordCount),
        }
      : { source: "production_workbench" },
  };
}

const blockedRetries = [
  "chapter_attempt_limit_reached", "length_edit_quality_regression",
  "continuity_edit_quality_regression", "specialist_review_scope_requires_human_review",
  "plan_rebind_authorization_required",
];

export function canRetryOrchestration(status, recovery) {
  if (blockedRetries.some((code) => recovery?.reasons?.includes(code))) return false;
  if (status === "failed" && recovery?.retry_allowed === false) return false;
  return ["failed", "waiting_for_acceptance"].includes(status);
}

const scoreNames = {
  continuity: "连续性", character_consistency: "人物一致性", world_consistency: "世界观一致性",
  plot_logic: "情节逻辑", prose_quality: "文笔", pacing: "节奏", emotion: "情感",
  originality: "原创性", overall: "总分",
};

export function orchestrationRecoveryHint(recovery) {
  const reasons = recovery?.reasons ?? [];
  const evidence = recovery?.evidence ?? {};
  const continuity = reasons.includes("continuity_edit_quality_regression");
  if (continuity || reasons.includes("length_edit_quality_regression")) {
    const scores = continuity ? evidence.continuity_edit_regressions : evidence.length_edit_regressions;
    const pattern = continuity
      ? /^continuity:(primary|committee):([a-z_]+):([\d.]+)->([\d.]+)$/
      : /^length_edit:(review|committee):([a-z_]+):([\d.]+)->([\d.]+)$/;
    const declines = new Set();
    for (const code of scores ?? []) {
      const match = pattern.exec(code);
      if (match && Object.hasOwn(scoreNames, match[2])) {
        const source = continuity || match[2] === "overall" ? (match[1] === "committee" ? "委员会" : "主审") : "";
        declines.add(`${source}${scoreNames[match[2]]} ${match[3]}→${match[4]}`);
      }
      if (code === "length_edit:source_evidence_lost") declines.add("原稿引文缺失");
      if (code === "continuity:inferred_scores") declines.add("主审未给出完整评分");
    }
    const problems = [...declines];
    if (evidence.draft_non_whitespace_characters > evidence.chapter_hard_maximum) {
      problems.push(`正文 ${evidence.draft_non_whitespace_characters} 字，超过 ${evidence.chapter_hard_maximum} 字上限`);
    }
    const detail = problems.length ? `${problems.join("，")}。` : "";
    if (continuity) return `前文校订稿未通过复审。${detail}两稿均已保留，本次校订不能重试。`;
    return `精简稿未通过复审。${detail}原稿已保留，请查看本章审读记录。`;
  }
  if (reasons.includes("specialist_review_scope_requires_human_review")) {
    return "专项审读要求复核。已保留草稿，请检查审稿意见和对应原文。";
  }
  if (reasons.includes("chapter_attempt_limit_reached")) {
    return "本章已用完授权次数。已保留所有尝试记录，请核对失败原因。";
  }
  if (reasons.includes("plan_rebind_authorization_required")) {
    return "章纲已更新，自动授权已撤销或到期。旧稿已保留，重新起稿需要有效授权。";
  }
  const revised = evidence.replanned_draft;
  if (revised && reasons.includes("workflow_review_required")) {
    return "章纲已更新，旧稿仍需复核。处理审读意见后才能重新起稿。";
  }
  if (revised && recovery?.retry_allowed === true) {
    const balance = reasons.includes("provider_insufficient_balance") ? "请先恢复模型额度。" : "";
    return `${balance}章纲已从第 ${revised.from_revision} 版更新到第 ${revised.to_revision} 版。旧稿已保留，重试会按新章纲重新起稿，剩余 ${revised.remaining_attempts} 次。`;
  }
  if (recovery?.reasons?.includes("provider_insufficient_balance")) {
    const draftRetained =
      recovery.evidence?.draft_resumable === true &&
      Number(recovery.evidence?.draft_characters || 0) > 0;
    return draftRetained
      ? "文本模型额度不足。草稿已保留，但质量门未通过；额度恢复后点“重试”从草稿继续。"
      : "文本模型额度不足。当前正文未通过质量门；额度恢复后点“重试”继续生成。";
  }
  switch (recovery?.recommended_action) {
    case "accept_candidate":
      return "等待作者接受候选";
    case "refresh_plan":
      return "请刷新规划链";
    case "review_arc":
      return "请先处理 Arc Review";
    case "wait_for_workflow":
      return "Workflow 运行中";
    default:
      return "可继续处理";
  }
}
