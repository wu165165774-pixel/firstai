export const STATUS_LABELS = Object.freeze({
  planning: "规划中",
  writing: "写作中",
  archived: "已归档",
  drafting: "写作中",
  paused: "已暂停",
  completed: "已完成",
  ready: "就绪",
  not_required: "无需执行",
  waiting_for_workflow: "生成中",
  waiting_for_acceptance: "待接受",
  ready_to_import: "可导入正文",
  ready_to_retry: "可恢复",
  blocked_by_review: "评审阻断",
  blocked_by_stale_plan: "规划过期",
  blocked_by_prior_chapter: "前章阻断",
  arc_review_required: "需审阅故事弧",
  in_progress: "处理中",
  failed: "失败",
  queued: "排队中",
  running: "运行中",
  retrying: "重试中",
  cancelling: "取消中",
  succeeded: "已通过",
  resumable: "可恢复",
  review_required: "需要人工评审",
  draft_failed: "正文失败",
  review_failed: "评审失败",
  review_parse_failed: "评审解析失败",
  rewrite_failed: "改写失败",
  max_revisions_reached: "修订已达上限",
  stagnation_detected: "进展停滞",
  dead_letter: "死信",
  cancelled: "已取消",
  pending: "待处理",
  processing: "处理中",
  open: "待处理",
  acknowledged: "已知悉",
  resolved: "已解决（待复审）",
  wont_fix: "不修复（不绕过门禁）",
  planned: "已规划",
  active: "有效",
  revoked: "已撤销",
  expired: "已过期",
});

export function statusLabel(value) {
  return STATUS_LABELS[value] || value || "未知";
}

