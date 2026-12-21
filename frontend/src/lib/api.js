const API_ROOT = import.meta.env?.VITE_API_ROOT || "/api/v1";
const TOKEN_STORAGE_KEY = "novelforge.accessToken";
let accessToken = "";

try {
  accessToken = globalThis.sessionStorage?.getItem(TOKEN_STORAGE_KEY) || "";
} catch {
  accessToken = "";
}

export function setAccessToken(value, { persist = true } = {}) {
  accessToken = String(value || "").trim();
  if (!persist) return;
  try {
    if (accessToken) globalThis.sessionStorage?.setItem(TOKEN_STORAGE_KEY, accessToken);
    else globalThis.sessionStorage?.removeItem(TOKEN_STORAGE_KEY);
  } catch {
    // In-memory authentication still works when browser storage is unavailable.
  }
}

export function getAccessToken() {
  return accessToken;
}

export class ApiError extends Error {
  constructor(message, { status = 0, detail = null } = {}) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

function errorMessage(payload, status) {
  const detail = payload?.detail ?? payload?.message;
  if (typeof detail === "string") return detail;
  if (detail && typeof detail.message === "string") return detail.message;
  if (Array.isArray(detail)) {
    return detail.map((item) => item.msg || JSON.stringify(item)).join("；");
  }
  return `请求失败（HTTP ${status}）`;
}

export async function request(path, options = {}) {
  const headers = new Headers(options.headers || {});
  if (options.body !== undefined && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json; charset=utf-8");
  }
  if (accessToken && !headers.has("Authorization")) {
    headers.set("Authorization", `Bearer ${accessToken}`);
  }
  const response = await fetch(`${API_ROOT}${path}`, {
    ...options,
    headers,
    body:
      options.body === undefined || typeof options.body === "string"
        ? options.body
        : JSON.stringify(options.body),
  });
  const payload = await response.json().catch(() => null);
  if (!response.ok) {
    throw new ApiError(errorMessage(payload, response.status), {
      status: response.status,
      detail: payload?.detail,
    });
  }
  return payload?.data ?? payload;
}

function attachmentFilename(response, fallback) {
  const disposition = response.headers.get("Content-Disposition") || "";
  const encoded = disposition.match(/filename\*=UTF-8''([^;]+)/i)?.[1];
  if (encoded) {
    try {
      return decodeURIComponent(encoded);
    } catch {
      // Fall through to the ASCII filename supplied by the backend.
    }
  }
  return disposition.match(/filename="([^"]+)"/i)?.[1] || fallback;
}

export async function download(path, { fallbackFilename = "download.bin" } = {}) {
  const headers = new Headers();
  if (accessToken) headers.set("Authorization", `Bearer ${accessToken}`);
  const response = await fetch(`${API_ROOT}${path}`, { headers });
  if (!response.ok) {
    const payload = await response.json().catch(() => null);
    throw new ApiError(errorMessage(payload, response.status), {
      status: response.status,
      detail: payload?.detail,
    });
  }
  return {
    blob: await response.blob(),
    filename: attachmentFilename(response, fallbackFilename),
    manifestSha256: response.headers.get("X-NovelForge-Manifest-SHA256") || "",
    acceptedChapterCount: Number(
      response.headers.get("X-NovelForge-Accepted-Chapters") || 0,
    ),
  };
}

const query = (values) => {
  const params = new URLSearchParams();
  Object.entries(values).forEach(([key, value]) => {
    if (value !== "" && value !== null && value !== undefined) {
      params.set(key, String(value));
    }
  });
  const encoded = params.toString();
  return encoded ? `?${encoded}` : "";
};

