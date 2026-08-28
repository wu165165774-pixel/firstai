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

export function canRetryOrchestration(status) {
  return ["failed", "waiting_for_acceptance"].includes(status);
}