export function formatDate(value) {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return new Intl.DateTimeFormat("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(date);
}

export const BOOK_EDITION_COVER_MAX_BYTES = 5_000_000;

export function bookEditionCoverPayload({
  dataUrl,
  mediaType,
  byteLength,
  altText = "",
}) {
  if (!new Set(["image/png", "image/jpeg"]).has(mediaType)) {
    throw new Error("封面仅支持 PNG 或 JPEG 图片");
  }
  if (
    !Number.isInteger(byteLength) ||
    byteLength < 1 ||
    byteLength > BOOK_EDITION_COVER_MAX_BYTES
  ) {
    throw new Error("封面文件必须大于 0 且不超过 5 MB");
  }
  const prefix = `data:${mediaType};base64,`;
  if (typeof dataUrl !== "string" || !dataUrl.startsWith(prefix)) {
    throw new Error("无法读取封面文件");
  }
  const dataBase64 = dataUrl.slice(prefix.length);
  if (
    !dataBase64 ||
    dataBase64.length % 4 !== 0 ||
    !/^[A-Za-z0-9+/]+={0,2}$/.test(dataBase64)
  ) {
    throw new Error("封面文件编码无效");
  }
  return {
    media_type: mediaType,
    data_base64: dataBase64,
    alt_text: String(altText || "").trim(),
  };
}

export function progressPercent(accepted, total) {
  if (!total) return 0;
  return Math.min(100, Math.round((accepted / total) * 100));
}

export function pipelineStages(workspace) {
  const project = workspace.project;
  const bible = workspace.bible;
  const plan = workspace.plan;
  const arcs = workspace.arcs || [];
  const chapters = workspace.chapterPlans || [];
  const manuscripts = workspace.manuscripts || [];
  const freshArcs = arcs.filter((item) => !item.is_stale).length;
  const freshChapters = chapters.filter((item) => !item.is_stale).length;
  const accepted = manuscripts.filter((item) => item.accepted_revision).length;
  return [
    {
      key: "project",
      index: "01",
      title: "创作项目",
      detail: project ? `r${project.revision} · ${project.genre || "未设类型"}` : "尚未建立",
      state: project ? "ready" : "empty",
    },
    {
      key: "bible",
      index: "02",
      title: "故事圣经",
      detail: bible ? `r${bible.revision} · ${bible.characters?.length || 0} 位角色` : "尚未建立",
      state: bible ? "ready" : "empty",
    },
    {
      key: "plan",
      index: "03",
      title: "小说规划",
      detail: plan ? `r${plan.revision}${plan.is_stale ? " · 已过期" : " · 新鲜"}` : "尚未建立",
      state: !plan ? "empty" : plan.is_stale ? "warning" : "ready",
    },
    {
      key: "arcs",
      index: "04",
      title: "故事弧",
      detail: `${freshArcs}/${arcs.length} 个可用`,
      state: freshArcs ? "ready" : arcs.length ? "warning" : "empty",
    },
    {
      key: "chapters",
      index: "05",
      title: "章节规划",
      detail: `${freshChapters}/${chapters.length} 章可生产`,
      state: freshChapters ? "ready" : chapters.length ? "warning" : "empty",
    },
    {
      key: "manuscript",
      index: "06",
      title: "正式正文",
      detail: `${accepted}/${manuscripts.length} 章已接受`,
      state: accepted ? "ready" : manuscripts.length ? "warning" : "empty",
    },
  ];
}

export function latestApprovedRevision(revisions) {
  return [...(revisions || [])]
    .filter((item) => item.review_status === "approved")
    .sort((left, right) => right.revision - left.revision)[0] || null;
}

export function canImportWorkflow(run) {
  return Boolean(
    run &&
      run.execution_status === "succeeded" &&
      run.workflow_status === "completed" &&
      run.quality_gate_passed,
  );
}

export function latestWorkflowForRevisionTask(workflows, branchId, taskId) {
  return [...(workflows || [])]
    .filter(
      (run) =>
        run?.book_revision_branch_id === branchId &&
        run?.book_revision_task_id === taskId,
    )
    .sort((left, right) => {
      const leftTime = Date.parse(left?.updated_at || left?.created_at || "") || 0;
      const rightTime = Date.parse(right?.updated_at || right?.created_at || "") || 0;
      return rightTime - leftTime;
    })[0] || null;
}

export function revisionTaskStatus(task, workflow) {
  if (!workflow) return task?.status || "unknown";
  if (canImportWorkflow(workflow)) return "ready_to_import";
  return workflow.workflow_status || workflow.execution_status || "unknown";
}

export function manuscriptRevisionStatus(revision, acceptedRevision) {
  if (!revision) return "unknown";
  if (revision.is_accepted || revision.revision === acceptedRevision) {
    return "accepted";
  }
  return revision.review_status === "approved" ? "pending_acceptance" : "superseded";
}

export function manuscriptRevisionDiff(baseline, candidate, { maxSnippetLength = 180 } = {}) {
  const baselineText = String(baseline?.content || "");
  const candidateText = String(candidate?.content || "");
  if (baselineText === candidateText) {
    return {
      changed: false,
      baselineLength: baselineText.length,
      candidateLength: candidateText.length,
      firstChangeIndex: null,
      baselineSnippet: "",
      candidateSnippet: "",
    };
  }
  let prefix = 0;
  while (
    prefix < baselineText.length &&
    prefix < candidateText.length &&
    baselineText[prefix] === candidateText[prefix]
  ) prefix += 1;
  let suffix = 0;
  while (
    suffix < baselineText.length - prefix &&
    suffix < candidateText.length - prefix &&
    baselineText[baselineText.length - 1 - suffix] ===
      candidateText[candidateText.length - 1 - suffix]
  ) suffix += 1;
  const radius = Math.max(20, Math.floor(maxSnippetLength / 2));
  const baselineEnd = Math.min(baselineText.length - suffix, prefix + radius);
  const candidateEnd = Math.min(candidateText.length - suffix, prefix + radius);
  return {
    changed: true,
    baselineLength: baselineText.length,
    candidateLength: candidateText.length,
    firstChangeIndex: prefix,
    baselineSnippet: baselineText.slice(Math.max(0, prefix - radius), baselineEnd),
    candidateSnippet: candidateText.slice(Math.max(0, prefix - radius), candidateEnd),
  };
}

export function orchestrationMatchesManuscriptRevision(
  detail,
  { manuscriptChapterId, revision, workflowRunId } = {},
) {
  const step = detail?.steps?.find(
    (item) => item.sequence_no === detail.current_sequence_no,
  ) || detail?.steps?.find((item) => item.status === "waiting_for_acceptance");
  return Boolean(
    step &&
      step.manuscript_chapter_id === manuscriptChapterId &&
      Number(step.candidate_revision) === Number(revision) &&
      step.workflow_run_id === workflowRunId,
  );
}

export function projectionTone(status) {
  if (status === "completed") return "success";
  if (status === "failed") return "danger";
  if (status === "processing") return "active";
  return "warning";
}

export function revisionAssessmentTone(status) {
  if (status === "blocked") return "danger";
  if (status === "recheck_required") return "active";
  if (status === "complete") return "success";
  return "warning";
}

export function revisionAssessmentLabel(status) {
  return {
    awaiting_acceptance: "等待接受候选",
    recheck_required: "待复查与重放",
    blocked: "已阻断",
    complete: "已完成",
  }[status] || statusLabel(status);
}

export function revisionAssessmentActionLabel(action) {
  return {
    history: "动作历史",
    generate_candidate: "生成修订候选",
    accept_candidate: "接受修订候选",
    retry_fact_projection: "重试事实投影",
    retry_story_state_projection: "重试 Story State 投影",
    run_continuity_recheck: "执行连续性复查",
    replay_story_state: "重放 Story State",
    refresh_book_review: "刷新全书审核",
    run_post_acceptance_batch: "按计划执行接受后动作",
  }[action] || action;
}

export function revisionAssessmentActionSummary(action) {
  const result = action?.result || {};
  if (action?.status === "processing" && !Object.keys(result).length) {
    return "处理中 · 已保存 checkpoint";
  }
  if (Array.isArray(result.steps)) {
    const completed = result.steps.filter((step) =>
      ["completed", "skipped"].includes(step?.status),
    ).length;
    const failed = result.steps.filter((step) => step?.status === "failed").length;
    const blocked = result.steps.filter((step) => step?.status === "blocked").length;
    const processing = result.steps.filter((step) => step?.status === "processing").length;
    return `步骤 ${completed}/${result.steps.length} 完成${failed ? ` · ${failed} 步失败` : ""}${blocked ? ` · ${blocked} 步阻断` : ""}${processing ? ` · ${processing} 步处理中` : ""}`;
  }
  const projectionStatuses = Object.values(result.projection_status || {});
  if (projectionStatuses.length) {
    const unsettled = new Set(["pending", "processing", "failed", "missing", "unknown", "blocked"]);
    const completed = projectionStatuses.filter((status) => !unsettled.has(status)).length;
    const failed = projectionStatuses.filter((status) => status === "failed").length;
    const blocked = projectionStatuses.filter((status) => status === "blocked").length;
    return `章节 ${completed}/${projectionStatuses.length} 完成${failed ? ` · ${failed} 章失败` : ""}${blocked ? ` · ${blocked} 章阻断` : ""}`;
  }
  if (Array.isArray(result.checked_chapters)) {
    return `检查 ${result.checked_chapters.length} 章 · ${Number(result.finding_count || 0)} 个问题`;
  }
  if (result.snapshot_token) {
    return `全书审核 ${result.status || "unknown"} · ${Number(result.finding_count || 0)} 个问题`;
  }
  if (action?.blockers?.length) return action.blockers[0].message;
  return action?.writes_performed ? "已执行权威投影写入" : "只读动作已完成";
}

/**
 * Return an append-only idempotency key for an explicitly authorized
 * post-acceptance action.
 *
 * The first attempt keeps the stable branch/assessment/action key so repeated
 * submissions are safely idempotent.  A failed attempt must not be replayed
 * forever, though: the next click receives a retry suffix while preserving the
 * original failure in the action ledger.  Once an attempt completed, reuse its
 * key and let the API return the recorded result idempotently.
 */
export function revisionAssessmentActionIdempotencyKey(
  branchId,
  assessmentDigest,
  action,
  history = [],
) {
  const base = `book-revision-action:${branchId}:${assessmentDigest}:${action}`;
  const matching = (history || [])
    .filter(
      (item) =>
        item?.action === action &&
        item?.assessment_digest === assessmentDigest &&
        typeof item?.idempotency_key === "string",
    )
    .sort((left, right) => {
      const leftTime = Date.parse(left?.created_at || "") || 0;
      const rightTime = Date.parse(right?.created_at || "") || 0;
      return rightTime - leftTime;
    });
  if (!matching.length) return base;
  const completed = matching.find((item) => item.status === "completed");
  if (completed) return completed.idempotency_key;

  const retryPrefix = `${base}:retry:`;
  const retryNumbers = matching
    .map((item) =>
      item.idempotency_key.startsWith(retryPrefix)
        ? Number(item.idempotency_key.slice(retryPrefix.length))
        : 0,
    )
    .filter((value) => Number.isInteger(value) && value > 0);
  const nextRetry = Math.max(0, ...retryNumbers) + 1;
  return `${base}:retry:${nextRetry}`;
}

/**
 * Return a stable, append-only key for an explicitly confirmed action plan.
 * A failed batch gets a new attempt key; a completed batch remains safely
 * idempotent when the operator re-submits the same confirmation.
 */
export function revisionAssessmentBatchIdempotencyKey(
  branchId,
  planDigest,
  actions = [],
  history = [],
) {
  const actionDigest = Array.from(actions || []).join(",");
  const base = `book-revision-batch:${branchId}:${planDigest}:${actionDigest}`;
  const matching = (history || [])
    .filter(
      (item) =>
        item?.action === "run_post_acceptance_batch" &&
        item?.result?.plan_digest === planDigest &&
        Array.isArray(item?.result?.actions) &&
        item.result.actions.join(",") === actionDigest &&
        typeof item?.idempotency_key === "string",
    )
    .sort((left, right) => {
      const leftTime = Date.parse(left?.created_at || "") || 0;
      const rightTime = Date.parse(right?.created_at || "") || 0;
      return rightTime - leftTime;
    });
  if (!matching.length) return base;
  const completed = matching.find((item) => item.status === "completed");
  if (completed) return completed.idempotency_key;
  const retryPrefix = `${base}:retry:`;
  const retryNumbers = matching
    .map((item) =>
      item.idempotency_key.startsWith(retryPrefix)
        ? Number(item.idempotency_key.slice(retryPrefix.length))
        : 0,
    )
    .filter((value) => Number.isInteger(value) && value > 0);
  return `${base}:retry:${Math.max(0, ...retryNumbers) + 1}`;
}

export function revisionActionAuthorizationIdempotencyKey(
  branchId,
  planDigest,
  actions = [],
  authorizations = [],
) {
  const actionDigest = Array.from(actions || []).join(",");
  const base = `book-revision-authorization:${branchId}:${planDigest}:${actionDigest}`;
  const matching = (authorizations || [])
    .filter(
      (item) =>
        item?.plan_digest === planDigest &&
        Array.isArray(item?.actions) &&
        item.actions.join(",") === actionDigest &&
        typeof item?.idempotency_key === "string",
    )
    .sort((left, right) => {
      const leftTime = Date.parse(left?.created_at || "") || 0;
      const rightTime = Date.parse(right?.created_at || "") || 0;
      return rightTime - leftTime;
    });
  const active = matching.find((item) => item.status === "active");
  if (active) return active.idempotency_key;
  const retryPrefix = `${base}:retry:`;
  const retryNumbers = matching
    .map((item) =>
      item.idempotency_key.startsWith(retryPrefix)
        ? Number(item.idempotency_key.slice(retryPrefix.length))
        : 0,
    )
    .filter((value) => Number.isInteger(value) && value > 0);
  return matching.length
    ? `${base}:retry:${Math.max(0, ...retryNumbers) + 1}`
    : base;
}

export function revisionAuthorizedBatchIdempotencyKey(
  authorization,
  history = [],
) {
  const authorizationId = authorization?.authorization_id || "missing";
  const revision = Number(authorization?.revision || 0);
  const base = `book-revision-authorized-batch:${authorizationId}:r${revision}`;
  const matching = (history || [])
    .filter(
      (item) =>
        item?.action === "run_post_acceptance_batch" &&
        item?.result?.execution_mode === "authorized" &&
        item?.result?.authorization_id === authorizationId &&
        Number(item?.result?.authorization_revision) === revision,
    )
    .sort((left, right) => {
      const leftTime = Date.parse(left?.created_at || "") || 0;
      const rightTime = Date.parse(right?.created_at || "") || 0;
      return rightTime - leftTime;
    });
  const completed = matching.find((item) => item.status === "completed");
  if (completed) return completed.idempotency_key;
  const retryPrefix = `${base}:retry:`;
  const retryNumbers = matching
    .map((item) =>
      item.idempotency_key.startsWith(retryPrefix)
        ? Number(item.idempotency_key.slice(retryPrefix.length))
        : 0,
    )
    .filter((value) => Number.isInteger(value) && value > 0);
  return matching.length
    ? `${base}:retry:${Math.max(0, ...retryNumbers) + 1}`
    : base;
}

export function revisionActionCoordinatorStartIdempotencyKey(
  branchId,
  authorization,
  actions = [],
) {
  const authorizationId = authorization?.authorization_id || "missing";
  const revision = Number(authorization?.revision || 0);
  const actionDigest = Array.from(actions || []).join(",");
  return `book-revision-coordinator:${branchId}:${authorizationId}:r${revision}:${actionDigest}`;
}

export function revisionActionCoordinatorAdvanceIdempotencyKey(
  coordinator,
) {
  const coordinatorId = coordinator?.coordinator_id || "missing";
  const revision = Number(coordinator?.revision || 0);
  const index = Number(coordinator?.current_action_index || 0);
  const attempt = Number(coordinator?.current_action_attempt || 0);
  return `book-revision-coordinator-advance:${coordinatorId}:r${revision}:i${index}:a${attempt + 1}`;
}

export function revisionActionCoordinatorLabel(status) {
  return {
    ready: "待继续",
    running: "运行中",
    waiting: "等待动作完成",
    completed: "已完成",
    failed: "已停止",
    cancelled: "已取消",
  }[status] || statusLabel(status);
}

export function revisionActionCoordinatorTone(status) {
  if (status === "completed") return "success";
  if (status === "failed" || status === "cancelled") return "danger";
  if (status === "running" || status === "waiting") return "active";
  return "pending";
}

export function chapterTitle(chapter, chapterPlans) {
  const plan = (chapterPlans || []).find(
    (item) => item.chapter_plan_id === chapter?.chapter_plan_id,
  );
  return plan?.title || `第 ${chapter?.chapter_number || "—"} 章`;
}