export const api = {
  health: () => request("/health"),
  identity: () => request("/auth/me"),
  listProviders: ({ probe = false, timeoutMs = 3000 } = {}) =>
    request(`/providers${query({ probe, timeout_ms: timeoutMs })}`),
  testProvider: (payload) =>
    request("/providers/test", { method: "POST", body: payload }),
  listProjects: (userId) =>
    request(`/novels${query({ user_id: userId, limit: 200 })}`),
  createProject: (payload) =>
    request("/novels", { method: "POST", body: payload }),
  getProject: (novelId) => request(`/novels/${novelId}`),
  getBookBrief: (novelId) => request(`/novels/${novelId}/book-brief`),
  listBookBriefRevisions: (novelId, { limit = 20, offset = 0 } = {}) =>
    request(`/novels/${novelId}/book-brief/revisions${query({ limit, offset })}`),
  getBookBriefRevision: (novelId, revision) =>
    request(`/novels/${novelId}/book-brief/revisions/${revision}`),
  getBookBriefSource: (novelId, projectRevision) =>
    request(`/novels/${novelId}/book-brief/sources/${projectRevision}`),
  updateBookBrief: (novelId, payload) =>
    request(`/novels/${novelId}/book-brief`, {
      method: "PATCH",
      body: payload,
    }),
  listBlueprintRuns: (novelId, userId, { limit = 100 } = {}) =>
    request(
      `/novels/${novelId}/blueprints/runs${query({
        user_id: userId,
        limit,
      })}`,
    ),
  getBlueprintRun: (novelId, runId, userId) =>
    request(
      `/novels/${novelId}/blueprints/runs/${runId}${query({
        user_id: userId,
      })}`,
    ),
  createBlueprintRun: (novelId, payload, { idempotencyKey } = {}) =>
    request(`/novels/${novelId}/blueprints/runs`, {
      method: "POST",
      headers: idempotencyKey
        ? { "Idempotency-Key": idempotencyKey }
        : {},
      body: payload,
    }),
  resumeBlueprintRun: (novelId, runId, payload) =>
    request(`/novels/${novelId}/blueprints/runs/${runId}/resume`, {
      method: "POST",
      body: payload,
    }),
  updateBlueprintRunCandidate: (novelId, runId, payload) =>
    request(`/novels/${novelId}/blueprints/runs/${runId}/candidate`, {
      method: "PATCH",
      body: payload,
    }),
  listBlueprintCandidateRevisions: (
    novelId,
    runId,
    userId,
    { limit = 100 } = {},
  ) =>
    request(
      `/novels/${novelId}/blueprints/runs/${runId}/candidate/revisions${query({
        user_id: userId,
        limit,
      })}`,
    ),
  getBlueprintAcceptanceImpact: (novelId, runId, userId) =>
    request(
      `/novels/${novelId}/blueprints/runs/${runId}/candidate/impact${query({
        user_id: userId,
      })}`,
    ),
  compileBlueprintFullBook: (
    novelId,
    runId,
    userId,
    {
      preferredArcChapterCount = 8,
      fallbackChapterWordCount = 3000,
      toleranceRatio = 0.05,
    } = {},
  ) =>
    request(
      `/novels/${novelId}/blueprints/runs/${runId}/candidate/full-book-compilation${query({
        user_id: userId,
        preferred_arc_chapter_count: preferredArcChapterCount,
        fallback_chapter_word_count: fallbackChapterWordCount,
        tolerance_ratio: toleranceRatio,
      })}`,
    ),
  saveBlueprintFullBookCompilation: (novelId, runId, payload) =>
    request(
      `/novels/${novelId}/blueprints/runs/${runId}/candidate/full-book-compilation`,
      { method: "POST", body: payload },
    ),
  listBlueprintArcCandidates: (
    novelId,
    runId,
    userId,
    { compilationRevision } = {},
  ) =>
    request(
      `/novels/${novelId}/blueprints/runs/${runId}/candidate/story-arcs${query({
        user_id: userId,
        compilation_revision: compilationRevision,
      })}`,
    ),
  generateBlueprintArcCandidateBatch: (novelId, runId, payload) =>
    request(
      `/novels/${novelId}/blueprints/runs/${runId}/candidate/story-arcs/generate-batch`,
      { method: "POST", body: payload },
    ),
  listBlueprintArcCandidateHistory: (
    novelId,
    runId,
    volumeNumber,
    arcNumber,
    userId,
    { compilationRevision } = {},
  ) =>
    request(
      `/novels/${novelId}/blueprints/runs/${runId}/candidate/story-arcs/${volumeNumber}/${arcNumber}/revisions${query({
        user_id: userId,
        compilation_revision: compilationRevision,
      })}`,
    ),
  diffBlueprintArcCandidateRevisions: (
    novelId,
    runId,
    volumeNumber,
    arcNumber,
    userId,
    {
      compilationRevision,
      fromCandidateRevision,
      toCandidateRevision,
      maxChanges = 500,
    } = {},
  ) =>
    request(
      `/novels/${novelId}/blueprints/runs/${runId}/candidate/story-arcs/${volumeNumber}/${arcNumber}/revisions/diff${query({
        user_id: userId,
        compilation_revision: compilationRevision,
        from_candidate_revision: fromCandidateRevision,
        to_candidate_revision: toCandidateRevision,
        max_changes: maxChanges,
      })}`,
    ),
  updateBlueprintArcCandidate: (
    novelId,
    runId,
    volumeNumber,
    arcNumber,
    compilationRevision,
    payload,
  ) =>
    request(
      `/novels/${novelId}/blueprints/runs/${runId}/candidate/story-arcs/${volumeNumber}/${arcNumber}${query({
        compilation_revision: compilationRevision,
      })}`,
      { method: "PATCH", body: payload },
    ),
  restoreBlueprintArcCandidateRevision: (
    novelId,
    runId,
    volumeNumber,
    arcNumber,
    candidateRevision,
    compilationRevision,
    payload,
  ) =>
    request(
      `/novels/${novelId}/blueprints/runs/${runId}/candidate/story-arcs/${volumeNumber}/${arcNumber}/revisions/${candidateRevision}/restore${query({
        compilation_revision: compilationRevision,
      })}`,
      { method: "POST", body: payload },
    ),
  listBlueprintChapterCandidates: (
    novelId,
    runId,
    userId,
    { compilationRevision } = {},
  ) =>
    request(
      `/novels/${novelId}/blueprints/runs/${runId}/candidate/chapters${query({
        user_id: userId,
        compilation_revision: compilationRevision,
      })}`,
    ),
  generateBlueprintChapterCandidateBatch: (novelId, runId, payload) =>
    request(
      `/novels/${novelId}/blueprints/runs/${runId}/candidate/chapters/generate-batch`,
      { method: "POST", body: payload },
    ),
  listBlueprintChapterCandidateHistory: (
    novelId,
    runId,
    chapterNumber,
    userId,
    { compilationRevision } = {},
  ) =>
    request(
      `/novels/${novelId}/blueprints/runs/${runId}/candidate/chapters/${chapterNumber}/revisions${query({
        user_id: userId,
        compilation_revision: compilationRevision,
      })}`,
    ),
  diffBlueprintChapterCandidateRevisions: (
    novelId,
    runId,
    chapterNumber,
    userId,
    {
      compilationRevision,
      fromCandidateRevision,
      toCandidateRevision,
      maxChanges = 500,
    } = {},
  ) =>
    request(
      `/novels/${novelId}/blueprints/runs/${runId}/candidate/chapters/${chapterNumber}/revisions/diff${query({
        user_id: userId,
        compilation_revision: compilationRevision,
        from_candidate_revision: fromCandidateRevision,
        to_candidate_revision: toCandidateRevision,
        max_changes: maxChanges,
      })}`,
    ),
  updateBlueprintChapterCandidate: (
    novelId,
    runId,
    chapterNumber,
    compilationRevision,
    payload,
  ) =>
    request(
      `/novels/${novelId}/blueprints/runs/${runId}/candidate/chapters/${chapterNumber}${query({
        compilation_revision: compilationRevision,
      })}`,
      { method: "PATCH", body: payload },
    ),
  restoreBlueprintChapterCandidateRevision: (
    novelId,
    runId,
    chapterNumber,
    candidateRevision,
    compilationRevision,
    payload,
  ) =>
    request(
      `/novels/${novelId}/blueprints/runs/${runId}/candidate/chapters/${chapterNumber}/revisions/${candidateRevision}/restore${query({
        compilation_revision: compilationRevision,
      })}`,
      { method: "POST", body: payload },
    ),
  validateBlueprintFullBook: (novelId, runId, userId) =>
    request(
      `/novels/${novelId}/blueprints/runs/${runId}/candidate/full-book-validation${query({
        user_id: userId,
      })}`,
    ),
  getBlueprintCandidateRevision: (novelId, runId, candidateRevision, userId) =>
    request(
      `/novels/${novelId}/blueprints/runs/${runId}/candidate/revisions/${candidateRevision}${query({
        user_id: userId,
      })}`,
    ),
  diffBlueprintCandidateRevisions: (
    novelId,
    runId,
    userId,
    fromCandidateRevision,
    toCandidateRevision,
    { maxChanges = 500 } = {},
  ) =>
    request(
      `/novels/${novelId}/blueprints/runs/${runId}/candidate/revisions/diff${query({
        user_id: userId,
        from_candidate_revision: fromCandidateRevision,
        to_candidate_revision: toCandidateRevision,
        max_changes: maxChanges,
      })}`,
    ),
  restoreBlueprintCandidateRevision: (
    novelId,
    runId,
    candidateRevision,
    payload,
  ) =>
    request(
      `/novels/${novelId}/blueprints/runs/${runId}/candidate/revisions/${candidateRevision}/restore`,
      { method: "POST", body: payload },
    ),
  revalidateBlueprintRun: (novelId, runId, payload) =>
    request(`/novels/${novelId}/blueprints/runs/${runId}/revalidate`, {
      method: "POST",
      body: payload,
    }),
  runBlueprintCoverageAdvisory: (novelId, runId, payload) =>
    request(
      `/novels/${novelId}/blueprints/runs/${runId}/candidate/coverage-advisory`,
      { method: "POST", body: payload },
    ),
  runBlueprintCriticAdvisory: (novelId, runId, payload) =>
    request(
      `/novels/${novelId}/blueprints/runs/${runId}/candidate/critic-advisory`,
      { method: "POST", body: payload },
    ),
  acceptBlueprintRun: (novelId, runId, payload) =>
    request(`/novels/${novelId}/blueprints/runs/${runId}/accept`, {
      method: "POST",
      body: payload,
    }),
  acceptBlueprintFullBook: (novelId, runId, payload) =>
    request(
      `/novels/${novelId}/blueprints/runs/${runId}/accept-full-book`,
      { method: "POST", body: payload },
    ),
  cancelBlueprintRun: (novelId, runId, payload) =>
    request(`/novels/${novelId}/blueprints/runs/${runId}/cancel`, {
      method: "POST",
      body: payload,
    }),
  exportNovel: (novelId) =>
    download(`/novels/${novelId}/export`, {
      fallbackFilename: `novelforge-${novelId}.zip`,
    }),
  exportBookEdition: (novelId, editionId, editionNumber = 1) =>
    download(`/novels/${novelId}/editions/${editionId}/export`, {
      fallbackFilename: `novelforge-${novelId}-edition-${editionNumber}.zip`,
    }),
  exportBookEditionFormat: (novelId, editionId, format, editionNumber = 1) =>
    download(`/novels/${novelId}/editions/${editionId}/export/${format}`, {
      fallbackFilename: `novelforge-${novelId}-edition-${editionNumber}.${format}`,
    }),
  getBible: (novelId) => request(`/novels/${novelId}/story-bible`),
  updateBible: (novelId, payload) =>
    request(`/novels/${novelId}/story-bible`, { method: "PUT", body: payload }),
  generateStoryBibleCandidate: (novelId, payload, { signal } = {}) =>
    request(`/novels/${novelId}/story-bible/generate`, {
      method: "POST",
      body: payload,
      signal,
    }),
  acceptStoryBibleCandidate: (novelId, payload) =>
    request(`/novels/${novelId}/story-bible/accept`, {
      method: "POST",
      body: payload,
    }),
  alignStoryBibleEntities: (novelId, payload) =>
    request(`/novels/${novelId}/story-bible/entities/align`, {
      method: "POST",
      body: payload,
    }),
  getPlan: (novelId) => request(`/novels/${novelId}/plan`),
  updatePlan: (novelId, payload) =>
    request(`/novels/${novelId}/plan`, { method: "PUT", body: payload }),
  listArcs: (novelId) => request(`/novels/${novelId}/arcs?limit=500`),
  getArcReview: (novelId, arcId, expectedArcRevision = null) =>
    request(
      `/novels/${novelId}/arcs/${arcId}/review${query({
        expected_arc_revision: expectedArcRevision,
      })}`,
    ),
  getBookReview: (novelId, expectedProjectRevision = null) =>
    request(
      `/novels/${novelId}/book-review${query({
        expected_project_revision: expectedProjectRevision,
      })}`,
    ),
  listBookReviewFindings: (novelId, snapshotToken = null) =>
    request(
      `/novels/${novelId}/book-review/findings${query({
        snapshot_token: snapshotToken,
      })}`,
    ),
  updateBookReviewFinding: (novelId, findingId, payload) =>
    request(
      `/novels/${novelId}/book-review/findings/${findingId}`,
      { method: "PATCH", body: payload },
    ),
  listBookRevisionBranches: (novelId) =>
    request(`/novels/${novelId}/book-review/revision-branches`),
  getBookRevisionBranch: (novelId, branchId) =>
    request(`/novels/${novelId}/book-review/revision-branches/${branchId}`),
  getBookRevisionPostAcceptanceAssessment: (novelId, branchId) =>
    request(
      `/novels/${novelId}/book-review/revision-branches/${branchId}/post-acceptance-assessment`,
    ),
  getBookRevisionContinuityRecheckReport: (novelId, branchId) =>
    request(
      `/novels/${novelId}/book-review/revision-branches/${branchId}/post-acceptance-assessment/continuity-recheck`,
    ),
  getBookRevisionAssessmentActionPlan: (novelId, branchId) =>
    request(
      `/novels/${novelId}/book-review/revision-branches/${branchId}/post-acceptance-assessment/action-plan`,
    ),
  listBookRevisionAssessmentActions: (novelId, branchId, limit = 100) =>
    request(
      `/novels/${novelId}/book-review/revision-branches/${branchId}/post-acceptance-assessment/actions?limit=${encodeURIComponent(limit)}`,
    ),
  executeBookRevisionAssessmentAction: (novelId, branchId, payload) =>
    request(
      `/novels/${novelId}/book-review/revision-branches/${branchId}/post-acceptance-assessment/actions`,
      { method: "POST", body: payload },
    ),
  executeBookRevisionAssessmentBatch: (novelId, branchId, payload) =>
    request(
      `/novels/${novelId}/book-review/revision-branches/${branchId}/post-acceptance-assessment/action-plan/execute`,
      { method: "POST", body: payload },
    ),
  listBookRevisionActionAuthorizations: (novelId, branchId, limit = 100) =>
    request(
      `/novels/${novelId}/book-review/revision-branches/${branchId}/post-acceptance-assessment/action-plan/authorizations?limit=${encodeURIComponent(limit)}`,
    ),
  createBookRevisionActionAuthorization: (novelId, branchId, payload) =>
    request(
      `/novels/${novelId}/book-review/revision-branches/${branchId}/post-acceptance-assessment/action-plan/authorizations`,
      { method: "POST", body: payload },
    ),
  revokeBookRevisionActionAuthorization: (
    novelId,
    branchId,
    authorizationId,
    payload,
  ) =>
    request(
      `/novels/${novelId}/book-review/revision-branches/${branchId}/post-acceptance-assessment/action-plan/authorizations/${authorizationId}/revoke`,
      { method: "POST", body: payload },
    ),
  listBookRevisionActionCoordinators: (novelId, branchId, limit = 100) =>
    request(
      `/novels/${novelId}/book-review/revision-branches/${branchId}/post-acceptance-assessment/coordinators?limit=${encodeURIComponent(limit)}`,
    ),
  createBookRevisionActionCoordinator: (novelId, branchId, payload) =>
    request(
      `/novels/${novelId}/book-review/revision-branches/${branchId}/post-acceptance-assessment/coordinators`,
      { method: "POST", body: payload },
    ),
  getBookRevisionActionCoordinator: (novelId, branchId, coordinatorId) =>
    request(
      `/novels/${novelId}/book-review/revision-branches/${branchId}/post-acceptance-assessment/coordinators/${coordinatorId}`,
    ),
  advanceBookRevisionActionCoordinator: (
    novelId,
    branchId,
    coordinatorId,
    payload,
  ) =>
    request(
      `/novels/${novelId}/book-review/revision-branches/${branchId}/post-acceptance-assessment/coordinators/${coordinatorId}/advance`,
      { method: "POST", body: payload },
    ),
  executeAuthorizedBookRevisionAssessmentBatch: (novelId, branchId, payload) =>
    request(
      `/novels/${novelId}/book-review/revision-branches/${branchId}/post-acceptance-assessment/action-plan/authorized-execute`,
      { method: "POST", body: payload },
    ),
  getBookRevisionExecutionPlan: (novelId, branchId) =>
    request(
      `/novels/${novelId}/book-review/revision-branches/${branchId}/execution-plan`,
    ),
  enqueueBookRevisionTask: (
    novelId,
    branchId,
    taskId,
    payload,
    { idempotencyKey, priority = 0 } = {},
  ) =>
    request(
      `/novels/${novelId}/book-review/revision-branches/${branchId}/tasks/${taskId}/enqueue`,
      {
        method: "POST",
        headers: {
          ...(idempotencyKey ? { "Idempotency-Key": idempotencyKey } : {}),
          "X-Workflow-Priority": String(priority),
        },
        body: payload,
      },
    ),
  createBookRevisionBranch: (novelId, payload) =>
    request(`/novels/${novelId}/book-review/revision-branches`, {
      method: "POST",
      body: payload,
    }),
  listBookEditions: (novelId) =>
    request(`/novels/${novelId}/editions?limit=100`),
  getBookEdition: (novelId, editionId) =>
    request(`/novels/${novelId}/editions/${editionId}`),
  createBookEdition: (novelId, payload) =>
    request(`/novels/${novelId}/editions`, { method: "POST", body: payload }),
  createArc: (novelId, payload) =>
    request(`/novels/${novelId}/arcs`, { method: "POST", body: payload }),
  updateArc: (novelId, arcId, payload) =>
    request(`/novels/${novelId}/arcs/${arcId}`, { method: "PUT", body: payload }),
  listChapterPlans: (novelId) =>
    request(`/novels/${novelId}/chapter-plans?limit=500`),
  createChapterPlan: (novelId, payload) =>
    request(`/novels/${novelId}/chapter-plans`, { method: "POST", body: payload }),
  updateChapterPlan: (novelId, chapterPlanId, payload) =>
    request(`/novels/${novelId}/chapter-plans/${chapterPlanId}`, {
      method: "PUT",
      body: payload,
    }),
  generatePlanCandidate: (novelId, payload, { signal } = {}) =>
    request(`/novels/${novelId}/planner/generate`, {
      method: "POST",
      body: payload,
      signal,
    }),
  acceptPlanCandidate: (novelId, payload) =>
    request(`/novels/${novelId}/planner/accept`, {
      method: "POST",
      body: payload,
    }),
  listWorkflows: (novelId) =>
    request(`/workflows/runs${query({ novel_id: novelId, limit: 100 })}`),
  getWorkflow: (runId) => request(`/workflows/runs/${runId}`),
  cancelWorkflow: (runId) =>
    request(`/workflows/runs/${runId}/cancel`, { method: "POST" }),
  resumeWorkflow: (runId, requestOverrides = {}) =>
    request(`/workflows/runs/${runId}/resume`, {
      method: "POST",
      body: { request_overrides: requestOverrides },
    }),
  enqueueWorkflow: (payload, { idempotencyKey, priority = 0 } = {}) =>
    request("/workflows/chapter/runs/async", {
      method: "POST",
      headers: {
        ...(idempotencyKey ? { "Idempotency-Key": idempotencyKey } : {}),
        "X-Workflow-Priority": String(priority),
      },
      body: payload,
    }),
  listManuscripts: (novelId) =>
    request(`/novels/${novelId}/manuscript/chapters?limit=500`),
  getManuscript: (novelId, chapterId) =>
    request(`/novels/${novelId}/manuscript/chapters/${chapterId}`),
  listRevisions: (novelId, chapterId) =>
    request(
      `/novels/${novelId}/manuscript/chapters/${chapterId}/revisions?limit=200`,
    ),
  importWorkflow: (novelId, runId, expectedRevision = null) =>
    request(`/novels/${novelId}/manuscript/chapters/import-workflow`, {
      method: "POST",
      body: {
        workflow_run_id: runId,
        expected_manuscript_revision: expectedRevision,
      },
    }),
  acceptRevision: (novelId, chapterId, revision, expectedRevision) =>
    request(
      `/novels/${novelId}/manuscript/chapters/${chapterId}/revisions/${revision}/accept`,
      { method: "POST", body: { expected_manuscript_revision: expectedRevision } },
    ),
  getProjection: (novelId, chapterId, revision) =>
    request(
      `/novels/${novelId}/manuscript/chapters/${chapterId}/revisions/${revision}/fact-projection`,
    ),
  retryProjection: (novelId, chapterId, revision) =>
    request(
      `/novels/${novelId}/manuscript/chapters/${chapterId}/revisions/${revision}/fact-projection/retry`,
      { method: "POST" },
    ),
  listOrchestrations: (novelId) =>
    request(`/novels/${novelId}/orchestrations?limit=100`),
  getOrchestration: (novelId, orchestrationId) =>
    request(`/novels/${novelId}/orchestrations/${orchestrationId}`),
  getOrchestrationRecovery: (novelId, orchestrationId, expectedRevision = null) =>
    request(
      `/novels/${novelId}/orchestrations/${orchestrationId}/recovery${query({
        expected_revision: expectedRevision,
      })}`,
    ),
  recoverOrchestration: (novelId, orchestrationId, revision, action, { resetAttempts = true } = {}) =>
    request(`/novels/${novelId}/orchestrations/${orchestrationId}/recovery`, {
      method: "POST",
      body: {
        expected_revision: revision,
        action,
        reset_attempts: resetAttempts,
      },
    }),
  createOrchestration: (novelId, payload, idempotencyKey) =>
    request(`/novels/${novelId}/orchestrations`, {
      method: "POST",
      headers: { "Idempotency-Key": idempotencyKey },
      body: payload,
    }),
  controlOrchestration: (novelId, orchestrationId, action, revision) =>
    request(`/novels/${novelId}/orchestrations/${orchestrationId}/${action}`, {
      method: "POST",
      body: { expected_revision: revision },
    }),
  updateOrchestrationAuthorization: (
    novelId,
    orchestrationId,
    revision,
    authorization,
  ) =>
    request(
      `/novels/${novelId}/orchestrations/${orchestrationId}/update-authorization`,
      {
        method: "POST",
        body: { expected_revision: revision, ...authorization },
      },
    ),
};
