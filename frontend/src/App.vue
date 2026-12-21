<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from "vue";

import AutoPlanningWizard from "./components/AutoPlanningWizard.vue";
import BlueprintStudio from "./components/BlueprintStudio.vue";
import BookBriefHistory from "./components/BookBriefHistory.vue";
import PlanningStudio from "./components/PlanningStudio.vue";
import { ApiError, api, getAccessToken, setAccessToken } from "./lib/api.js";
import {
  blueprintCreatePayload,
  quickCreateBookBriefPayload,
} from "./lib/blueprints.js";
import {
  buildOrchestrationPayload,
  canRetryOrchestration,
  orchestrationRecoveryHint,
} from "./lib/orchestration.js";
import { plannerAcceptPayload } from "./lib/planning.js";
import { promptRevisionSummary } from "./lib/prompts.js";
import {
  BOOK_EDITION_COVER_MAX_BYTES,
  bookEditionCoverPayload,
  canImportWorkflow,
  chapterTitle,
  formatDate,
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
  revisionAssessmentBatchIdempotencyKey,
  revisionActionAuthorizationIdempotencyKey,
  revisionAuthorizedBatchIdempotencyKey,
  revisionAssessmentActionSummary,
  revisionAssessmentLabel,
  revisionAssessmentTone,
  revisionActionCoordinatorAdvanceIdempotencyKey,
  revisionActionCoordinatorLabel,
  revisionActionCoordinatorStartIdempotencyKey,
  revisionActionCoordinatorTone,
  revisionTaskStatus,
  statusLabel,
} from "./lib/workspace.js";

const navItems = [
  { key: "overview", label: "创作总览", mark: "总" },
  { key: "blueprint", label: "大纲审核", mark: "纲" },
  { key: "planning", label: "规划工作台", mark: "策" },
  { key: "production", label: "章节生产", mark: "写" },
  { key: "manuscript", label: "正文审核", mark: "审" },
  { key: "edition", label: "成书版本", mark: "版" },
];

const userId = ref(localStorage.getItem("novelforge.userId") || "");
const accessToken = ref(getAccessToken());
const activeView = ref("overview");
const projects = ref([]);
const selectedNovelId = ref(localStorage.getItem("novelforge.novelId") || "");
const projectFilter = ref("");
const loadingProjects = ref(false);
const loadingWorkspace = ref(false);
const actionBusy = ref("");
const selectedBookFindingIds = ref([]);
const createSubmitting = ref(false);
const engineStatus = ref("checking");
const providerCatalog = ref([]);
const notice = reactive({ message: "", tone: "info" });
const createOpen = ref(false);
const createForm = reactive({ title: "", genre: "", premise: "" });
const quickCreateOpen = ref(false);
const quickCreateBusy = ref("");
const quickCreateError = ref("");
const quickCreateStage = ref("");
const quickCreateElapsed = ref(0);
const quickCreateNovelId = ref("");
const quickCreateBibleAccepted = ref(false);
const quickCreateBibleCandidate = ref(null);
const quickCreateBibleCandidateText = ref("");
const quickCreateCandidate = ref(null);
const quickCreateCandidateText = ref("");
const autoPlanningOpen = ref(false);
const quickCreateForm = reactive({
  theme: "",
  features: "",
  title: "",
  genre: "",
  tone: "",
  audience: "",
  povStrategy: "",
  chapterTargetWordCount: 3000,
  endingConstraint: "",
  targetWordCount: 80000,
});
const providerConfigOpen = ref(false);
const providerTestBusy = ref(false);
const providerTestResult = ref(null);
const providerTestForm = reactive({
  protocol: "openai_compatible",
  base_url: "https://api.deepseek.com",
  api_key: "",
  model: "deepseek-v4.1-flash",
  timeout_ms: 8000,
});
const editionPublicationForm = reactive({
  title: "",
  author: "",
  subtitle: "",
  description: "",
  publisher: "",
  language: "zh-CN",
  copyrightNotice: "",
});
const DEFAULT_EDITION_LAYOUT = Object.freeze({
  page_size: "a4",
  font_family: "serif",
  margin_mm: 20,
  font_size_pt: 11,
  line_spacing: 1.5,
  paragraph_indent_em: 0,
  text_align: "left",
  chapter_page_break: false,
  include_toc: false,
  running_header: "none",
  running_footer: "none",
  page_numbers: false,
  suppress_first_page_running_matter: false,
  page_number_start: 1,
  widow_orphan_control: false,
  chapter_start_on_right_page: false,
  mirrored_running_headers: false,
  binding_gutter_mm: 0,
  outside_page_numbers: false,
  suppress_chapter_opening_headers: false,
});
const editionLayoutForm = reactive({ ...DEFAULT_EDITION_LAYOUT });
const editionCoverInput = ref(null);
const editionCoverPayload = ref(null);
const editionCoverFileName = ref("");
const editionCoverAltText = ref("");
let editionCoverReadGeneration = 0;
let quickCreateAbortController = null;
let quickCreateTimer = null;
let quickCreateTimeout = null;
let quickCreateTimedOut = false;
let productionRefreshTimer = null;
const workflowOpen = ref(false);
const authorizationTarget = ref(null);
const authorizationForm = reactive({
  authorization_id: "",
  authorization_revision: 1,
  authorization_expires_at: "",
  reason: "author_updated",
});
const workflowForm = reactive({
  chapter_plan_id: "",
  instruction: "",
  provider: "deepseek",
  model: "",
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
  critic_input_cost_per_1k: 0,
  critic_output_cost_per_1k: 0,
  critic_cost_currency: "USD",
  critic_routing: "configured",
  core_critic_names: ["continuity", "character", "plot", "pacing"],
  production_mode: "supervised",
  authorization_id: "",
  authorization_revision: 1,
  authorization_expires_at: "",
  auto_accept_minimum_overall_score: 85,
  auto_accept_minimum_dimension_score: 80,
  auto_accept_require_no_critic_failures: true,
  auto_accept_require_no_story_state_overdue: true,
  priority: 0,
  idempotency_key: "",
});

const workspace = reactive({
  project: null,
  bible: null,
  plan: null,
  arcs: [],
  chapterPlans: [],
  workflows: [],
  manuscripts: [],
  orchestrations: [],
  orchestrationRecovery: {},
  arcReviews: {},
  bookReview: null,
  bookRevisionBranches: [],
  bookRevisionExecutionPlans: {},
  bookRevisionAssessments: {},
  bookRevisionActionPlans: {},
  bookRevisionContinuityReports: {},
  bookRevisionAssessmentActions: {},
  bookRevisionActionAuthorizations: {},
  bookRevisionActionCoordinators: {},
  editions: [],
});

const selectedRun = ref(null);
const selectedChapterId = ref("");
const manuscriptDetail = ref(null);
const manuscriptRevisions = ref([]);
const selectedRevisionNumber = ref(null);
const projection = ref(null);
const expandedBookRevisionBranchId = ref("");
const bookRevisionPlanLoading = ref("");
const bookRevisionAssessmentLoading = ref("");
const bookRevisionContinuityLoading = ref("");
const bookRevisionAssessmentActionsLoading = ref("");

function revisionWorkflow(task) {
  return latestWorkflowForRevisionTask(
    workspace.workflows,
    task?.branch_id,
    task?.task_id,
  );
}

function revisionTaskLabel(task) {
  const workflow = revisionWorkflow(task);
  const status = revisionTaskStatus(task, workflow);
  if (status === "ready") return "可生成候选";
  if (status === "blocked") return "已阻断";
  return statusLabel(status);
}

function orchestrationDisplayStatus(item) {
  const recovery = workspace.orchestrationRecovery[item?.orchestration_id];
  if (
    item?.status === "waiting_for_workflow" &&
    recovery?.status &&
    recovery.status !== "in_progress"
  ) {
    return recovery.status;
  }
  return item?.status || "unknown";
}

const selectedProject = computed(() =>
  projects.value.find((item) => item.novel_id === selectedNovelId.value),
);
const filteredProjects = computed(() => {
  const term = projectFilter.value.trim().toLocaleLowerCase();
  if (!term) return projects.value;
  return projects.value.filter((item) =>
    [item.title, item.genre, item.premise]
      .join(" ")
      .toLocaleLowerCase()
      .includes(term),
  );
});
const stages = computed(() => pipelineStages(workspace));
const acceptedCount = computed(
  () => workspace.manuscripts.filter((item) => item.accepted_revision).length,
);
const productionProgress = computed(() =>
  progressPercent(acceptedCount.value, workspace.chapterPlans.length),
);
const readyWorkflowCount = computed(
  () => workspace.workflows.filter(canImportWorkflow).length,
);
const staleCount = computed(
  () =>
    Number(Boolean(workspace.plan?.is_stale)) +
    workspace.arcs.filter((item) => item.is_stale).length +
    workspace.chapterPlans.filter((item) => item.is_stale).length,
);
const currentRevision = computed(() =>
  manuscriptRevisions.value.find(
    (item) => item.revision === selectedRevisionNumber.value,
  ),
);
const approvedRevision = computed(() =>
  latestApprovedRevision(manuscriptRevisions.value),
);
const acceptedRevision = computed(() => {
  const revision = manuscriptDetail.value?.chapter?.accepted_revision;
  return manuscriptRevisions.value.find((item) => item.revision === revision) || null;
});
const currentRevisionDiff = computed(() =>
  manuscriptRevisionDiff(acceptedRevision.value, currentRevision.value),
);
const currentRevisionWorkflow = computed(() =>
  workspace.workflows.find(
    (item) => item.run_id === currentRevision.value?.source_workflow_run_id,
  ) || null,
);
const currentRevisionBookBranch = computed(() =>
  workspace.bookRevisionBranches.find(
    (item) => item.branch_id === currentRevisionWorkflow.value?.book_revision_branch_id,
  ) || null,
);
const currentRevisionIsBookRevision = computed(() =>
  Boolean(
    currentRevisionWorkflow.value?.book_revision_branch_id ||
      currentRevisionWorkflow.value?.book_revision_task_id,
  ),
);
const selectedProvider = computed(() =>
  providerCatalog.value.find((item) => item.name === workflowForm.provider),
);
const selectedRunPromptRevisions = computed(() =>
  promptRevisionSummary(
    ...(selectedRun.value?.result?.workflow_steps || []).map(
      (step) => step.metadata,
    ),
  ),
);
const selectedRunFailure = computed(() => {
  const metadata = selectedRun.value?.result?.metadata || {};
  return (
    metadata.error ||
    selectedRun.value?.error ||
    (metadata.failed_stage === "review"
      ? "评审阶段失败：模型输出未能形成完整 JSON。"
      : metadata.failed_stage
        ? `失败阶段：${metadata.failed_stage}`
        : "")
  );
});
const selectedRunStatus = computed(() => {
  const metadata = selectedRun.value?.result?.metadata || {};
  if (
    selectedRun.value?.execution_status === "resumable" &&
    metadata.failed_stage === "review"
  ) {
    return "评审失败，可恢复";
  }
  if (
    selectedRun.value?.execution_status === "resumable" &&
    metadata.failed_stage === "review_parse"
  ) {
    return "评审字段校验失败，可恢复";
  }
  return statusLabel(selectedRun.value?.execution_status);
});
const selectedRunHasOrchestration = computed(() =>
  Boolean(selectedRun.value?.request?.metadata?.orchestration_id),
);
const selectedRunCanCancel = computed(() =>
  ["queued", "running", "retrying"].includes(
    selectedRun.value?.execution_status,
  ),
);
const selectedRunCriticUsage = computed(
  () => selectedRun.value?.result?.metadata?.critic_usage || {},
);
const selectedRunCriticBudget = computed(
  () => Number(selectedRun.value?.result?.metadata?.critic_budget_tokens || 0),
);
const selectedRunRewriteScope = computed(
  () => selectedRun.value?.result?.committee_report?.rewrite_scope || null,
);
const selectedRunSceneCheckpoint = computed(
  () => selectedRun.value?.result?.metadata?.scene_checkpoint || null,
);

function announce(message, tone = "info") {
  notice.message = message;
  notice.tone = tone;
  window.clearTimeout(announce.timer);
  announce.timer = window.setTimeout(() => (notice.message = ""), 5200);
}

function explainError(error) {
  if (error instanceof ApiError) {
    announce(error.message, error.status >= 500 ? "danger" : "warning");
  } else {
    announce(error?.message || "发生未知错误", "danger");
  }
}

async function probeEngine() {
  engineStatus.value = "checking";
  try {
    await api.health();
    engineStatus.value = "online";
  } catch {
    engineStatus.value = "offline";
  }
}

async function loadProviderCatalog({ probe = false } = {}) {
  try {
    const result = await api.listProviders({ probe, timeoutMs: 3000 });
    // Novel-generation tasks are DeepSeek-only in the workbench. Other
    // registered providers remain available to legacy/API integrations, but
    // are not offered as project-writing choices or probed implicitly.
    providerCatalog.value = (result.catalog || []).filter(
      (item) => item.name === "deepseek",
    );
    const selected = providerCatalog.value.find(
      (item) => item.name === workflowForm.provider,
    );
    if (selected) {
      if (!workflowForm.model || !selected.supported_models.includes(workflowForm.model)) {
        workflowForm.model = selected.default_model || selected.supported_models[0] || "";
      }
    }
  } catch {
    providerCatalog.value = [];
  }
}

async function loadProjects({ keepSelection = true } = {}) {
  const identity = userId.value.trim();
  if (!identity) {
    projects.value = [];
    selectedNovelId.value = "";
    return;
  }
  loadingProjects.value = true;
  try {
    projects.value = await api.listProjects(identity);
    if (
      !keepSelection ||
      !projects.value.some((item) => item.novel_id === selectedNovelId.value)
    ) {
      selectedNovelId.value = projects.value[0]?.novel_id || "";
    }
  } catch (error) {
    explainError(error);
  } finally {
    loadingProjects.value = false;
  }
}

async function reloadLibrary() {
  await loadProjects({ keepSelection: false });
  if (selectedNovelId.value) {
    localStorage.setItem("novelforge.novelId", selectedNovelId.value);
    await loadWorkspace();
    return;
  }
  localStorage.removeItem("novelforge.novelId");
  Object.assign(workspace, {
    project: null,
    bible: null,
    plan: null,
    arcs: [],
    chapterPlans: [],
    workflows: [],
    manuscripts: [],
    orchestrations: [],
    orchestrationRecovery: {},
    arcReviews: {},
    bookReview: null,
    bookRevisionBranches: [],
    bookRevisionExecutionPlans: {},
    bookRevisionAssessments: {},
    bookRevisionActionPlans: {},
    bookRevisionContinuityReports: {},
    bookRevisionAssessmentActions: {},
    bookRevisionActionAuthorizations: {},
    bookRevisionActionCoordinators: {},
    editions: [],
  });
}

async function connectIdentity() {
  setAccessToken(accessToken.value);
  try {
    const identity = await api.identity();
    if (identity.authenticated && identity.user_id) {
      userId.value = identity.user_id;
    }
    await loadProviderCatalog();
    await reloadLibrary();
    announce(
      identity.authenticated ? `已认证为 ${identity.user_id}` : "开发模式：未启用后端鉴权",
      "success",
    );
  } catch (error) {
    explainError(error);
  }
}

async function loadWorkspace() {
  if (!selectedNovelId.value) return;
  const expandedBranchBeforeReload = expandedBookRevisionBranchId.value;
  void probeEngine();
  loadingWorkspace.value = true;
  selectedRun.value = null;
  try {
    const novelId = selectedNovelId.value;
    const [project, bible, plan, arcs, chapterPlans, workflows, manuscripts, orchestrations, bookReview, bookRevisionBranches, editions] =
      await Promise.all([
        api.getProject(novelId),
        api.getBible(novelId),
        api.getPlan(novelId),
        api.listArcs(novelId),
        api.listChapterPlans(novelId),
        api.listWorkflows(novelId),
        api.listManuscripts(novelId),
        api.listOrchestrations(novelId),
        api.getBookReview(novelId, null),
        api.listBookRevisionBranches(novelId),
        api.listBookEditions(novelId),
      ]);
    Object.assign(workspace, {
      project,
      bible,
      plan,
      arcs,
      chapterPlans,
      workflows,
      manuscripts,
      orchestrations,
      bookReview,
      bookRevisionBranches,
      bookRevisionExecutionPlans: {},
      bookRevisionAssessments: {},
      bookRevisionActionPlans: {},
      bookRevisionContinuityReports: {},
      bookRevisionAssessmentActions: {},
      bookRevisionActionAuthorizations: {},
      bookRevisionActionCoordinators: {},
      editions,
    });
    expandedBookRevisionBranchId.value =
      expandedBranchBeforeReload &&
      bookRevisionBranches.some(
        (item) => item.branch_id === expandedBranchBeforeReload,
      )
        ? expandedBranchBeforeReload
        : "";
    bookRevisionPlanLoading.value = "";
    const currentBookFindingIds = new Set(
      (bookReview?.findings || []).map((finding) => finding.finding_id).filter(Boolean),
    );
    selectedBookFindingIds.value = selectedBookFindingIds.value.filter((findingId) =>
      currentBookFindingIds.has(findingId),
    );
    if (expandedBookRevisionBranchId.value) {
      const branchId = expandedBookRevisionBranchId.value;
      bookRevisionPlanLoading.value = branchId;
      try {
        workspace.bookRevisionExecutionPlans[branchId] =
          await api.getBookRevisionExecutionPlan(novelId, branchId);
      } catch (error) {
        workspace.bookRevisionExecutionPlans[branchId] = {
          ready_count: 0,
          blocked_count: 0,
          blockers: [
            {
              code: "execution_plan_unavailable",
              message: error?.message || "修订执行计划暂不可用",
            },
          ],
          tasks: [],
        };
      } finally {
        bookRevisionPlanLoading.value = "";
      }
      bookRevisionAssessmentLoading.value = branchId;
      try {
        workspace.bookRevisionAssessments[branchId] =
          await api.getBookRevisionPostAcceptanceAssessment(novelId, branchId);
      } catch (error) {
        workspace.bookRevisionAssessments[branchId] = {
          status: "blocked",
          blockers: [{ code: "assessment_unavailable", message: error?.message || "接受后评估暂不可用" }],
          recommended_actions: [],
        };
      } finally {
        bookRevisionAssessmentLoading.value = "";
      }
      try {
        workspace.bookRevisionActionPlans[branchId] =
          await api.getBookRevisionAssessmentActionPlan(novelId, branchId);
      } catch (error) {
        workspace.bookRevisionActionPlans[branchId] = {
          status: "blocked",
          steps: [],
          blockers: [{ code: "action_plan_unavailable", message: error?.message || "接受后动作计划暂不可用" }],
        };
      }
      // 恢复刷新前已展开的修订分支时，也要恢复其专用连续性复查报告。
      // 该报告是只读、按需生成的，不应因页面刷新而丢失。
      await loadBookRevisionContinuityReport({ branch_id: branchId });
      await loadBookRevisionAssessmentActions({ branch_id: branchId });
      await loadBookRevisionActionAuthorizations({ branch_id: branchId });
    }
    if (!editionPublicationForm.title) {
      editionPublicationForm.title = project.title || "";
    }
    const reviewEntries = await Promise.all(
      arcs.map(async (arc) => {
        try {
          return [
            arc.arc_id,
            await api.getArcReview(novelId, arc.arc_id, arc.revision),
          ];
        } catch (error) {
          return [arc.arc_id, { status: "review_required", findings: [{ message: error?.message || "Arc Review 暂不可用" }] }];
        }
      }),
    );
    workspace.arcReviews = Object.fromEntries(reviewEntries);
    const recoveryEntries = await Promise.all(
      orchestrations.map(async (item) => {
        try {
          return [
            item.orchestration_id,
            await api.getOrchestrationRecovery(
              novelId,
              item.orchestration_id,
              item.revision,
            ),
          ];
        } catch (error) {
          return [
            item.orchestration_id,
            {
              status: "arc_review_required",
              reasons: ["recovery_assessment_unavailable"],
              findings: [{ message: error?.message || "恢复评估暂不可用" }],
            },
          ];
        }
      }),
    );
    workspace.orchestrationRecovery = Object.fromEntries(recoveryEntries);
    if (
      selectedChapterId.value &&
      !manuscripts.some(
        (item) => item.manuscript_chapter_id === selectedChapterId.value,
      )
    ) {
      selectedChapterId.value = "";
      manuscriptDetail.value = null;
      manuscriptRevisions.value = [];
      projection.value = null;
    }
  } catch (error) {
    explainError(error);
  } finally {
    loadingWorkspace.value = false;
  }
}

async function refreshProductionState() {
  if (!selectedNovelId.value || loadingWorkspace.value) return;
  try {
    const novelId = selectedNovelId.value;
    const [workflows, orchestrations] = await Promise.all([
      api.listWorkflows(novelId),
      api.listOrchestrations(novelId),
    ]);
    workspace.workflows = workflows;
    workspace.orchestrations = orchestrations;

    const selectedRunId = selectedRun.value?.run_id;
    if (selectedRunId) {
      try {
        selectedRun.value = await api.getWorkflow(selectedRunId);
      } catch (error) {
        // A deleted/expired run should not leave an inspector showing stale data.
        if (error instanceof ApiError && error.status === 404) {
          selectedRun.value = null;
        }
      }
    }

    const recoveryEntries = await Promise.all(
      orchestrations.map(async (item) => {
        try {
          return [
            item.orchestration_id,
            await api.getOrchestrationRecovery(
              novelId,
              item.orchestration_id,
              item.revision,
            ),
          ];
        } catch (error) {
          return [
            item.orchestration_id,
            {
              status: "arc_review_required",
              reasons: ["recovery_assessment_unavailable"],
              findings: [{ message: error?.message || "恢复评估暂不可用" }],
            },
          ];
        }
      }),
    );
    workspace.orchestrationRecovery = Object.fromEntries(recoveryEntries);
  } catch (error) {
    // Background refresh must not replace a usable workspace with a toast storm.
    if (!(error instanceof ApiError && error.status >= 500)) explainError(error);
  }
}

function startProductionRefresh() {
  if (productionRefreshTimer) clearInterval(productionRefreshTimer);
  productionRefreshTimer = setInterval(() => {
    void refreshProductionState();
  }, 10000);
}

function stopProductionRefresh() {
  if (productionRefreshTimer) clearInterval(productionRefreshTimer);
  productionRefreshTimer = null;
}

async function freezeBookEdition() {
  if (!selectedNovelId.value || workspace.bookReview?.status !== "pass") return;
  actionBusy.value = "edition";
  try {
    const layoutChanged = Object.keys(DEFAULT_EDITION_LAYOUT).some(
      (key) => editionLayoutForm[key] !== DEFAULT_EDITION_LAYOUT[key],
    );
    const result = await api.createBookEdition(selectedNovelId.value, {
      snapshot_token: workspace.bookReview.snapshot_token,
      expected_project_revision: workspace.bookReview.project_revision,
      title: editionPublicationForm.title.trim() || undefined,
      publication: {
        author: editionPublicationForm.author.trim() || undefined,
        subtitle: editionPublicationForm.subtitle.trim() || undefined,
        description: editionPublicationForm.description.trim() || undefined,
        publisher: editionPublicationForm.publisher.trim() || undefined,
        language: editionPublicationForm.language.trim() || "zh-CN",
        copyright_notice:
          editionPublicationForm.copyrightNotice.trim() || undefined,
      },
      layout: layoutChanged ? { ...editionLayoutForm } : undefined,
      cover: editionCoverPayload.value
        ? {
            ...editionCoverPayload.value,
            alt_text: editionCoverAltText.value.trim(),
          }
        : undefined,
    });
    workspace.editions = [
      result,
      ...workspace.editions.filter((item) => item.edition_id !== result.edition_id),
    ];
    announce(
      result.chapter_count
        ? `已冻结 Edition ${result.edition_number}，包含 ${result.chapter_count} 章`
        : "已冻结 Book Edition",
      "success",
    );
  } catch (error) {
    explainError(error);
  } finally {
    actionBusy.value = "";
  }
}

function clearEditionCover() {
  editionCoverReadGeneration += 1;
  editionCoverPayload.value = null;
  editionCoverFileName.value = "";
  editionCoverAltText.value = "";
  if (editionCoverInput.value) editionCoverInput.value.value = "";
}

function selectEditionCover(event) {
  const input = event.currentTarget;
  const file = input?.files?.[0];
  editionCoverReadGeneration += 1;
  const generation = editionCoverReadGeneration;
  editionCoverPayload.value = null;
  editionCoverFileName.value = "";
  if (!file) return;
  if (!["image/png", "image/jpeg"].includes(file.type)) {
    input.value = "";
    announce("封面仅支持 PNG 或 JPEG 图片", "error");
    return;
  }
  if (file.size < 1 || file.size > BOOK_EDITION_COVER_MAX_BYTES) {
    input.value = "";
    announce("封面文件必须大于 0 且不超过 5 MB", "error");
    return;
  }
  const reader = new FileReader();
  reader.onload = () => {
    if (generation !== editionCoverReadGeneration) return;
    try {
      editionCoverPayload.value = bookEditionCoverPayload({
        dataUrl: reader.result,
        mediaType: file.type,
        byteLength: file.size,
        altText: editionCoverAltText.value,
      });
      editionCoverFileName.value = file.name;
      announce(`已读取封面：${file.name}`, "success");
    } catch (error) {
      input.value = "";
      explainError(error);
    }
  };
  reader.onerror = () => {
    if (generation !== editionCoverReadGeneration) return;
    input.value = "";
    announce("无法读取封面文件", "error");
  };
  reader.readAsDataURL(file);
}

async function updateBookReviewFinding(finding, next) {
  if (!selectedNovelId.value || !workspace.bookReview || !finding?.finding_id) return;
  actionBusy.value = `finding:${finding.finding_id}`;
  try {
    const updated = await api.updateBookReviewFinding(
      selectedNovelId.value,
      finding.finding_id,
      {
        snapshot_token: workspace.bookReview.snapshot_token,
        expected_revision: finding.handling_revision || 0,
        status: next,
        note: next === "resolved"
          ? "作者确认已处理，等待新快照复审"
          : next === "acknowledged"
            ? "作者已知悉"
            : next === "wont_fix"
              ? "作者决定不修复；此状态不会绕过冻结门禁"
              : "重新打开待处理",
      },
    );
    workspace.bookReview.findings = workspace.bookReview.findings.map((item) =>
      item.finding_id === updated.finding_id ? updated : item,
    );
    announce(`问题已标记为${statusLabel(updated.handling_status)}`, "success");
  } catch (error) {
    explainError(error);
  } finally {
    actionBusy.value = "";
  }
}

async function createBookRevisionBranch() {
  if (!selectedNovelId.value || !workspace.bookReview || !selectedBookFindingIds.value.length) return;
  actionBusy.value = "book-revision-branch";
  try {
    const findingIds = [...selectedBookFindingIds.value].sort();
    const branch = await api.createBookRevisionBranch(selectedNovelId.value, {
      snapshot_token: workspace.bookReview.snapshot_token,
      expected_project_revision: workspace.bookReview.project_revision,
      finding_ids: findingIds,
      idempotency_key: `book-revision:${workspace.bookReview.snapshot_token}:${findingIds.join(",")}`,
    });
    workspace.bookRevisionBranches = [
      branch,
      ...workspace.bookRevisionBranches.filter((item) => item.branch_id !== branch.branch_id),
    ];
    announce(`已创建书级修订分支 ${branch.branch_number}，当前只规划影响范围，未改写正文`, "success");
  } catch (error) {
    explainError(error);
  } finally {
    actionBusy.value = "";
  }
}

async function toggleBookRevisionExecutionPlan(branch) {
  if (!branch?.branch_id || !selectedNovelId.value) return;
  if (expandedBookRevisionBranchId.value === branch.branch_id) {
    expandedBookRevisionBranchId.value = "";
    return;
  }
  expandedBookRevisionBranchId.value = branch.branch_id;
  if (
    workspace.bookRevisionExecutionPlans[branch.branch_id] &&
    workspace.bookRevisionAssessments[branch.branch_id] &&
    workspace.bookRevisionActionPlans[branch.branch_id] &&
    workspace.bookRevisionContinuityReports[branch.branch_id] &&
    Object.prototype.hasOwnProperty.call(
      workspace.bookRevisionAssessmentActions,
      branch.branch_id,
    ) &&
    Object.prototype.hasOwnProperty.call(
      workspace.bookRevisionActionAuthorizations,
      branch.branch_id,
    ) &&
    Object.prototype.hasOwnProperty.call(
      workspace.bookRevisionActionCoordinators,
      branch.branch_id,
    )
  ) return;
  bookRevisionPlanLoading.value = branch.branch_id;
  bookRevisionAssessmentLoading.value = branch.branch_id;
  try {
    const [executionPlan, assessment, actionPlan] = await Promise.all([
      workspace.bookRevisionExecutionPlans[branch.branch_id]
        ? Promise.resolve(workspace.bookRevisionExecutionPlans[branch.branch_id])
        : api.getBookRevisionExecutionPlan(selectedNovelId.value, branch.branch_id),
      workspace.bookRevisionAssessments[branch.branch_id]
        ? Promise.resolve(workspace.bookRevisionAssessments[branch.branch_id])
        : api.getBookRevisionPostAcceptanceAssessment(selectedNovelId.value, branch.branch_id),
      workspace.bookRevisionActionPlans[branch.branch_id]
        ? Promise.resolve(workspace.bookRevisionActionPlans[branch.branch_id])
        : api.getBookRevisionAssessmentActionPlan(selectedNovelId.value, branch.branch_id),
    ]);
    workspace.bookRevisionExecutionPlans[branch.branch_id] = executionPlan;
    workspace.bookRevisionAssessments[branch.branch_id] = assessment;
    workspace.bookRevisionActionPlans[branch.branch_id] = actionPlan;
    await loadBookRevisionContinuityReport(branch);
    await loadBookRevisionAssessmentActions(branch);
    await loadBookRevisionActionAuthorizations(branch);
    await loadBookRevisionActionCoordinators(branch);
  } catch (error) {
    if (!workspace.bookRevisionExecutionPlans[branch.branch_id]) {
      workspace.bookRevisionExecutionPlans[branch.branch_id] = {
        ready_count: 0,
        blocked_count: 0,
        blockers: [{ code: "execution_plan_unavailable", message: error?.message || "修订执行计划暂不可用" }],
        tasks: [],
      };
    }
    if (!workspace.bookRevisionAssessments[branch.branch_id]) {
      workspace.bookRevisionAssessments[branch.branch_id] = {
        status: "blocked",
        blockers: [{ code: "assessment_unavailable", message: error?.message || "接受后评估暂不可用" }],
        recommended_actions: [],
      };
    }
    if (!workspace.bookRevisionActionPlans[branch.branch_id]) {
      workspace.bookRevisionActionPlans[branch.branch_id] = {
        status: "blocked",
        steps: [],
        blockers: [{ code: "action_plan_unavailable", message: error?.message || "接受后动作计划暂不可用" }],
      };
    }
    if (!workspace.bookRevisionContinuityReports[branch.branch_id]) {
      workspace.bookRevisionContinuityReports[branch.branch_id] = {
        status: "blocked",
        checked_chapter_numbers: [],
        findings: [],
        finding_count: 0,
        blockers: [{ code: "continuity_report_unavailable", message: error?.message || "连续性复查报告暂不可用" }],
      };
    }
    await loadBookRevisionAssessmentActions(branch);
    await loadBookRevisionActionAuthorizations(branch);
    await loadBookRevisionActionCoordinators(branch);
  } finally {
    bookRevisionPlanLoading.value = "";
    bookRevisionAssessmentLoading.value = "";
  }
}

const supportedBookRevisionActions = new Set([
  "refresh_book_review",
  "retry_fact_projection",
  "retry_story_state_projection",
  "run_continuity_recheck",
  "replay_story_state",
]);

function bookRevisionActionOptions(assessment) {
  return [...new Set(assessment?.recommended_actions || [])].filter((action) =>
    supportedBookRevisionActions.has(action),
  );
}

async function loadBookRevisionAssessmentActions(branch) {
  if (!branch?.branch_id || !selectedNovelId.value) return;
  const branchId = branch.branch_id;
  if (Object.prototype.hasOwnProperty.call(workspace.bookRevisionAssessmentActions, branchId)) return;
  bookRevisionAssessmentActionsLoading.value = branchId;
  try {
    workspace.bookRevisionAssessmentActions[branchId] =
      await api.listBookRevisionAssessmentActions(selectedNovelId.value, branchId, 20);
  } catch (error) {
    workspace.bookRevisionAssessmentActions[branchId] = [{
      status: "failed",
      action: "history",
      blockers: [{ message: error?.message || "接受后动作历史暂不可用" }],
    }];
  } finally {
    bookRevisionAssessmentActionsLoading.value = "";
  }
}

async function loadBookRevisionActionAuthorizations(branch) {
  if (!branch?.branch_id || !selectedNovelId.value) return;
  const branchId = branch.branch_id;
  if (
    Object.prototype.hasOwnProperty.call(
      workspace.bookRevisionActionAuthorizations,
      branchId,
    )
  ) return;
  try {
    workspace.bookRevisionActionAuthorizations[branchId] =
      await api.listBookRevisionActionAuthorizations(
        selectedNovelId.value,
        branchId,
        20,
      );
  } catch (error) {
    workspace.bookRevisionActionAuthorizations[branchId] = [];
    announce(error?.message || "书级修订授权记录暂不可用", "warning");
  }
}

async function loadBookRevisionActionCoordinators(branch) {
  if (!branch?.branch_id || !selectedNovelId.value) return;
  const branchId = branch.branch_id;
  if (Object.prototype.hasOwnProperty.call(workspace.bookRevisionActionCoordinators, branchId)) return;
  try {
    workspace.bookRevisionActionCoordinators[branchId] =
      await api.listBookRevisionActionCoordinators(selectedNovelId.value, branchId, 20);
  } catch (error) {
    workspace.bookRevisionActionCoordinators[branchId] = [];
    announce(error?.message || "书级修订协调器记录暂不可用", "warning");
  }
}

function latestBookRevisionActionCoordinator(branchId) {
  return (workspace.bookRevisionActionCoordinators[branchId] || [])[0] || null;
}

function activeBookRevisionActionAuthorization(branchId) {
  return (workspace.bookRevisionActionAuthorizations[branchId] || []).find(
    (item) => item.status === "active",
  ) || null;
}

async function executeBookRevisionAction(branch, action) {
  if (!branch?.branch_id || !selectedNovelId.value || !action) return;
  const assessment = workspace.bookRevisionAssessments[branch.branch_id];
  if (!assessment?.assessment_digest) return;
  const branchId = branch.branch_id;
  actionBusy.value = `book-revision-action:${branchId}:${action}`;
  try {
    const result = await api.executeBookRevisionAssessmentAction(
      selectedNovelId.value,
      branchId,
      {
        assessment_digest: assessment.assessment_digest,
        action,
        idempotency_key: revisionAssessmentActionIdempotencyKey(
          branchId,
          assessment.assessment_digest,
          action,
          workspace.bookRevisionAssessmentActions[branchId],
        ),
      },
    );
    const label = revisionAssessmentActionLabel(action);
    announce(
      result.status === "completed" ? `${label}已完成` : `${label}未完成，请查看阻断原因`,
      result.status === "completed" ? "success" : "warning",
    );
    delete workspace.bookRevisionExecutionPlans[branchId];
    delete workspace.bookRevisionAssessments[branchId];
    delete workspace.bookRevisionActionPlans[branchId];
    delete workspace.bookRevisionContinuityReports[branchId];
    delete workspace.bookRevisionAssessmentActions[branchId];
    delete workspace.bookRevisionActionAuthorizations[branchId];
    expandedBookRevisionBranchId.value = "";
    await toggleBookRevisionExecutionPlan(branch);
  } catch (error) {
    explainError(error);
  } finally {
    actionBusy.value = "";
  }
}

async function executeBookRevisionBatch(branch) {
  if (!branch?.branch_id || !selectedNovelId.value) return;
  const branchId = branch.branch_id;
  const assessment = workspace.bookRevisionAssessments[branchId];
  const plan = workspace.bookRevisionActionPlans[branchId];
  if (!assessment?.assessment_digest || !plan?.plan_digest || plan.status !== "ready") {
    announce("当前动作编排尚未准备好，不能执行批量动作", "warning");
    return;
  }
  const actions = (plan.steps || [])
    .filter((step) => step.status === "ready")
    .map((step) => step.action);
  if (!actions.length) {
    announce("当前没有可执行的接受后动作", "warning");
    return;
  }
  if (
    typeof globalThis.confirm === "function" &&
    !globalThis.confirm(
      `确认按当前 action-plan 顺序执行 ${actions.length} 个接受后动作？每一步仍会重新校验 digest；不会自动接受 Manuscript。`,
    )
  ) {
    return;
  }
  actionBusy.value = `book-revision-batch:${branchId}`;
  try {
    const result = await api.executeBookRevisionAssessmentBatch(
      selectedNovelId.value,
      branchId,
      {
        assessment_digest: plan.assessment_digest,
        plan_digest: plan.plan_digest,
        actions,
        idempotency_key: revisionAssessmentBatchIdempotencyKey(
          branchId,
          plan.plan_digest,
          actions,
          workspace.bookRevisionAssessmentActions[branchId],
        ),
        confirm_plan: true,
      },
    );
    announce(
      result.status === "completed"
        ? "接受后动作编排已完成"
        : result.status === "processing"
          ? "接受后动作编排仍在处理中"
          : "接受后动作编排已停止，请查看阻断原因",
      result.status === "completed" ? "success" : "warning",
    );
    delete workspace.bookRevisionExecutionPlans[branchId];
    delete workspace.bookRevisionAssessments[branchId];
    delete workspace.bookRevisionActionPlans[branchId];
    delete workspace.bookRevisionContinuityReports[branchId];
    delete workspace.bookRevisionAssessmentActions[branchId];
    delete workspace.bookRevisionActionAuthorizations[branchId];
    expandedBookRevisionBranchId.value = "";
    await toggleBookRevisionExecutionPlan(branch);
  } catch (error) {
    explainError(error);
  } finally {
    actionBusy.value = "";
  }
}

async function authorizeAndExecuteBookRevisionBatch(branch) {
  if (!branch?.branch_id || !selectedNovelId.value) return;
  const branchId = branch.branch_id;
  const plan = workspace.bookRevisionActionPlans[branchId];
  if (!plan?.assessment_digest || !plan?.plan_digest || plan.status !== "ready") {
    announce("当前动作编排尚未准备好，不能创建授权", "warning");
    return;
  }
  const actions = (plan.steps || [])
    .filter((step) => step.status === "ready")
    .map((step) => step.action);
  if (!actions.length) {
    announce("当前没有可授权的接受后动作", "warning");
    return;
  }
  if (
    typeof globalThis.confirm === "function" &&
    !globalThis.confirm(
      `将创建一份 1 小时内有效、仅绑定当前分支与当前 action-plan 的授权，并按顺序执行 ${actions.length} 个动作。该授权不允许自动接受 Manuscript，是否继续？`,
    )
  ) return;

  actionBusy.value = `book-revision-authorized-batch:${branchId}`;
  try {
    const history = workspace.bookRevisionActionAuthorizations[branchId] || [];
    let authorization = history.find(
      (item) =>
        item.status === "active" &&
        item.assessment_digest === plan.assessment_digest &&
        item.plan_digest === plan.plan_digest &&
        Array.isArray(item.actions) &&
        item.actions.join(",") === actions.join(","),
    );
    if (!authorization) {
      authorization = await api.createBookRevisionActionAuthorization(
        selectedNovelId.value,
        branchId,
        {
          assessment_digest: plan.assessment_digest,
          plan_digest: plan.plan_digest,
          actions,
          expires_at: new Date(Date.now() + 60 * 60 * 1000).toISOString(),
          idempotency_key: revisionActionAuthorizationIdempotencyKey(
            branchId,
            plan.plan_digest,
            actions,
            history,
          ),
        },
      );
      workspace.bookRevisionActionAuthorizations[branchId] = [
        authorization,
        ...history.filter(
          (item) => item.authorization_id !== authorization.authorization_id,
        ),
      ];
    }
    const result = await api.executeAuthorizedBookRevisionAssessmentBatch(
      selectedNovelId.value,
      branchId,
      {
        authorization_id: authorization.authorization_id,
        authorization_revision: authorization.revision,
        assessment_digest: authorization.assessment_digest,
        plan_digest: authorization.plan_digest,
        actions: authorization.actions,
        idempotency_key: revisionAuthorizedBatchIdempotencyKey(
          authorization,
          workspace.bookRevisionAssessmentActions[branchId],
        ),
      },
    );
    announce(
      result.status === "completed"
        ? "授权范围内的接受后动作已完成"
        : result.status === "processing"
          ? "授权动作仍在处理中，可从 checkpoint 恢复"
          : "授权动作已安全停止，请查看阻断原因",
      result.status === "completed" ? "success" : "warning",
    );
    delete workspace.bookRevisionExecutionPlans[branchId];
    delete workspace.bookRevisionAssessments[branchId];
    delete workspace.bookRevisionActionPlans[branchId];
    delete workspace.bookRevisionContinuityReports[branchId];
    delete workspace.bookRevisionAssessmentActions[branchId];
    delete workspace.bookRevisionActionAuthorizations[branchId];
    expandedBookRevisionBranchId.value = "";
    await toggleBookRevisionExecutionPlan(branch);
  } catch (error) {
    explainError(error);
  } finally {
    actionBusy.value = "";
  }
}

async function startBookRevisionActionCoordinator(branch) {
  if (!branch?.branch_id || !selectedNovelId.value) return;
  const branchId = branch.branch_id;
  const assessment = workspace.bookRevisionAssessments[branchId];
  const plan = workspace.bookRevisionActionPlans[branchId];
  if (!assessment?.assessment_digest || !plan?.plan_digest || plan.status !== "ready") {
    announce("当前动作计划尚未准备好，不能启动协调器", "warning");
    return;
  }
  const actions = (plan.steps || [])
    .filter((step) => step.status === "ready")
    .map((step) => step.action);
  if (!actions.length) {
    announce("当前没有可协调的接受后动作", "warning");
    return;
  }
  actionBusy.value = `book-revision-coordinator-start:${branchId}`;
  try {
    const history = workspace.bookRevisionActionAuthorizations[branchId] || [];
    let authorization = history.find(
      (item) =>
        item.status === "active" &&
        item.assessment_digest === plan.assessment_digest &&
        item.plan_digest === plan.plan_digest &&
        Array.isArray(item.actions) && item.actions.join(",") === actions.join(","),
    );
    if (!authorization) {
      authorization = await api.createBookRevisionActionAuthorization(
        selectedNovelId.value,
        branchId,
        {
          assessment_digest: plan.assessment_digest,
          plan_digest: plan.plan_digest,
          actions,
          expires_at: new Date(Date.now() + 60 * 60 * 1000).toISOString(),
          idempotency_key: revisionActionAuthorizationIdempotencyKey(
            branchId, plan.plan_digest, actions, history,
          ),
        },
      );
      workspace.bookRevisionActionAuthorizations[branchId] = [
        authorization,
        ...history.filter((item) => item.authorization_id !== authorization.authorization_id),
      ];
    }
    const coordinator = await api.createBookRevisionActionCoordinator(
      selectedNovelId.value,
      branchId,
      {
        authorization_id: authorization.authorization_id,
        authorization_revision: authorization.revision,
        assessment_digest: authorization.assessment_digest,
        plan_digest: authorization.plan_digest,
        actions: authorization.actions,
        max_attempts_per_action: 3,
        idempotency_key: revisionActionCoordinatorStartIdempotencyKey(
          branchId, authorization, authorization.actions,
        ),
      },
    );
    workspace.bookRevisionActionCoordinators[branchId] = [
      coordinator,
      ...(workspace.bookRevisionActionCoordinators[branchId] || []).filter(
        (item) => item.coordinator_id !== coordinator.coordinator_id,
      ),
    ];
    announce("已启动授权协调器；每次继续只推进一个动作", "success");
  } catch (error) {
    explainError(error);
  } finally {
    actionBusy.value = "";
  }
}

async function advanceBookRevisionActionCoordinator(branch, coordinator) {
  if (!branch?.branch_id || !selectedNovelId.value || !coordinator?.coordinator_id) return;
  const branchId = branch.branch_id;
  if (["completed", "failed", "cancelled"].includes(coordinator.status)) {
    announce("该协调器已经停止，不能继续推进", "warning");
    return;
  }
  actionBusy.value = `book-revision-coordinator-advance:${coordinator.coordinator_id}`;
  try {
    const result = await api.advanceBookRevisionActionCoordinator(
      selectedNovelId.value,
      branchId,
      coordinator.coordinator_id,
      {
        expected_revision: coordinator.revision,
        idempotency_key: revisionActionCoordinatorAdvanceIdempotencyKey(coordinator),
      },
    );
    workspace.bookRevisionActionCoordinators[branchId] = [
      result,
      ...(workspace.bookRevisionActionCoordinators[branchId] || []).filter(
        (item) => item.coordinator_id !== result.coordinator_id,
      ),
    ];
    delete workspace.bookRevisionAssessments[branchId];
    delete workspace.bookRevisionActionPlans[branchId];
    delete workspace.bookRevisionAssessmentActions[branchId];
    delete workspace.bookRevisionContinuityReports[branchId];
    expandedBookRevisionBranchId.value = "";
    await toggleBookRevisionExecutionPlan(branch);
    announce(
      result.status === "completed" ? "授权协调器已完成" : `协调器${revisionActionCoordinatorLabel(result.status)}`,
      result.status === "completed" ? "success" : "info",
    );
  } catch (error) {
    explainError(error);
  } finally {
    actionBusy.value = "";
  }
}

async function revokeBookRevisionActionAuthorization(branch, authorization) {
  if (!branch?.branch_id || !authorization?.authorization_id) return;
  actionBusy.value = `book-revision-authorization-revoke:${authorization.authorization_id}`;
  try {
    await api.revokeBookRevisionActionAuthorization(
      selectedNovelId.value,
      branch.branch_id,
      authorization.authorization_id,
      {
        expected_revision: authorization.revision,
        idempotency_key: `book-revision-authorization-revoke:${authorization.authorization_id}:r${authorization.revision}`,
        reason: "author_revoked",
      },
    );
    delete workspace.bookRevisionActionAuthorizations[branch.branch_id];
    await loadBookRevisionActionAuthorizations(branch);
    announce("书级修订动作授权已撤销", "success");
  } catch (error) {
    explainError(error);
  } finally {
    actionBusy.value = "";
  }
}

async function retryBookRevisionExecutionPlan(branch) {
  if (!branch?.branch_id) return;
  delete workspace.bookRevisionExecutionPlans[branch.branch_id];
  delete workspace.bookRevisionAssessments[branch.branch_id];
  delete workspace.bookRevisionActionPlans[branch.branch_id];
  delete workspace.bookRevisionContinuityReports[branch.branch_id];
  delete workspace.bookRevisionAssessmentActions[branch.branch_id];
  delete workspace.bookRevisionActionAuthorizations[branch.branch_id];
  expandedBookRevisionBranchId.value = "";
  await toggleBookRevisionExecutionPlan(branch);
}

async function loadBookRevisionContinuityReport(branch) {
  if (!branch?.branch_id || !selectedNovelId.value) return;
  const branchId = branch.branch_id;
  if (workspace.bookRevisionContinuityReports[branchId]) return;
  bookRevisionContinuityLoading.value = branchId;
  try {
    workspace.bookRevisionContinuityReports[branchId] =
      await api.getBookRevisionContinuityRecheckReport(
        selectedNovelId.value,
        branchId,
      );
  } catch (error) {
    workspace.bookRevisionContinuityReports[branchId] = {
      status: "blocked",
      checked_chapter_numbers: [],
      findings: [],
      finding_count: 0,
      blockers: [{ code: "continuity_report_unavailable", message: error?.message || "连续性复查报告暂不可用" }],
    };
  } finally {
    bookRevisionContinuityLoading.value = "";
  }
}

async function retryBookRevisionContinuityReport(branch) {
  if (!branch?.branch_id) return;
  delete workspace.bookRevisionContinuityReports[branch.branch_id];
  await loadBookRevisionContinuityReport(branch);
}

async function enqueueBookRevisionTask(branch, task) {
  if (!selectedNovelId.value || !branch?.branch_id || task?.status !== "ready") return;
  actionBusy.value = `book-revision-task-${task.task_id}`;
  try {
    const submission = await api.enqueueBookRevisionTask(
      selectedNovelId.value,
      branch.branch_id,
      task.task_id,
      {
        user_id: workspace.project.user_id,
        novel_id: selectedNovelId.value,
        instruction: task.instruction,
        chapter_plan_id: task.chapter_plan_id,
        chapter_plan_revision: task.chapter_plan_revision,
        provider: workflowForm.provider || "deepseek",
        ...(workflowForm.model ? { model: workflowForm.model } : {}),
        review_max_tokens: Number(workflowForm.review_max_tokens),
        auto_rewrite: true,
        metadata: {},
      },
      {
        idempotencyKey: `book-revision:${branch.branch_id}:${task.task_id}`,
        priority: Number(workflowForm.priority),
      },
    );
    workspace.workflows = await api.listWorkflows(selectedNovelId.value);
    announce(
      submission.deduplicated
        ? `第 ${task.chapter_number} 章修订任务已在队列中`
        : `第 ${task.chapter_number} 章修订任务已进入 Workflow 队列`,
      "success",
    );
  } catch (error) {
    explainError(error);
  } finally {
    actionBusy.value = "";
  }
}

async function inspectBookRevisionRun(run) {
  activeView.value = "production";
  await inspectRun(run);
}

async function exportNovel() {
  if (!selectedNovelId.value) return;
  actionBusy.value = "export";
  try {
    const result = await api.exportNovel(selectedNovelId.value);
    const url = URL.createObjectURL(result.blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = result.filename;
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    URL.revokeObjectURL(url);
    announce(
      `已导出 ${result.acceptedChapterCount} 章接受正文与当前规划`,
      "success",
    );
  } catch (error) {
    explainError(error);
  } finally {
    actionBusy.value = "";
  }
}

async function exportBookEdition(edition) {
  if (!selectedNovelId.value || !edition?.edition_id) return;
  actionBusy.value = `edition-export-${edition.edition_id}`;
  try {
    const result = await api.exportBookEdition(
      selectedNovelId.value,
      edition.edition_id,
      edition.edition_number,
    );
    const url = URL.createObjectURL(result.blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = result.filename;
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    URL.revokeObjectURL(url);
    announce(
      `已导出 Edition ${edition.edition_number}（${result.acceptedChapterCount} 章）`,
      "success",
    );
  } catch (error) {
    explainError(error);
  } finally {
    actionBusy.value = "";
  }
}

async function exportBookEditionFormat(edition, format) {
  if (!selectedNovelId.value || !edition?.edition_id) return;
  actionBusy.value = `edition-export-${format}-${edition.edition_id}`;
  try {
    const result = await api.exportBookEditionFormat(
      selectedNovelId.value,
      edition.edition_id,
      format,
      edition.edition_number,
    );
    const url = URL.createObjectURL(result.blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = result.filename;
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    URL.revokeObjectURL(url);
    announce(
      `已导出 Edition ${edition.edition_number} ${format.toUpperCase()}`,
      "success",
    );
  } catch (error) {
    explainError(error);
  } finally {
    actionBusy.value = "";
  }
}

async function selectProject(novelId) {
  selectedNovelId.value = novelId;
  localStorage.setItem("novelforge.novelId", novelId);
  await loadWorkspace();
}

async function createProject() {
  if (createSubmitting.value) return;
  if (!userId.value.trim() || !createForm.title.trim()) {
    announce("请填写创作者 ID 与项目名称", "warning");
    return;
  }
  createSubmitting.value = true;
  actionBusy.value = "create-project";
  try {
    const created = await api.createProject({
      user_id: userId.value.trim(),
      title: createForm.title.trim(),
      genre: createForm.genre.trim(),
      premise: createForm.premise.trim(),
    });
    createOpen.value = false;
    Object.assign(createForm, { title: "", genre: "", premise: "" });
    await loadProjects({ keepSelection: false });
    await selectProject(created.novel_id);
    announce("新项目已建立，可以开始完善故事圣经", "success");
  } catch (error) {
    explainError(error);
  } finally {
    createSubmitting.value = false;
    if (actionBusy.value === "create-project") actionBusy.value = "";
  }
}

function openQuickCreate() {
  cancelQuickOutline({ silent: true });
  Object.assign(quickCreateForm, {
    theme: "",
    features: "",
    title: "",
    genre: "",
    tone: "",
    audience: "",
    povStrategy: "",
    chapterTargetWordCount: 3000,
    endingConstraint: "",
    targetWordCount: 80000,
  });
  quickCreateNovelId.value = "";
  quickCreateBibleAccepted.value = false;
  quickCreateBibleCandidate.value = null;
  quickCreateBibleCandidateText.value = "";
  quickCreateCandidate.value = null;
  quickCreateCandidateText.value = "";
  quickCreateError.value = "";
  quickCreateOpen.value = true;
}

function closeQuickCreate() {
  if (quickCreateBusy.value) {
    cancelQuickOutline();
    return;
  }
  quickCreateOpen.value = false;
}

function quickCreateFeatures() {
  return String(quickCreateForm.features || "")
    .split(/[\r\n,，]/)
    .map((item) => item.trim())
    .filter(Boolean);
}

function quickCreateTones() {
  return String(quickCreateForm.tone || "")
    .split(/[\r\n,，、]/)
    .map((item) => item.trim())
    .filter(Boolean);
}

function stopQuickCreateProgress() {
  if (quickCreateTimer) clearInterval(quickCreateTimer);
  if (quickCreateTimeout) clearTimeout(quickCreateTimeout);
  quickCreateTimer = null;
  quickCreateTimeout = null;
  quickCreateAbortController = null;
  quickCreateStage.value = "";
}

function cancelQuickOutline({ silent = false } = {}) {
  if (quickCreateAbortController) quickCreateAbortController.abort();
  stopQuickCreateProgress();
  quickCreateBusy.value = "";
  if (!silent) quickCreateError.value = "已取消本次大纲生成，可以修改输入后重试。";
}

function startQuickCreateProgress(stage) {
  quickCreateBusy.value = "generate";
  quickCreateStage.value = stage;
  quickCreateElapsed.value = 0;
  quickCreateTimedOut = false;
  quickCreateAbortController = new AbortController();
  quickCreateTimer = setInterval(() => {
    quickCreateElapsed.value += 1;
  }, 1000);
  quickCreateTimeout = setTimeout(() => {
    quickCreateTimedOut = true;
    quickCreateAbortController?.abort();
  }, 180000);
}

function quickCreateInstruction(theme, features) {
  const tones = quickCreateTones();
  return [
    `小说主题：${theme}`,
    features.length ? `小说特色：${features.join("、")}` : "",
    quickCreateForm.genre.trim() ? `类型：${quickCreateForm.genre.trim()}` : "",
    tones.length ? `文风：${tones.join("、")}` : "",
    quickCreateForm.audience.trim()
      ? `目标读者：${quickCreateForm.audience.trim()}`
      : "",
    quickCreateForm.povStrategy.trim()
      ? `叙事视角：${quickCreateForm.povStrategy.trim()}`
      : "",
    Number(quickCreateForm.chapterTargetWordCount)
      ? `单章目标字数：${Number(quickCreateForm.chapterTargetWordCount)}`
      : "",
    quickCreateForm.endingConstraint.trim()
      ? `结局约束：${quickCreateForm.endingConstraint.trim()}`
      : "",
    `目标字数：${Number(quickCreateForm.targetWordCount) || 80000}`,
  ].filter(Boolean).join("\n");
}

async function generateQuickOutline() {
  if (quickCreateBusy.value) return;
  quickCreateError.value = "";
  const theme = quickCreateForm.theme.trim();
  const features = quickCreateFeatures();
  const targetWordCount = Number(quickCreateForm.targetWordCount);
  const chapterTargetWordCount = Number(
    quickCreateForm.chapterTargetWordCount || 0,
  );
  if (!userId.value.trim() || !theme) {
    quickCreateError.value = "请先填写创作者 ID 和故事设想。";
    return;
  }
  if (!Number.isInteger(targetWordCount) || targetWordCount < 1000 || targetWordCount > 10000000) {
    quickCreateError.value = "目标字数必须是 1,000 到 10,000,000 之间的整数。";
    return;
  }
  if (
    !Number.isInteger(chapterTargetWordCount) ||
    chapterTargetWordCount < 0 ||
    chapterTargetWordCount > 100000
  ) {
    quickCreateError.value = "单章目标字数必须是 0 到 100,000 之间的整数。";
    return;
  }
  startQuickCreateProgress(quickCreateNovelId.value ? "正在重新生成故事圣经" : "正在建立创作项目");
  try {
    const title = quickCreateForm.title.trim() || theme.slice(0, 32);
    if (!quickCreateNovelId.value) {
      const created = await api.createProject({
        user_id: userId.value.trim(),
        title,
        genre: quickCreateForm.genre.trim(),
        premise: theme,
        target_word_count: targetWordCount,
        metadata: { creation_mode: "quick_create" },
      });
      quickCreateNovelId.value = created.novel_id;
    }
    quickCreateStage.value = "正在保存结构化 Book Brief";
    const currentBrief = await api.getBookBrief(quickCreateNovelId.value);
    const updatedBrief = await api.updateBookBrief(
      quickCreateNovelId.value,
      quickCreateBookBriefPayload({
        currentBrief,
        title,
        genre: quickCreateForm.genre,
        premise: theme,
        targetWordCount,
        tones: quickCreateTones(),
        audience: quickCreateForm.audience,
        povStrategy: quickCreateForm.povStrategy,
        chapterTargetWordCount,
        endingConstraint: quickCreateForm.endingConstraint,
        additionalRequirements: features,
      }),
    );
    quickCreateStage.value = "正在建立可恢复的 Blueprint 大纲任务";
    await api.createBlueprintRun(
      quickCreateNovelId.value,
      blueprintCreatePayload({
        userId: userId.value,
        instruction: quickCreateInstruction(theme, features),
        provider: workflowForm.provider,
        ...(workflowForm.model ? { model: workflowForm.model } : {}),
        source: "quick_create",
      }),
      {
        idempotencyKey:
          `quick-create:${quickCreateNovelId.value}:` +
          `project-r${updatedBrief.project_revision}`,
      },
    );
    await loadProjects({ keepSelection: false });
    await selectProject(quickCreateNovelId.value);
    quickCreateOpen.value = false;
    activeView.value = "blueprint";
    announce("Blueprint Run 已建立，可生成并统一审核完整大纲", "success");
  } catch (error) {
    if (error?.name === "AbortError") {
      quickCreateError.value = quickCreateTimedOut
        ? "生成超过 180 秒，已自动取消。请检查 DeepSeek 配置与服务后重试。"
        : "已取消本次大纲生成，可以修改输入后重试。";
    } else {
      quickCreateError.value = error instanceof ApiError ? error.message : error?.message || "大纲生成失败";
      explainError(error);
    }
  } finally {
    stopQuickCreateProgress();
    quickCreateBusy.value = "";
  }
}

async function acceptQuickStoryBible() {
  if (!quickCreateBibleCandidate.value || !quickCreateNovelId.value) return;
  quickCreateError.value = "";
  quickCreateBusy.value = "accept-bible";
  try {
    let candidate;
    try {
      candidate = JSON.parse(quickCreateBibleCandidateText.value);
    } catch (error) {
      throw new Error(`故事圣经 JSON 无效：${error.message}`);
    }
    const accepted = await api.acceptStoryBibleCandidate(
      quickCreateNovelId.value,
      {
        candidate,
        source_revisions: quickCreateBibleCandidate.value.source_revisions,
      },
    );
    await api.alignStoryBibleEntities(quickCreateNovelId.value, {
      expected_revision: accepted.story_bible.revision,
      create_missing: true,
    });
    quickCreateBibleAccepted.value = true;
    quickCreateBibleCandidate.value = null;
    quickCreateBibleCandidateText.value = "";
    announce("故事圣经已确认，开始生成 Novel Plan", "success");
    await generateQuickNovelPlan();
  } catch (error) {
    quickCreateError.value = error instanceof ApiError ? error.message : error?.message || "故事圣经接受失败";
    explainError(error);
  } finally {
    if (quickCreateBusy.value === "accept-bible") quickCreateBusy.value = "";
  }
}

async function generateQuickNovelPlan() {
  if (quickCreateBusy.value && quickCreateBusy.value !== "accept-bible") return;
  if (!quickCreateBibleAccepted.value || !quickCreateNovelId.value) return;
  quickCreateError.value = "";
  startQuickCreateProgress("AI 正在生成 Novel Plan 大纲，通常需要 30-120 秒");
  try {
    const theme = quickCreateForm.theme.trim();
    const features = quickCreateFeatures();
    const result = await api.generatePlanCandidate(
      quickCreateNovelId.value,
      {
        target: "novel_plan",
        instruction: quickCreateInstruction(theme, features) +
          "\nStory Bible 已由作者确认。请据此生成可供作者确认的完整长篇 Novel Plan，包含核心冲突、人物弧、分卷规划、主线节拍和结局方向。保持设定具体、因果闭合，并为后续逐章写作留下可验证的伏笔与回收点。",
        provider: workflowForm.provider || "deepseek",
        ...(workflowForm.model ? { model: workflowForm.model } : {}),
        use_memory: false,
        reasoning_effort: "medium",
        temperature: 0.25,
        max_tokens: 4500,
      },
      { signal: quickCreateAbortController.signal },
    );
    quickCreateCandidate.value = result;
    quickCreateCandidateText.value = JSON.stringify(result.candidate, null, 2);
    announce("Novel Plan 候选已生成，请检查后确认", "success");
  } catch (error) {
    if (error?.name === "AbortError") {
      quickCreateError.value = quickCreateTimedOut
        ? "生成超过 180 秒，已自动取消。请检查 DeepSeek 配置与服务后重试。"
        : "已取消本次生成，可以修改输入后重试。";
    } else {
      quickCreateError.value = error instanceof ApiError ? error.message : error?.message || "Novel Plan 生成失败";
      explainError(error);
    }
  } finally {
    stopQuickCreateProgress();
    quickCreateBusy.value = "";
  }
}

async function acceptQuickOutline() {
  if (!quickCreateCandidate.value || !quickCreateNovelId.value) return;
  quickCreateError.value = "";
  quickCreateBusy.value = "accept";
  try {
    let candidate;
    try {
      candidate = JSON.parse(quickCreateCandidateText.value);
    } catch (error) {
      throw new Error(`大纲 JSON 无效：${error.message}`);
    }
    await api.acceptPlanCandidate(
      quickCreateNovelId.value,
      plannerAcceptPayload(quickCreateCandidate.value, candidate),
    );
    await loadProjects({ keepSelection: false });
    await selectProject(quickCreateNovelId.value);
    quickCreateOpen.value = false;
    activeView.value = "planning";
    autoPlanningOpen.value = true;
    announce("大纲已确认，自动规划向导已打开", "success");
  } catch (error) {
    quickCreateError.value = error instanceof ApiError ? error.message : error?.message || "大纲接受失败";
    explainError(error);
  } finally {
    quickCreateBusy.value = "";
  }
}

async function testProviderConnection() {
  if (providerTestBusy.value) return;
  providerTestBusy.value = true;
  providerTestResult.value = null;
  try {
    providerTestResult.value = await api.testProvider({
      ...providerTestForm,
      timeout_ms: Number(providerTestForm.timeout_ms),
    });
  } catch (error) {
    providerTestResult.value = {
      ok: false,
      error: error instanceof ApiError ? error.message : error?.message || "测试失败",
    };
  } finally {
    providerTestBusy.value = false;
  }
}

async function inspectRun(run) {
  actionBusy.value = `run:${run.run_id}`;
  try {
    selectedRun.value = await api.getWorkflow(run.run_id);
  } catch (error) {
    explainError(error);
  } finally {
    actionBusy.value = "";
  }
}

async function resumeRun(run) {
  if (!run?.resumable || actionBusy.value) return;
  actionBusy.value = `resume:${run.run_id}`;
  try {
    const currentCriticBudget = Number(run.request?.critic_budget_tokens || 0);
    const criticMaxTokens = Number(run.request?.critic_max_tokens || 1200);
    const criticCount = Array.isArray(run.request?.critic_names)
      ? run.request.critic_names.length
      : 7;
    const usedCriticTokens = Number(
      run.result?.metadata?.critic_usage?.total_tokens || 0,
    );
    const nextCriticBudget = currentCriticBudget
      ? Math.min(
          1_000_000,
          Math.max(
            currentCriticBudget * 2,
            usedCriticTokens + criticMaxTokens * criticCount,
          ),
        )
      : 0;
    const resumed = await api.resumeWorkflow(run.run_id, {
      review_max_tokens: 3600,
      review_retry_attempts: 1,
      ...(currentCriticBudget ? { critic_budget_tokens: nextCriticBudget } : {}),
    });
    await loadWorkspace();
    selectedRun.value = resumed;
    announce(
      resumed.quality_gate_passed
        ? "评审已恢复并通过质量门"
        : "已创建恢复运行，请查看新的运行状态",
      resumed.quality_gate_passed ? "success" : "info",
    );
  } catch (error) {
    explainError(error);
  } finally {
    actionBusy.value = "";
  }
}

async function cancelRun(run) {
  if (!run?.run_id || !selectedRunCanCancel.value || actionBusy.value) return;
  actionBusy.value = `cancel:${run.run_id}`;
  let orchestrationPauseFailed = false;
  try {
    const orchestrationId = run.request?.metadata?.orchestration_id;
    const orchestration = orchestrationId
      ? workspace.orchestrations.find(
          (item) => item.orchestration_id === orchestrationId,
        )
      : null;
    if (
      orchestration &&
      !["paused", "completed", "failed"].includes(orchestration.status)
    ) {
      try {
        await api.controlOrchestration(
          selectedNovelId.value,
          orchestration.orchestration_id,
          "pause",
          orchestration.revision,
        );
      } catch {
        orchestrationPauseFailed = true;
      }
    }

    const submission = await api.cancelWorkflow(run.run_id);
    selectedRun.value = submission.run;
    await refreshProductionState();
    const cancelling = submission.job?.queue_status === "cancelling";
    announce(
      orchestrationPauseFailed
        ? `${cancelling ? "取消请求已提交" : "运行已取消"}，但全书任务未能同步暂停`
        : selectedRunHasOrchestration.value
          ? `${cancelling ? "取消请求已提交" : "运行已取消"}，全书任务已暂停`
          : cancelling
            ? "取消请求已提交"
            : "运行已取消",
      orchestrationPauseFailed ? "warning" : "success",
    );
  } catch (error) {
    explainError(error);
  } finally {
    actionBusy.value = "";
  }
}

async function importRun(run) {
  actionBusy.value = `import:${run.run_id}`;
  try {
    const detail =
      selectedRun.value?.run_id === run.run_id
        ? selectedRun.value
        : await api.getWorkflow(run.run_id);
    const existingChapter = workspace.manuscripts.find(
      (item) => item.chapter_plan_id === detail.request.chapter_plan_id,
    );
    const result = await api.importWorkflow(
      selectedNovelId.value,
      run.run_id,
      existingChapter?.revision ?? null,
    );
    await loadWorkspace();
    activeView.value = "manuscript";
    await openManuscript(result.chapter.manuscript_chapter_id);
    announce(result.deduplicated ? "该运行已导入，已打开正文" : "候选正文已导入", "success");
  } catch (error) {
    explainError(error);
  } finally {
    actionBusy.value = "";
  }
}

async function openManuscript(chapterId) {
  selectedChapterId.value = chapterId;
  actionBusy.value = `chapter:${chapterId}`;
  projection.value = null;
  try {
    const [detail, revisions] = await Promise.all([
      api.getManuscript(selectedNovelId.value, chapterId),
      api.listRevisions(selectedNovelId.value, chapterId),
    ]);
    manuscriptDetail.value = detail;
    manuscriptRevisions.value = revisions;
    selectedRevisionNumber.value =
      latestApprovedRevision(revisions)?.revision ||
      detail.chapter.accepted_revision ||
      revisions[0]?.revision ||
      null;
    if (selectedRevisionNumber.value) await loadProjection();
  } catch (error) {
    explainError(error);
  } finally {
    actionBusy.value = "";
  }
}

async function loadProjection() {
  if (!selectedChapterId.value || !selectedRevisionNumber.value) return;
  try {
    projection.value = await api.getProjection(
      selectedNovelId.value,
      selectedChapterId.value,
      selectedRevisionNumber.value,
    );
  } catch (error) {
    if (error instanceof ApiError && error.status === 404) {
      projection.value = null;
      return;
    }
    explainError(error);
  }
}

async function advanceAcceptedOrchestrations({ manuscriptChapterId, revision, workflowRunId } = {}) {
  if (currentRevisionIsBookRevision.value) {
    return { advanced: 0, failed: 0, skippedBookRevision: true };
  }
  const waiting = workspace.orchestrations.filter(
    (item) => item.status === "waiting_for_acceptance",
  );
  if (!waiting.length) return { advanced: 0, failed: 0 };
  const details = await Promise.all(
    waiting.map(async (item) => {
      try {
        return await api.getOrchestration(selectedNovelId.value, item.orchestration_id);
      } catch {
        return null;
      }
    }),
  );
  const matching = details
    .map((detail, index) => ({ detail, summary: waiting[index] }))
    .filter(({ detail }) =>
      orchestrationMatchesManuscriptRevision(detail, {
        manuscriptChapterId,
        revision,
        workflowRunId,
      }),
    );
  if (!matching.length) return { advanced: 0, failed: 0 };
  const results = await Promise.allSettled(
    matching.map(({ summary }) =>
      api.controlOrchestration(
        selectedNovelId.value,
        summary.orchestration_id,
        "advance",
        summary.revision,
      ),
    ),
  );
  return {
    advanced: results.filter((item) => item.status === "fulfilled").length,
    failed: results.filter((item) => item.status === "rejected").length,
  };
}

async function acceptCurrentRevision() {
  if (!currentRevision.value || !manuscriptDetail.value) return;
  actionBusy.value = "accept";
  try {
    const result = await api.acceptRevision(
      selectedNovelId.value,
      selectedChapterId.value,
      currentRevision.value.revision,
      manuscriptDetail.value.chapter.revision,
    );
    projection.value = result.fact_projection;
    const orchestrationAdvance = await advanceAcceptedOrchestrations({
      manuscriptChapterId: selectedChapterId.value,
      revision: currentRevision.value.revision,
      workflowRunId: currentRevision.value.source_workflow_run_id,
    });
    await loadWorkspace();
    await openManuscript(selectedChapterId.value);
    if (orchestrationAdvance.failed) {
      announce("正文已接受，但全书任务自动推进失败；请到章节生产页点击“推进”", "warning");
    } else {
      announce(
        result.changed
          ? orchestrationAdvance.skippedBookRevision
            ? "修订候选已接受，事实投影已启动；书级修订不会推进普通全书任务"
            : orchestrationAdvance.advanced
              ? "正文已接受，事实投影已启动，下一章已自动进入生产"
              : "正文已接受，事实投影已启动"
          : "该修订已是接受版本",
        "success",
      );
    }
  } catch (error) {
    explainError(error);
  } finally {
    actionBusy.value = "";
  }
}

async function retryProjection() {
  actionBusy.value = "retry-projection";
  try {
    projection.value = await api.retryProjection(
      selectedNovelId.value,
      selectedChapterId.value,
      selectedRevisionNumber.value,
    );
    announce(
      projection.value.status === "completed" ? "事实投影已完成" : "已提交重试",
      projection.value.status === "completed" ? "success" : "info",
    );
  } catch (error) {
    explainError(error);
  } finally {
    actionBusy.value = "";
  }
}

async function createOrchestration(selection = null) {
  if (workflowForm.production_mode === "authorized_auto") {
    const expiresAt = new Date(workflowForm.authorization_expires_at);
    if (
      !workflowForm.authorization_id.trim() ||
      !Number(workflowForm.authorization_revision) ||
      Number.isNaN(expiresAt.getTime())
    ) {
      announce("请填写完整的生产授权 ID、revision 和有效期", "warning");
      return;
    }
  }
  if (!workspace.chapterPlans.length || workspace.plan?.is_stale) {
    announce("需要 fresh Novel Plan 和 Chapter Plan 才能启动生产", "warning");
    return;
  }
  const selectedChapterPlanIds = new Set(selection?.chapterPlanIds || []);
  if (selectedChapterPlanIds.size) {
    const selectedPlans = workspace.chapterPlans.filter((item) =>
      selectedChapterPlanIds.has(item.chapter_plan_id),
    );
    if (
      selectedPlans.length !== selectedChapterPlanIds.size ||
      selectedPlans.some((item) => item.is_stale)
    ) {
      announce("本轮 Chapter Plan 已变化或过期，请重新检查后再启动", "warning");
      return;
    }
    const expectedRevisions = selection.chapterPlanRevisions || [];
    const currentById = new Map(
      selectedPlans.map((item) => [item.chapter_plan_id, Number(item.revision)]),
    );
    const revisionMismatch = selection.chapterPlanIds.some(
      (chapterPlanId, index) =>
        currentById.get(chapterPlanId) !== Number(expectedRevisions[index]),
    );
    const currentArc = workspace.arcs.find((item) => item.arc_id === selection.arcId);
    if (
      revisionMismatch ||
      !currentArc ||
      currentArc.is_stale ||
      Number(currentArc.revision) !== Number(selection.arcRevision)
    ) {
      announce("本轮规划修订已变化，请重新检查后再启动", "warning");
      return;
    }
  }
  actionBusy.value = "create-orchestration";
  try {
    const scoped = Boolean(selection?.arcId);
    const result = await api.createOrchestration(
      selectedNovelId.value,
      buildOrchestrationPayload({
        userId: workspace.project.user_id,
        workflow: workflowForm,
        selection,
      }),
      scoped
        ? `auto-planning:${selectedNovelId.value}:${selection.arcId}:r${selection.arcRevision}:${selection.startChapterNumber}-${selection.endChapterNumber}:${selection.chapterPlanRevisions.join("-")}`
        : `workbench:${selectedNovelId.value}:${Date.now()}`,
    );
    await loadWorkspace();
    const detail = result.orchestration;
    announce(
      scoped
        ? `第 ${selection.startChapterNumber}—${selection.endChapterNumber} 章生产任务已建立，第 ${detail?.steps?.[0]?.chapter_number || selection.startChapterNumber} 章已进入队列`
        : "全小说生产任务已建立，首个未接受章节已进入队列",
      "success",
    );
  } catch (error) {
    explainError(error);
  } finally {
    actionBusy.value = "";
  }
}

function openWorkflowComposer() {
  const plan = workspace.chapterPlans.find((item) => !item.is_stale);
  workflowForm.chapter_plan_id = plan?.chapter_plan_id || "";
  workflowForm.instruction = plan
    ? `按已接受的第 ${plan.chapter_number} 章规划《${plan.title}》写出完整正文，并承接此前已接受正文。`
    : "";
  workflowForm.idempotency_key = globalThis.crypto?.randomUUID?.() || `${Date.now()}`;
  workflowOpen.value = true;
}

async function enqueueChapterWorkflow() {
  const plan = workspace.chapterPlans.find(
    (item) => item.chapter_plan_id === workflowForm.chapter_plan_id,
  );
  if (!plan || plan.is_stale) {
    announce("请选择 fresh Chapter Plan", "warning");
    return;
  }
  actionBusy.value = "enqueue-workflow";
  try {
    const submission = await api.enqueueWorkflow(
      {
        user_id: workspace.project.user_id,
        novel_id: selectedNovelId.value,
        instruction: workflowForm.instruction.trim(),
        chapter_plan_id: plan.chapter_plan_id,
        chapter_plan_revision: plan.revision,
        provider: workflowForm.provider,
        ...(workflowForm.model ? { model: workflowForm.model } : {}),
        review_max_tokens: Number(workflowForm.review_max_tokens),
        use_memory: true,
        auto_rewrite: workflowForm.auto_rewrite,
        max_revision_rounds: Number(workflowForm.max_revision_rounds),
        minimum_overall_score: Number(workflowForm.minimum_overall_score),
        critic_mode: workflowForm.critic_mode,
        critic_names: [...workflowForm.critic_names],
        critic_provider: workflowForm.critic_provider || null,
        critic_model: workflowForm.critic_model || null,
        critic_reasoning_effort: workflowForm.critic_reasoning_effort,
        critic_temperature: Number(workflowForm.critic_temperature),
        critic_max_tokens: Number(workflowForm.critic_max_tokens),
        critic_timeout_ms: Number(workflowForm.critic_timeout_ms),
        critic_budget_tokens: Number(workflowForm.critic_budget_tokens),
        critic_input_cost_per_1k: Number(workflowForm.critic_input_cost_per_1k),
        critic_output_cost_per_1k: Number(workflowForm.critic_output_cost_per_1k),
        critic_cost_currency: workflowForm.critic_cost_currency,
      },
      {
        idempotencyKey: `workbench:${selectedNovelId.value}:${plan.chapter_plan_id}:${workflowForm.idempotency_key}`,
        priority: Number(workflowForm.priority),
      },
    );
    workflowOpen.value = false;
    await loadWorkspace();
    selectedRun.value = submission.run;
    announce(
      submission.deduplicated ? "相同 Workflow 已在队列中" : "章节 Workflow 已进入队列",
      "success",
    );
  } catch (error) {
    explainError(error);
  } finally {
    actionBusy.value = "";
  }
}

function relayNotice(payload) {
  announce(payload.message, payload.tone);
}

async function completeBlueprint() {
  await loadWorkspace();
}

async function completeAutoPlanning(completion) {
  await loadWorkspace();
  activeView.value = "production";
  if (completion?.startProduction) {
    await createOrchestration(completion);
    return;
  }
  announce("故事弧和章节规划已准备完成，可以检查后启动章节生产", "success");
}

async function controlOrchestration(item, action) {
  actionBusy.value = `${action}:${item.orchestration_id}`;
  try {
    await api.controlOrchestration(
      selectedNovelId.value,
      item.orchestration_id,
      action,
      item.revision,
    );
    await loadWorkspace();
    const actionLabels = {
      pause: "暂停",
      resume: "恢复",
      retry: "重试",
      advance: "推进",
      "revoke-authorization": "撤销自动授权",
    };
    announce(`生产任务已${actionLabels[action] || action}`, "success");
  } catch (error) {
    explainError(error);
  } finally {
    actionBusy.value = "";
  }
}

function openAuthorizationEditor(item) {
  authorizationTarget.value = item;
  authorizationForm.authorization_id = item.authorization_id || "";
  authorizationForm.authorization_revision =
    Number(item.authorization_last_revision || item.authorization_revision || 0) + 1;
  authorizationForm.authorization_expires_at = "";
  authorizationForm.reason = item.production_mode === "authorized_auto"
    ? "author_updated"
    : "author_granted";
}

function closeAuthorizationEditor() {
  authorizationTarget.value = null;
}

async function updateAuthorization() {
  const item = authorizationTarget.value;
  if (!item) return;
  const expiresAt = new Date(authorizationForm.authorization_expires_at);
  if (
    !authorizationForm.authorization_id.trim() ||
    !Number(authorizationForm.authorization_revision) ||
    Number.isNaN(expiresAt.getTime()) ||
    expiresAt <= new Date()
  ) {
    announce("请填写有效的授权 ID、revision 和未来时间", "danger");
    return;
  }
  actionBusy.value = `update-authorization:${item.orchestration_id}`;
  try {
    await api.updateOrchestrationAuthorization(
      selectedNovelId.value,
      item.orchestration_id,
      item.revision,
      {
        authorization_id: authorizationForm.authorization_id.trim(),
        authorization_revision: Number(authorizationForm.authorization_revision),
        authorization_expires_at: expiresAt.toISOString(),
        reason: authorizationForm.reason.trim() || "author_updated",
      },
    );
    closeAuthorizationEditor();
    await loadWorkspace();
    announce("自动授权已更新", "success");
  } catch (error) {
    explainError(error);
  } finally {
    actionBusy.value = "";
  }
}

watch(userId, (value) => localStorage.setItem("novelforge.userId", value.trim()));
watch(selectedNovelId, () => {
  selectedBookFindingIds.value = [];
  clearEditionCover();
  Object.assign(editionPublicationForm, {
    title: "",
    author: "",
    subtitle: "",
    description: "",
    publisher: "",
    language: "zh-CN",
    copyrightNotice: "",
  });
  Object.assign(editionLayoutForm, DEFAULT_EDITION_LAYOUT);
});
watch(selectedRevisionNumber, () => loadProjection());
watch(
  () => editionLayoutForm.chapter_start_on_right_page,
  (enabled) => {
    if (!enabled) {
      editionLayoutForm.mirrored_running_headers = false;
      editionLayoutForm.suppress_chapter_opening_headers = false;
    }
  },
);
watch(
  [
    () => editionLayoutForm.running_header,
    () => editionLayoutForm.mirrored_running_headers,
  ],
  ([runningHeader, mirroredHeaders]) => {
    if (runningHeader === "none" && !mirroredHeaders) {
      editionLayoutForm.suppress_chapter_opening_headers = false;
    }
  },
);
watch(
  () => editionLayoutForm.page_numbers,
  (enabled) => {
    if (!enabled) editionLayoutForm.outside_page_numbers = false;
  },
);
watch(
  () => workflowForm.provider,
  (name) => {
    const provider = providerCatalog.value.find((item) => item.name === name);
    if (
      provider &&
      !provider.supported_models.includes(workflowForm.model)
    ) {
      workflowForm.model =
        provider.default_model || provider.supported_models[0] || "";
    }
  },
);

onMounted(async () => {
  await Promise.all([probeEngine(), loadProviderCatalog()]);
  await loadProjects();
  if (selectedNovelId.value) await loadWorkspace();
  startProductionRefresh();
});

onBeforeUnmount(() => stopProductionRefresh());
</script>

<template>
  <div class="app-shell">
    <aside class="sidebar">
      <div class="brand-row">
        <div class="brand-seal">NF</div>
        <div>
          <strong>NovelForge</strong>
          <span>长篇创作系统</span>
        </div>
      </div>

      <nav class="primary-nav" aria-label="主导航">
        <button
          v-for="item in navItems"
          :key="item.key"
          type="button"
          :class="{ active: activeView === item.key }"
          @click="activeView = item.key"
        >
          <span class="nav-mark">{{ item.mark }}</span>
          {{ item.label }}
        </button>
      </nav>

      <div class="library-head">
        <span>项目库</span>
        <button type="button" class="icon-button" title="新建项目" @click="createOpen = true">＋</button>
      </div>
      <label class="search-box">
        <span>⌕</span>
        <input v-model="projectFilter" placeholder="搜索项目" />
      </label>
      <div class="project-list" :class="{ muted: loadingProjects }">
        <button
          v-for="item in filteredProjects"
          :key="item.novel_id"
          type="button"
          class="project-item"
          :class="{ active: item.novel_id === selectedNovelId }"
          @click="selectProject(item.novel_id)"
        >
          <span class="project-glyph">{{ item.title.slice(0, 1) }}</span>
          <span>
            <strong>{{ item.title }}</strong>
            <small>{{ item.genre || "未设类型" }} · r{{ item.revision }}</small>
          </span>
        </button>
        <p v-if="!filteredProjects.length" class="empty-copy">
          {{ userId ? "还没有项目" : "填写创作者 ID 后加载项目" }}
        </p>
      </div>

      <div class="identity-card">
        <label for="user-id">创作者 ID</label>
        <div class="identity-input">
          <input id="user-id" v-model="userId" placeholder="user_id" @keyup.enter="connectIdentity" />
        </div>
        <label for="access-token">访问令牌（仅当前浏览器会话）</label>
        <div class="identity-input">
          <input id="access-token" v-model="accessToken" type="password" autocomplete="current-password" placeholder="Bearer token；开发模式可留空" @keyup.enter="connectIdentity" />
          <button type="button" @click="connectIdentity">连接</button>
        </div>
      </div>
    </aside>

    <main class="workspace">
      <header class="topbar">
        <div>
        <p class="eyebrow">{{ activeView === "overview" ? "STORY OPERATIONS" : activeView === "blueprint" ? "BLUEPRINT REVIEW" : activeView === "planning" ? "PLANNING STUDIO" : activeView === "production" ? "CHAPTER PRODUCTION" : activeView === "edition" ? "BOOK EDITION" : "MANUSCRIPT REVIEW" }}</p>
          <h1>{{ workspace.project?.title || "选择或建立一个创作项目" }}</h1>
        </div>
        <div class="topbar-actions">
          <span :class="['connection-pill', engineStatus]"><i></i> {{ engineStatus === "online" ? "本地引擎在线" : engineStatus === "offline" ? "本地引擎离线" : "检测本地引擎" }}</span>
          <button type="button" class="quiet-button" @click="providerConfigOpen = true">模型配置</button>
          <button type="button" class="quiet-button" @click="openQuickCreate">快速创作</button>
          <button type="button" class="quiet-button" :disabled="!selectedNovelId || !workspace.plan || workspace.plan.is_stale" @click="autoPlanningOpen = true">自动规划</button>
          <button type="button" class="quiet-button" :disabled="actionBusy === 'export' || !selectedNovelId" @click="exportNovel">
            {{ actionBusy === "export" ? "导出中…" : "导出小说" }}
          </button>
          <button type="button" class="quiet-button" :disabled="loadingWorkspace" @click="loadWorkspace">
            {{ loadingWorkspace ? "同步中…" : "同步数据" }}
          </button>
        </div>
      </header>

      <section v-if="!selectedNovelId" class="welcome-panel">
        <div class="welcome-copy">
          <p class="eyebrow">LOCAL-FIRST NOVEL STUDIO</p>
          <h2>把宏大故事，拆成每一步都可验证的生产链。</h2>
          <p>从故事圣经到正式正文，每次生成都保留来源、修订与人工接受边界。</p>
          <button type="button" class="primary-button" @click="openQuickCreate">从主题开始创作</button>
        </div>
        <div class="welcome-orbit" aria-hidden="true">
          <span>构思</span><span>规划</span><span>写作</span><span>审核</span>
          <strong>NF</strong>
        </div>
      </section>

      <BlueprintStudio
        v-else-if="activeView === 'blueprint'"
        :novel-id="selectedNovelId"
        :user-id="userId"
        :provider="workflowForm.provider"
        :model="workflowForm.model"
        @notice="relayNotice"
        @accepted="completeBlueprint"
      />

      <PlanningStudio
        v-else-if="activeView === 'planning'"
        :novel-id="selectedNovelId"
        :workspace="workspace"
        :provider="workflowForm.provider"
        :model="workflowForm.model"
        @notice="relayNotice"
        @refresh="loadWorkspace"
      />

      <template v-else-if="activeView === 'edition'">
        <section class="edition-layout">
          <article class="panel edition-review-card">
            <div class="panel-heading"><div><p class="eyebrow">BOOK REVIEW</p><h2>书级冻结检查</h2></div><b :class="['status-chip', workspace.bookReview?.status || 'pending']">{{ statusLabel(workspace.bookReview?.status) }}</b></div>
            <template v-if="workspace.bookReview">
              <div class="metric-grid">
                <div><strong>{{ workspace.bookReview.summary.accepted_chapters }}</strong><span>/ {{ workspace.bookReview.summary.planned_chapters }} 章已接受</span></div>
                <div><strong>{{ workspace.bookReview.summary.accepted_word_count }}</strong><span>接受正文字符</span></div>
                <div><strong>{{ workspace.bookReview.summary.quality_vector.overall || "—" }}</strong><span>平均总分</span></div>
                <div><strong>{{ workspace.bookReview.summary.duplicate_chapter_pairs.length }}</strong><span>跨章重复</span></div>
              </div>
              <p class="edition-token">快照 {{ workspace.bookReview.snapshot_token.slice(0, 16) }}… · r{{ workspace.bookReview.project_revision }}</p>
             <div v-if="workspace.bookReview.findings?.length" class="edition-findings">
               <div v-for="finding in workspace.bookReview.findings.slice(0, 8)" :key="finding.finding_id || `${finding.code}-${finding.path}`">
                 <input v-model="selectedBookFindingIds" type="checkbox" :value="finding.finding_id" :aria-label="`选择 ${finding.code}`" />
                 <b>{{ finding.code }}</b>
                 <span>{{ finding.message }}<small> · {{ statusLabel(finding.handling_status) }}</small></span>
                 <select :value="finding.handling_status" :disabled="actionBusy !== ''" @change="updateBookReviewFinding(finding, $event.target.value)">
                   <option value="open">待处理</option>
                   <option value="acknowledged">已知悉</option>
                   <option value="resolved">已解决（待复审）</option>
                   <option value="wont_fix">不修复</option>
                 </select>
               </div>
             </div>
             <button v-if="workspace.bookReview.findings?.length" type="button" class="quiet-button compact" :disabled="actionBusy !== '' || !selectedBookFindingIds.length" @click="createBookRevisionBranch">创建修订分支（{{ selectedBookFindingIds.length }} 项）</button>
             <p v-if="workspace.bookReview.stale_findings?.length" class="edition-token">另有 {{ workspace.bookReview.stale_findings.length }} 条旧快照处理记录，已标记 stale。</p>
             <p v-if="!workspace.bookReview.findings?.length" class="panel-empty">当前快照满足 Edition 冻结门槛。</p>
              <div class="edition-publication-grid">
                <label>成书标题<input v-model="editionPublicationForm.title" maxlength="256" placeholder="默认使用项目标题" /></label>
                <label>作者<input v-model="editionPublicationForm.author" maxlength="256" placeholder="可选" /></label>
                <label>副标题<input v-model="editionPublicationForm.subtitle" maxlength="256" placeholder="可选" /></label>
                <label>出版社<input v-model="editionPublicationForm.publisher" maxlength="256" placeholder="可选" /></label>
                <label>语言<input v-model="editionPublicationForm.language" maxlength="16" placeholder="zh-CN" /></label>
                <label>版权声明<input v-model="editionPublicationForm.copyrightNotice" maxlength="1000" placeholder="可选" /></label>
                <label class="edition-publication-wide">简介<textarea v-model="editionPublicationForm.description" rows="2" maxlength="4000" placeholder="可选的成书简介"></textarea></label>
                <label class="edition-publication-wide">封面图片（可选）<input ref="editionCoverInput" type="file" accept="image/png,image/jpeg" @change="selectEditionCover" /><small>PNG/JPEG，最大 5 MB；图片会随 Edition 一起冻结。</small></label>
                <label v-if="editionCoverPayload" class="edition-publication-wide">封面替代文本<input v-model="editionCoverAltText" maxlength="512" :placeholder="editionPublicationForm.title || workspace.project?.title || '封面说明'" /></label>
                <div v-if="editionCoverPayload" class="edition-publication-wide edition-cover-summary"><span>已选择：{{ editionCoverFileName }}</span><button type="button" class="quiet-button compact" @click="clearEditionCover">移除封面</button></div>
                <label>页面尺寸<select v-model="editionLayoutForm.page_size"><option value="a4">A4</option><option value="a5">A5</option><option value="letter">Letter</option></select></label>
                <label>字体<select v-model="editionLayoutForm.font_family"><option value="serif">衬线</option><option value="sans-serif">无衬线</option><option value="Noto Serif CJK SC">思源宋体</option><option value="Noto Sans CJK SC">思源黑体</option></select></label>
                <label>版心边距（毫米）<input v-model.number="editionLayoutForm.margin_mm" type="number" min="8" max="40" step="1" /></label>
                <label>装订线（毫米）<input v-model.number="editionLayoutForm.binding_gutter_mm" type="number" min="0" max="20" step="1" /></label>
                <label>字号（磅）<input v-model.number="editionLayoutForm.font_size_pt" type="number" min="9" max="18" step="1" /></label>
                <label>行距<select v-model.number="editionLayoutForm.line_spacing"><option :value="1">单倍</option><option :value="1.15">1.15 倍</option><option :value="1.5">1.5 倍</option><option :value="2">双倍</option><option :value="2.5">2.5 倍</option></select></label>
                <label>首行缩进（字符）<input v-model.number="editionLayoutForm.paragraph_indent_em" type="number" min="0" max="4" step="0.5" /></label>
                <label>正文对齐<select v-model="editionLayoutForm.text_align"><option value="left">左对齐</option><option value="justify">两端对齐</option></select></label>
                <label>页眉<select v-model="editionLayoutForm.running_header"><option value="none">无</option><option value="book_title">书名</option></select></label>
                <label>页脚<select v-model="editionLayoutForm.running_footer"><option value="none">无</option><option value="book_title">书名</option></select></label>
                <label>起始页码<input v-model.number="editionLayoutForm.page_number_start" type="number" min="1" max="9999" step="1" :disabled="!editionLayoutForm.page_numbers" /></label>
                <label class="edition-layout-toggle"><input v-model="editionLayoutForm.chapter_page_break" type="checkbox" />章节单独换页</label>
                <label class="edition-layout-toggle"><input v-model="editionLayoutForm.chapter_start_on_right_page" type="checkbox" />章节从右页（奇数页）开始</label>
                <label class="edition-layout-toggle"><input v-model="editionLayoutForm.mirrored_running_headers" type="checkbox" :disabled="!editionLayoutForm.chapter_start_on_right_page" />左右页差异页眉（左：书名，右：章名）</label>
                <label class="edition-layout-toggle"><input v-model="editionLayoutForm.suppress_chapter_opening_headers" type="checkbox" :disabled="!editionLayoutForm.chapter_start_on_right_page || (editionLayoutForm.running_header === 'none' && !editionLayoutForm.mirrored_running_headers)" />章节起始页隐藏页眉</label>
                <label class="edition-layout-toggle"><input v-model="editionLayoutForm.include_toc" type="checkbox" />生成目录页</label>
                <label class="edition-layout-toggle"><input v-model="editionLayoutForm.page_numbers" type="checkbox" />显示页码</label>
                <label class="edition-layout-toggle"><input v-model="editionLayoutForm.outside_page_numbers" type="checkbox" :disabled="!editionLayoutForm.page_numbers" />页码置于装订外侧</label>
                <label class="edition-layout-toggle"><input v-model="editionLayoutForm.suppress_first_page_running_matter" type="checkbox" />首页隐藏页眉页脚</label>
                <label class="edition-layout-toggle"><input v-model="editionLayoutForm.widow_orphan_control" type="checkbox" />防止段落孤行寡行</label>
              </div>
             <button type="button" class="primary-button" :disabled="actionBusy !== '' || workspace.bookReview.status !== 'pass'" @click="freezeBookEdition">{{ actionBusy === 'edition' ? '冻结中…' : '冻结当前 Edition' }}</button>
            </template>
            <p v-else class="panel-empty">正在读取书级审核。</p>
          </article>
          <article class="panel edition-list-card">
            <div class="panel-heading"><div><p class="eyebrow">FROZEN EDITIONS</p><h2>成书版本</h2></div><span>{{ workspace.editions.length }}</span></div>
            <div v-for="edition in workspace.editions" :key="edition.edition_id" class="edition-row">
              <div><strong>Edition {{ edition.edition_number }} · {{ edition.title }}</strong><small>{{ formatDate(edition.created_at) }} · {{ edition.chapter_count }} 章 · r{{ edition.project_revision }}{{ edition.cover ? ' · 含封面' : '' }}</small></div>
              <div class="edition-row-actions">
                <b class="status-chip success">已冻结</b>
                <button type="button" class="quiet-button compact" :disabled="actionBusy !== ''" @click="exportBookEdition(edition)">{{ actionBusy === `edition-export-${edition.edition_id}` ? "导出中…" : "ZIP" }}</button>
                <button type="button" class="quiet-button compact" :disabled="actionBusy !== ''" @click="exportBookEditionFormat(edition, 'docx')">{{ actionBusy === `edition-export-docx-${edition.edition_id}` ? "…" : "DOCX" }}</button>
                <button type="button" class="quiet-button compact" :disabled="actionBusy !== ''" @click="exportBookEditionFormat(edition, 'epub')">{{ actionBusy === `edition-export-epub-${edition.edition_id}` ? "…" : "EPUB" }}</button>
              </div>
            </div>
            <p v-if="!workspace.editions.length" class="panel-empty">通过书级检查后冻结第一个 Edition。</p>
            <div v-if="workspace.bookRevisionBranches?.length" class="edition-branches">
              <p class="eyebrow">REVISION BRANCHES</p>
              <div v-for="branch in workspace.bookRevisionBranches" :key="branch.branch_id" class="revision-branch-block">
                <div class="edition-row revision-branch-row">
                  <div><strong>分支 {{ branch.branch_number }} · {{ branch.title }}</strong><small>{{ statusLabel(branch.status) }} · 直接影响 {{ branch.impact.direct_chapter_numbers.length }} 章 · 连续性复查 {{ branch.impact.continuity_recheck_chapters.length }} 章</small><small v-if="workspace.bookRevisionExecutionPlans[branch.branch_id]">执行准备：{{ workspace.bookRevisionExecutionPlans[branch.branch_id].ready_count }} 个可执行 · {{ workspace.bookRevisionExecutionPlans[branch.branch_id].blocked_count }} 个阻断</small></div>
                  <div class="edition-row-actions">
                    <b class="status-chip pending">候选只读</b>
                    <button type="button" class="quiet-button compact" :disabled="bookRevisionPlanLoading === branch.branch_id" @click="toggleBookRevisionExecutionPlan(branch)">{{ bookRevisionPlanLoading === branch.branch_id ? '读取中…' : expandedBookRevisionBranchId === branch.branch_id ? '收起' : '执行准备' }}</button>
                  </div>
                </div>
                <div v-if="expandedBookRevisionBranchId === branch.branch_id" class="revision-execution-card">
                  <template v-if="workspace.bookRevisionExecutionPlans[branch.branch_id]">
                  <div v-if="workspace.bookRevisionAssessments[branch.branch_id]" class="revision-assessment-card">
                    <div class="revision-execution-head"><strong>接受后影响评估</strong><span :class="['status-chip', revisionAssessmentTone(workspace.bookRevisionAssessments[branch.branch_id].status)]">{{ revisionAssessmentLabel(workspace.bookRevisionAssessments[branch.branch_id].status) }}</span></div>
                    <div class="revision-assessment-grid">
                      <span>分支候选已接受 <b>{{ workspace.bookRevisionAssessments[branch.branch_id].branch_candidate_accepted_chapter_numbers?.length || 0 }}</b> 章</span>
                      <span>候选待接受 <b>{{ workspace.bookRevisionAssessments[branch.branch_id].candidate_pending_acceptance_chapter_numbers?.length || 0 }}</b> 章</span>
                      <span>连续性复查 <b>{{ workspace.bookRevisionAssessments[branch.branch_id].continuity_recheck_chapter_numbers?.length || 0 }}</b> 章</span>
                      <span>Story State <b>{{ workspace.bookRevisionAssessments[branch.branch_id].story_state_replay_required ? `从第 ${workspace.bookRevisionAssessments[branch.branch_id].story_state_replay_from_chapter} 章重放` : '无需重放' }}</b></span>
                    </div>
                    <small v-if="workspace.bookRevisionAssessments[branch.branch_id].fact_projection_pending_chapter_numbers?.length">事实投影待处理：第 {{ workspace.bookRevisionAssessments[branch.branch_id].fact_projection_pending_chapter_numbers.join('、') }} 章</small>
                    <small v-if="workspace.bookRevisionAssessments[branch.branch_id].external_change_chapter_numbers?.length" class="revision-execution-blockers">检测到分支外 accepted 改动：第 {{ workspace.bookRevisionAssessments[branch.branch_id].external_change_chapter_numbers.join('、') }} 章</small>
                    <p v-if="workspace.bookRevisionAssessments[branch.branch_id].blockers?.length" class="revision-execution-blockers">{{ workspace.bookRevisionAssessments[branch.branch_id].blockers.map((item) => item.message).join('；') }}</p>
                    <div v-if="workspace.bookRevisionActionPlans[branch.branch_id]" class="revision-action-plan">
                      <div class="revision-execution-head"><strong>受影响动作编排（只读）</strong><span :class="['status-chip', workspace.bookRevisionActionPlans[branch.branch_id].status === 'complete' ? 'success' : workspace.bookRevisionActionPlans[branch.branch_id].status === 'blocked' ? 'danger' : 'pending']">{{ statusLabel(workspace.bookRevisionActionPlans[branch.branch_id].status) }}</span></div>
                      <ol class="revision-action-plan-list">
                        <li v-for="step in workspace.bookRevisionActionPlans[branch.branch_id].steps" :key="`${step.sequence}-${step.action}`">
                          <span><b>{{ step.sequence }}. {{ revisionAssessmentActionLabel(step.action) }}</b><small v-if="step.chapter_numbers?.length"> · 第 {{ step.chapter_numbers.join('、') }} 章</small></span>
                          <span :class="['status-chip', step.status === 'completed' ? 'success' : step.status === 'blocked' ? 'danger' : 'pending']">{{ statusLabel(step.status) }}</span>
                        </li>
                      </ol>
                      <small>步骤按依赖顺序执行；手动批量需要逐次确认。专用授权只绑定当前分支、digest 和动作白名单，最长 24 小时，且不允许自动接受 Manuscript。</small>
                      <button v-if="workspace.bookRevisionActionPlans[branch.branch_id].status === 'ready'" type="button" class="quiet-button compact" :disabled="actionBusy !== ''" @click="executeBookRevisionBatch(branch)">{{ actionBusy === `book-revision-batch:${branch.branch_id}` ? '编排执行中…' : '确认并按计划执行' }}</button>
                      <button v-if="workspace.bookRevisionActionPlans[branch.branch_id].status === 'ready'" type="button" class="quiet-button compact" :disabled="actionBusy !== ''" @click="authorizeAndExecuteBookRevisionBatch(branch)">{{ actionBusy === `book-revision-authorized-batch:${branch.branch_id}` ? '授权执行中…' : '授权 1 小时并执行' }}</button>
                      <div v-if="workspace.bookRevisionActionAuthorizations[branch.branch_id]?.length" class="revision-action-history">
                        <div class="revision-execution-head"><strong>书级修订专用授权</strong><span>{{ workspace.bookRevisionActionAuthorizations[branch.branch_id].length }} 条</span></div>
                        <article v-for="authorization in workspace.bookRevisionActionAuthorizations[branch.branch_id].slice(0, 3)" :key="authorization.authorization_id">
                          <div><b>r{{ authorization.revision }} · {{ authorization.actions.length }} 个动作</b><span :class="['status-chip', authorization.status === 'active' ? 'success' : 'pending']">{{ statusLabel(authorization.status) }}</span></div>
                          <small>有效至 {{ formatDate(authorization.expires_at) }} · 不授权正文接受</small>
                          <button v-if="authorization.status === 'active'" type="button" class="link-button" :disabled="actionBusy !== ''" @click="revokeBookRevisionActionAuthorization(branch, authorization)">{{ actionBusy === `book-revision-authorization-revoke:${authorization.authorization_id}` ? '撤销中…' : '撤销授权' }}</button>
                        </article>
                      </div>
                      <div class="revision-action-coordinator">
                        <div class="revision-execution-head"><strong>跨请求授权协调器</strong><span v-if="latestBookRevisionActionCoordinator(branch.branch_id)" :class="['status-chip', revisionActionCoordinatorTone(latestBookRevisionActionCoordinator(branch.branch_id).status)]">{{ revisionActionCoordinatorLabel(latestBookRevisionActionCoordinator(branch.branch_id).status) }}</span><span v-else class="status-chip pending">未启动</span></div>
                        <template v-if="latestBookRevisionActionCoordinator(branch.branch_id)">
                          <div class="revision-assessment-grid">
                            <span>当前动作 <b>{{ latestBookRevisionActionCoordinator(branch.branch_id).next_action ? revisionAssessmentActionLabel(latestBookRevisionActionCoordinator(branch.branch_id).next_action) : '无' }}</b></span>
                            <span>动作进度 <b>{{ latestBookRevisionActionCoordinator(branch.branch_id).current_action_index }}/{{ latestBookRevisionActionCoordinator(branch.branch_id).actions.length }}</b></span>
                            <span>本动作尝试 <b>{{ latestBookRevisionActionCoordinator(branch.branch_id).current_action_attempt }}/{{ latestBookRevisionActionCoordinator(branch.branch_id).max_attempts_per_action }}</b></span>
                          </div>
                          <small>协调器状态会跨浏览器刷新保留；每次只推进一个动作，不接受 Manuscript。</small>
                          <button v-if="['ready', 'waiting', 'running'].includes(latestBookRevisionActionCoordinator(branch.branch_id).status)" type="button" class="quiet-button compact" :disabled="actionBusy !== ''" @click="advanceBookRevisionActionCoordinator(branch, latestBookRevisionActionCoordinator(branch.branch_id))">{{ actionBusy === `book-revision-coordinator-advance:${latestBookRevisionActionCoordinator(branch.branch_id).coordinator_id}` ? '继续中…' : '继续一步' }}</button>
                          <small v-if="latestBookRevisionActionCoordinator(branch.branch_id).blockers?.length" class="revision-execution-blockers">{{ latestBookRevisionActionCoordinator(branch.branch_id).blockers.slice(0, 2).map((item) => item.message).join('；') }}</small>
                        </template>
                        <button v-else-if="workspace.bookRevisionActionPlans[branch.branch_id].status === 'ready'" type="button" class="quiet-button compact" :disabled="actionBusy !== ''" @click="startBookRevisionActionCoordinator(branch)">{{ actionBusy === `book-revision-coordinator-start:${branch.branch_id}` ? '启动中…' : '启动授权协调器' }}</button>
                      </div>
                    </div>
                    <div v-if="workspace.bookRevisionAssessments[branch.branch_id].recommended_actions?.length" class="revision-assessment-actions">
                      <button v-for="action in bookRevisionActionOptions(workspace.bookRevisionAssessments[branch.branch_id])" :key="action" type="button" class="quiet-button compact" :disabled="actionBusy !== ''" @click="executeBookRevisionAction(branch, action)">{{ actionBusy === `book-revision-action:${branch.branch_id}:${action}` ? '执行中…' : revisionAssessmentActionLabel(action) }}</button>
                      <span v-for="action in workspace.bookRevisionAssessments[branch.branch_id].recommended_actions.filter((item) => !supportedBookRevisionActions.has(item))" :key="action" class="status-chip pending">{{ revisionAssessmentActionLabel(action) }}</span>
                    </div>
                    <div v-if="workspace.bookRevisionAssessmentActions[branch.branch_id]?.length" class="revision-action-history">
                      <div class="revision-execution-head"><strong>最近接受后动作</strong><span>{{ workspace.bookRevisionAssessmentActions[branch.branch_id].length }} 条审计记录</span></div>
                      <article v-for="action in workspace.bookRevisionAssessmentActions[branch.branch_id].slice(0, 5)" :key="action.action_id || `${action.action}-${action.created_at}`">
                        <div><b>{{ revisionAssessmentActionLabel(action.action) }}</b><span :class="['status-chip', action.status === 'completed' ? 'success' : action.status === 'processing' ? 'warning' : 'danger']">{{ statusLabel(action.status) }}</span></div>
                        <small>{{ revisionAssessmentActionSummary(action) }}<template v-if="action.completed_at || action.created_at"> · {{ formatDate(action.completed_at || action.created_at) }}</template></small>
                        <small v-if="action.blockers?.length" class="revision-execution-blockers">阻断：{{ action.blockers.slice(0, 2).map((item) => item.message).join('；') }}</small>
                      </article>
                    </div>
                    <small v-else-if="bookRevisionAssessmentActionsLoading === branch.branch_id">正在读取动作审计记录。</small>
                  </div>
                  <div v-if="workspace.bookRevisionContinuityReports[branch.branch_id]" class="revision-continuity-card">
                    <div class="revision-execution-head"><strong>专用连续性复查</strong><span :class="['status-chip', revisionAssessmentTone(workspace.bookRevisionContinuityReports[branch.branch_id].status)]">{{ statusLabel(workspace.bookRevisionContinuityReports[branch.branch_id].status) }}</span></div>
                    <div class="revision-assessment-grid">
                      <span>检查章节 <b>{{ workspace.bookRevisionContinuityReports[branch.branch_id].checked_chapter_numbers?.length || 0 }}</b></span>
                      <span>发现问题 <b>{{ workspace.bookRevisionContinuityReports[branch.branch_id].finding_count || 0 }}</b></span>
                      <span>报告状态 <b>{{ workspace.bookRevisionContinuityReports[branch.branch_id].status }}</b></span>
                    </div>
                    <small v-if="workspace.bookRevisionContinuityReports[branch.branch_id].checked_chapter_numbers?.length">范围：第 {{ workspace.bookRevisionContinuityReports[branch.branch_id].checked_chapter_numbers.join('、') }} 章</small>
                    <p v-if="workspace.bookRevisionContinuityReports[branch.branch_id].findings?.length" class="revision-execution-blockers">{{ workspace.bookRevisionContinuityReports[branch.branch_id].findings.slice(0, 4).map((item) => item.message).join('；') }}</p>
                    <p v-if="workspace.bookRevisionContinuityReports[branch.branch_id].blockers?.length" class="revision-execution-blockers">{{ workspace.bookRevisionContinuityReports[branch.branch_id].blockers.map((item) => item.message).join('；') }}</p>
                    <button v-if="workspace.bookRevisionContinuityReports[branch.branch_id].status === 'blocked' || workspace.bookRevisionContinuityReports[branch.branch_id].status === 'not_ready'" type="button" class="quiet-button compact" :disabled="bookRevisionContinuityLoading === branch.branch_id" @click="retryBookRevisionContinuityReport(branch)">{{ bookRevisionContinuityLoading === branch.branch_id ? '读取中…' : '重试连续性复查' }}</button>
                  </div>
                  <div class="revision-execution-head"><strong>分支 {{ branch.branch_number }} · 修订执行准备</strong><span>{{ workspace.bookRevisionExecutionPlans[branch.branch_id].ready_count }} ready / {{ workspace.bookRevisionExecutionPlans[branch.branch_id].blocked_count }} blocked</span></div>
                  <div v-if="workspace.bookRevisionExecutionPlans[branch.branch_id].tasks?.length" class="revision-task-list">
                    <article v-for="task in workspace.bookRevisionExecutionPlans[branch.branch_id].tasks" :key="task.task_id" :class="['revision-task', task.status]">
                      <div><b>第 {{ task.chapter_number }} 章</b><span :class="['revision-task-status', revisionTaskStatus(task, revisionWorkflow(task))]">{{ revisionTaskLabel(task) }}</span><button v-if="task.status === 'ready' && !revisionWorkflow(task)" type="button" class="quiet-button compact" :disabled="actionBusy !== ''" @click="enqueueBookRevisionTask(branch, task)">{{ actionBusy === `book-revision-task-${task.task_id}` ? '入队中…' : '入队修订' }}</button><button v-else-if="revisionWorkflow(task) && canImportWorkflow(revisionWorkflow(task))" type="button" class="small-button" :disabled="actionBusy !== ''" @click="importRun(revisionWorkflow(task))">导入正文</button><button v-else-if="revisionWorkflow(task)" type="button" class="link-button" :disabled="actionBusy !== ''" @click="inspectBookRevisionRun(revisionWorkflow(task))">查看运行</button></div>
                      <small v-if="task.status === 'ready'">源正文 r{{ task.source_accepted_revision }} · {{ task.source_content_hash.slice(0, 12) }}… · findings {{ task.finding_codes.join('、') || '通用复查' }}</small>
                      <small v-if="revisionWorkflow(task)">Workflow {{ revisionWorkflow(task).run_id.slice(0, 12) }} · {{ formatDate(revisionWorkflow(task).updated_at) }}</small>
                      <small v-else-if="!revisionWorkflow(task)">{{ task.blockers.map((item) => item.message).join('；') }}</small>
                    </article>
                  </div>
                  <p v-if="workspace.bookRevisionExecutionPlans[branch.branch_id].blockers?.length" class="revision-execution-blockers">{{ workspace.bookRevisionExecutionPlans[branch.branch_id].blockers.map((item) => item.message).join('；') }}</p>
                  <button v-if="workspace.bookRevisionExecutionPlans[branch.branch_id].blockers?.some((item) => item.code === 'execution_plan_unavailable') || workspace.bookRevisionAssessments[branch.branch_id]?.blockers?.some((item) => item.code === 'assessment_unavailable')" type="button" class="quiet-button compact" :disabled="bookRevisionPlanLoading === branch.branch_id || bookRevisionAssessmentLoading === branch.branch_id" @click="retryBookRevisionExecutionPlan(branch)">重试读取</button>
                  <small class="revision-execution-note">准备计划只生成绑定信息；后续必须通过现有 Workflow、Manuscript import 和显式 accept，接受前不触发事实投影或 Story State replay。</small>
                  </template>
                  <p v-else class="panel-empty">正在读取该分支的最新来源门禁。</p>
                </div>
              </div>
            </div>
          </article>
        </section>
      </template>

      <template v-else-if="activeView === 'overview'">
        <BookBriefHistory :novel-id="selectedNovelId" :project-revision="workspace.project?.revision || 0" />
        <section class="hero-grid">
          <article class="story-hero">
            <p class="eyebrow">当前创作意图</p>
            <h2>{{ workspace.project?.premise || "还没有填写故事前提" }}</h2>
            <div class="hero-meta">
              <span>{{ workspace.project?.genre || "类型待定" }}</span>
              <span>{{ workspace.project?.language || "zh-CN" }}</span>
              <span>{{ workspace.project?.target_word_count?.toLocaleString() || 0 }} 字目标</span>
            </div>
          </article>
          <article class="progress-card">
            <div class="ring" :style="{ '--progress': `${productionProgress * 3.6}deg` }">
              <span><strong>{{ productionProgress }}</strong>%</span>
            </div>
            <div>
              <p class="eyebrow">正文推进</p>
              <h3>{{ acceptedCount }} / {{ workspace.chapterPlans.length }} 章已接受</h3>
              <p>{{ readyWorkflowCount }} 个 Workflow 可导入，{{ staleCount }} 个规划对象需要刷新。</p>
            </div>
          </article>
        </section>

        <section class="section-block">
          <div class="section-heading">
            <div><p class="eyebrow">AUTHORITATIVE CHAIN</p><h2>故事生产链</h2></div>
            <span>每一步均绑定精确 revision</span>
          </div>
          <div class="pipeline">
            <article v-for="stage in stages" :key="stage.key" :class="['pipeline-stage', stage.state]">
              <span class="stage-index">{{ stage.index }}</span>
              <i></i>
              <h3>{{ stage.title }}</h3>
              <p>{{ stage.detail }}</p>
            </article>
          </div>
        </section>

        <section class="overview-columns">
          <article class="panel arc-panel">
            <div class="panel-heading"><div><p class="eyebrow">STORY ARCS</p><h2>故事弧</h2></div><span>{{ workspace.arcs.length }}</span></div>
            <div v-if="workspace.arcs.length" class="arc-list">
              <div v-for="arc in workspace.arcs.slice(0, 6)" :key="arc.arc_id" class="arc-row">
                <span class="arc-coordinate">V{{ arc.volume_number }} · A{{ arc.arc_number }}</span>
                <div><strong>{{ arc.title }}</strong><p>{{ arc.objective || arc.summary || "尚未填写目标" }}</p></div>
                <span :class="['status-dot', arc.is_stale ? 'warning' : 'success']">{{ arc.is_stale ? "过期" : `r${arc.revision}` }}</span>
              </div>
            </div>
            <p v-else class="panel-empty">尚未创建故事弧。</p>
          </article>

          <article class="panel pulse-panel">
            <div class="panel-heading"><div><p class="eyebrow">LIVE PULSE</p><h2>生产脉搏</h2></div><span>{{ workspace.workflows.length }}</span></div>
            <div class="metric-grid">
              <div><strong>{{ workspace.chapterPlans.length }}</strong><span>章节规划</span></div>
              <div><strong>{{ workspace.workflows.length }}</strong><span>生成运行</span></div>
              <div><strong>{{ workspace.manuscripts.length }}</strong><span>正文聚合</span></div>
              <div><strong>{{ workspace.orchestrations.length }}</strong><span>全书任务</span></div>
            </div>
            <div class="recent-run" v-for="run in workspace.workflows.slice(0, 3)" :key="run.run_id">
              <span :class="['run-signal', run.execution_status]"></span>
              <div><strong>{{ statusLabel(run.execution_status) }}</strong><small>{{ formatDate(run.updated_at) }} · {{ run.latest_content_length }} 字</small></div>
            </div>
          </article>
        </section>
      </template>

      <template v-else-if="activeView === 'production'">
        <section class="production-head">
          <div><p class="eyebrow">ORCHESTRATION</p><h2>章节生产控制台</h2><p>按冻结的章节规划顺序生成，监督模式逐章接受，授权模式严格自动接受。</p></div>
          <div class="production-actions">
            <label class="production-mode-control">生产模式
              <select v-model="workflowForm.production_mode">
                <option value="supervised">监督模式</option>
                <option value="authorized_auto">授权自动</option>
              </select>
            </label>
            <button type="button" class="quiet-button" :disabled="actionBusy || !workspace.chapterPlans.length" @click="openWorkflowComposer">创建单章 Workflow</button>
            <button type="button" class="primary-button" :disabled="actionBusy || !workspace.chapterPlans.length" @click="createOrchestration()">启动全书生产</button>
          </div>
        </section>
        <section v-if="workflowForm.production_mode === 'authorized_auto'" class="production-authorization">
          <label>授权 ID<input v-model="workflowForm.authorization_id" required maxlength="256" placeholder="作者批准记录编号" /></label>
          <label>授权 revision<input v-model.number="workflowForm.authorization_revision" required type="number" min="1" /></label>
          <label>授权有效至<input v-model="workflowForm.authorization_expires_at" required type="datetime-local" /></label>
          <label>自动接受总分<input v-model.number="workflowForm.auto_accept_minimum_overall_score" type="number" min="0" max="100" /></label>
          <label>自动接受维度最低分<input v-model.number="workflowForm.auto_accept_minimum_dimension_score" type="number" min="0" max="100" /></label>
          <p class="field-note">授权自动模式不会降低质量门；证据不完整、委员会非 pass、规划过期或候选来源不匹配时保留待审，不会自动接受。</p>
        </section>

        <section class="arc-review-strip">
          <div class="section-heading"><div><p class="eyebrow">ARC REVIEW</p><h2>故事弧健康检查</h2></div><span>只读 · accepted-only</span></div>
          <div class="arc-review-grid">
            <article v-for="arc in workspace.arcs" :key="arc.arc_id" class="arc-review-card">
              <div class="arc-review-card-head"><strong>V{{ arc.volume_number }} · A{{ arc.arc_number }} {{ arc.title }}</strong><b :class="['status-chip', workspace.arcReviews[arc.arc_id]?.status || 'review_required']">{{ workspace.arcReviews[arc.arc_id]?.status || '加载中' }}</b></div>
              <template v-if="workspace.arcReviews[arc.arc_id]?.summary">
                <p>{{ workspace.arcReviews[arc.arc_id].summary.accepted_chapters }} / {{ workspace.arcReviews[arc.arc_id].summary.planned_chapters }} 章已接受 · {{ workspace.arcReviews[arc.arc_id].summary.actual_word_count }} / {{ workspace.arcReviews[arc.arc_id].summary.target_word_count }} 字</p>
                <small v-if="workspace.arcReviews[arc.arc_id].findings?.length">{{ workspace.arcReviews[arc.arc_id].findings.length }} 项待处理</small>
                <small v-else>当前 Arc 无待处理 finding</small>
              </template>
              <small v-else>{{ workspace.arcReviews[arc.arc_id]?.findings?.[0]?.message || '正在读取 Arc Review' }}</small>
            </article>
            <p v-if="!workspace.arcs.length" class="panel-empty">尚未创建故事弧。</p>
          </div>
        </section>

        <section class="production-layout">
          <div class="production-main">
            <article class="panel">
              <div class="panel-heading"><div><p class="eyebrow">CHAPTER MAP</p><h2>章节地图</h2></div><span>{{ workspace.chapterPlans.length }}</span></div>
              <div class="chapter-map">
                <div v-for="chapter in workspace.chapterPlans" :key="chapter.chapter_plan_id" :class="['chapter-card', { stale: chapter.is_stale }]">
                  <span class="chapter-number">{{ String(chapter.chapter_number).padStart(2, "0") }}</span>
                  <div><strong>{{ chapter.title }}</strong><p>{{ chapter.objective || chapter.summary || "目标待补充" }}</p><small>r{{ chapter.revision }} · {{ chapter.target_word_count || 0 }} 字</small></div>
                  <span class="chapter-state">{{ chapter.is_stale ? "需刷新" : "可生产" }}</span>
                </div>
                <p v-if="!workspace.chapterPlans.length" class="panel-empty">先完成 Novel Plan、Story Arc 与 Chapter Plan。</p>
              </div>
            </article>

            <article class="panel">
              <div class="panel-heading"><div><p class="eyebrow">WORKFLOW RUNS</p><h2>生成运行</h2></div><span>{{ readyWorkflowCount }} 可导入</span></div>
              <div class="run-table">
                <div class="run-row header"><span>状态</span><span>运行</span><span>质量</span><span>更新时间</span><span></span></div>
                <div v-for="run in workspace.workflows" :key="run.run_id" class="run-row">
                  <span><b :class="['status-chip', run.execution_status]">{{ statusLabel(run.execution_status) }}</b></span>
                  <span><button type="button" class="link-button" @click="inspectRun(run)">{{ run.run_id.slice(0, 8) }}</button><small>{{ run.latest_content_length }} 字</small></span>
                  <span>{{ run.quality_gate_passed ? "通过" : "未通过" }}<small>{{ run.revision_rounds }} 轮修订</small></span>
                  <span>{{ formatDate(run.updated_at) }}</span>
                  <span><button v-if="canImportWorkflow(run)" type="button" class="small-button" :disabled="actionBusy !== ''" @click="importRun(run)">导入正文</button></span>
                </div>
                <p v-if="!workspace.workflows.length" class="panel-empty">还没有章节 Workflow。</p>
              </div>
            </article>
          </div>

          <aside class="production-side">
            <article class="panel orchestrator-card">
              <div class="panel-heading"><div><p class="eyebrow">BOOK RUNS</p><h2>全书任务</h2></div></div>
              <div v-for="item in workspace.orchestrations" :key="item.orchestration_id" class="orchestration-item">
                <div><b :class="['status-chip', orchestrationDisplayStatus(item)]">{{ statusLabel(orchestrationDisplayStatus(item)) }}</b><small>r{{ item.revision }}</small></div>
                <strong>{{ item.accepted_chapters }} / {{ item.total_chapters }} 章</strong>
                <div class="mini-progress"><i :style="{ width: `${progressPercent(item.accepted_chapters, item.total_chapters)}%` }"></i></div>
                <small v-if="item.quality_metrics?.critic_total_tokens">评审 {{ item.quality_metrics.critic_total_tokens }} tokens · {{ item.quality_metrics.critic_estimated_cost || 0 }} {{ item.quality_metrics.currency || 'USD' }}</small>
                <template v-if="workspace.orchestrationRecovery[item.orchestration_id]">
                  <div class="recovery-summary">
                    <span>恢复评估</span>
                    <b :class="['status-chip', workspace.orchestrationRecovery[item.orchestration_id].status]">
                      {{ statusLabel(workspace.orchestrationRecovery[item.orchestration_id].status) }}
                    </b>
                  </div>
                  <small
                    v-if="workspace.orchestrationRecovery[item.orchestration_id].current_chapter_number"
                    :class="{
                      'recovery-blocked': workspace.orchestrationRecovery[item.orchestration_id].status === 'blocked_by_review'
                        || workspace.orchestrationRecovery[item.orchestration_id].reasons?.includes('provider_insufficient_balance'),
                    }"
                  >
                    当前第 {{ workspace.orchestrationRecovery[item.orchestration_id].current_chapter_number }} 章 ·
                    {{ orchestrationRecoveryHint(workspace.orchestrationRecovery[item.orchestration_id]) }}
                  </small>
                  <small v-if="workspace.orchestrationRecovery[item.orchestration_id].reusable_checkpoint">
                    安全 checkpoint：第 {{ workspace.orchestrationRecovery[item.orchestration_id].reusable_checkpoint.chapter_number }} 章已接受
                  </small>
                </template>
                <div class="button-row">
                  <button v-if="item.status === 'paused'" type="button" :disabled="actionBusy !== ''" @click="controlOrchestration(item, 'resume')">恢复</button>
                  <button v-else-if="!['completed', 'failed'].includes(item.status)" type="button" :disabled="actionBusy !== ''" @click="controlOrchestration(item, 'pause')">暂停</button>
                  <button v-if="canRetryOrchestration(item.status, workspace.orchestrationRecovery[item.orchestration_id])" type="button" :disabled="actionBusy !== ''" @click="controlOrchestration(item, 'retry')">{{ item.status === 'waiting_for_acceptance' ? '拒绝并重新生成' : '重试' }}</button>
                  <button v-if="item.production_mode === 'authorized_auto' && !['completed', 'failed'].includes(item.status)" type="button" :disabled="actionBusy !== ''" @click="controlOrchestration(item, 'revoke-authorization')">撤销自动授权</button>
                  <button v-if="!['completed', 'failed'].includes(item.status)" type="button" :disabled="actionBusy !== ''" @click="openAuthorizationEditor(item)">{{ item.production_mode === 'authorized_auto' ? '更新授权' : '授权自动' }}</button>
                  <button v-if="['ready', 'waiting_for_workflow', 'waiting_for_acceptance'].includes(item.status)" type="button" :disabled="actionBusy !== ''" @click="controlOrchestration(item, 'advance')">{{ item.status === 'waiting_for_workflow' ? '同步进度' : '推进' }}</button>
                </div>
              </div>
              <p v-if="!workspace.orchestrations.length" class="panel-empty">尚未启动全书生产任务。</p>
            </article>

            <article v-if="authorizationTarget" class="panel authorization-editor">
              <div class="panel-heading"><div><p class="eyebrow">PRODUCTION AUTHORIZATION</p><h2>更新自动授权</h2></div></div>
              <p class="field-note">新的授权 revision 必须高于历史记录，时间必须在未来。</p>
              <label>授权 ID<input v-model="authorizationForm.authorization_id" maxlength="256" placeholder="作者批准记录编号" /></label>
              <label>授权 revision<input v-model.number="authorizationForm.authorization_revision" type="number" min="1" /></label>
              <label>授权有效至<input v-model="authorizationForm.authorization_expires_at" type="datetime-local" /></label>
              <label>变更原因<input v-model="authorizationForm.reason" maxlength="500" /></label>
              <div class="button-row">
                <button type="button" :disabled="actionBusy !== ''" @click="updateAuthorization">保存授权</button>
                <button type="button" :disabled="actionBusy !== ''" @click="closeAuthorizationEditor">取消</button>
              </div>
            </article>

            <article v-if="selectedRun" class="panel run-inspector">
              <p class="eyebrow">RUN INSPECTOR</p>
              <h2>{{ selectedRun.run_id.slice(0, 12) }}</h2>
              <p>{{ selectedRun.result?.review_report?.summary || "运行详情" }}</p>
              <p v-if="selectedRunFailure" class="run-failure">{{ selectedRunFailure }}</p>
              <dl><div><dt>状态</dt><dd>{{ selectedRunStatus }}</dd></div><div><dt>质量分</dt><dd>{{ selectedRun.result?.quality_scores?.overall ?? "—" }}</dd></div><div><dt>事实候选</dt><dd>{{ selectedRun.result?.review_report?.candidate_facts?.length || 0 }}</dd></div><div><dt>总 tokens</dt><dd>{{ selectedRun.result?.usage?.total_tokens || 0 }}</dd></div><div v-if="selectedRun.result?.committee_report"><dt>评审 tokens</dt><dd>{{ selectedRunCriticUsage.total_tokens || 0 }}{{ selectedRunCriticBudget ? ` / ${selectedRunCriticBudget}` : "" }}</dd></div><div v-if="selectedRun.result?.committee_report"><dt>评审决定</dt><dd>{{ selectedRun.result.committee_report.decision }}</dd></div><div v-if="selectedRunRewriteScope"><dt>改写范围</dt><dd>{{ selectedRunRewriteScope.scope }}{{ selectedRunRewriteScope.affected_scene_ids?.length ? ` · ${selectedRunRewriteScope.affected_scene_ids.length} 场` : "" }}</dd></div><div v-if="selectedRunSceneCheckpoint"><dt>场景断点</dt><dd>第 {{ selectedRunSceneCheckpoint.scene_order || 0 }} 场后</dd></div></dl>
              <small v-if="selectedRunPromptRevisions">Prompt {{ selectedRunPromptRevisions }}</small>
              <button
                v-if="selectedRunCanCancel"
                type="button"
                class="wide-button"
                :disabled="actionBusy !== ''"
                @click="cancelRun(selectedRun)"
              >
                {{ selectedRunHasOrchestration ? "暂停全书并取消当前运行" : "取消运行" }}
              </button>
              <button
                v-if="selectedRun.resumable && !selectedRunHasOrchestration"
                type="button"
                class="wide-button"
                :disabled="actionBusy !== ''"
                @click="resumeRun(selectedRun)"
              >
                提高评审预算并恢复
              </button>
              <small v-else-if="selectedRun.resumable && selectedRunHasOrchestration">
                此运行属于全书任务，请在“全书任务”中点击“同步进度”，系统会按修复后的评审预算重试本章。
              </small>
            </article>
          </aside>
        </section>
      </template>

      <template v-else>
        <section class="manuscript-layout">
          <aside class="manuscript-index panel">
            <div class="panel-heading"><div><p class="eyebrow">MANUSCRIPT</p><h2>正文目录</h2></div><span>{{ acceptedCount }}/{{ workspace.manuscripts.length }}</span></div>
            <button
              v-for="chapter in workspace.manuscripts"
              :key="chapter.manuscript_chapter_id"
              type="button"
              :class="['manuscript-link', { active: selectedChapterId === chapter.manuscript_chapter_id }]"
              @click="openManuscript(chapter.manuscript_chapter_id)"
            >
              <span>{{ String(chapter.chapter_number).padStart(2, "0") }}</span>
              <div><strong>{{ chapterTitle(chapter, workspace.chapterPlans) }}</strong><small>{{ chapter.accepted_revision ? `已接受 r${chapter.accepted_revision}` : "等待接受" }}</small></div>
              <i :class="chapter.accepted_revision ? 'accepted' : ''"></i>
            </button>
            <p v-if="!workspace.manuscripts.length" class="panel-empty">从“章节生产”导入通过质量门的 Workflow。</p>
          </aside>

          <section class="manuscript-reader panel">
            <template v-if="currentRevision">
              <div class="reader-head">
                <div><p class="eyebrow">REVISION {{ currentRevision.revision }}</p><h2>{{ chapterTitle(manuscriptDetail.chapter, workspace.chapterPlans) }}</h2><p>{{ currentRevision.review_summary || "已审核候选正文" }}</p><small v-if="currentRevisionIsBookRevision" class="reader-context">书级修订分支{{ currentRevisionBookBranch ? ` ${currentRevisionBookBranch.branch_number} · ${currentRevisionBookBranch.title}` : "" }}候选 · 来源 Workflow {{ currentRevision.source_workflow_run_id }}</small><small v-else class="reader-context">普通章节生产 · 来源 Workflow {{ currentRevision.source_workflow_run_id }}</small></div>
                <div class="revision-actions">
                  <select v-model.number="selectedRevisionNumber" aria-label="选择正文修订">
                    <option v-for="item in manuscriptRevisions" :key="item.revision" :value="item.revision">r{{ item.revision }} · {{ manuscriptRevisionStatus(item, manuscriptDetail.chapter.accepted_revision) === "accepted" ? "已接受" : item.review_status === "approved" ? "待接受" : "已取代" }}</option>
                  </select>
                  <button type="button" class="primary-button" :disabled="actionBusy || currentRevision.is_accepted || currentRevision.review_status !== 'approved'" @click="acceptCurrentRevision">
                    {{ currentRevision.is_accepted ? "已接受" : "接受此修订" }}
                  </button>
                </div>
              </div>
              <div v-if="currentRevisionDiff.changed" class="revision-diff-panel">
                <div class="revision-diff-head"><strong>{{ currentRevisionIsBookRevision ? "书级修订候选" : "候选正文" }} · 相对 accepted 基线</strong><span>{{ currentRevisionDiff.baselineLength }} → {{ currentRevisionDiff.candidateLength }} 字符</span></div>
                <p>首处变化约在第 {{ currentRevisionDiff.firstChangeIndex + 1 }} 个字符。接受前不会更新 Canon、Memory、Graph 或 Story State。</p>
                <div class="revision-diff-grid"><div><small>accepted</small><pre>{{ currentRevisionDiff.baselineSnippet || "（无 accepted 基线）" }}</pre></div><div><small>candidate</small><pre>{{ currentRevisionDiff.candidateSnippet }}</pre></div></div>
              </div>
              <div class="quality-strip">
                <span v-for="(value, key) in currentRevision.quality_scores" :key="key"><small>{{ key.replaceAll("_", " ") }}</small><strong>{{ value }}</strong></span>
              </div>
              <article class="chapter-content">{{ currentRevision.content }}</article>
            </template>
            <div v-else class="reader-empty"><span>稿</span><h2>选择一章开始审核</h2><p>正文内容、质量评分、候选事实与接受动作会在这里显示。</p></div>
          </section>

          <aside class="fact-panel panel">
            <template v-if="currentRevision">
              <div class="panel-heading"><div><p class="eyebrow">FACT PROJECTION</p><h2>事实回写</h2></div><b :class="['status-chip', projectionTone(projection?.status)]">{{ projection ? statusLabel(projection.status) : "未触发" }}</b></div>
              <div class="fact-summary"><div><strong>{{ currentRevision.candidate_facts.length }}</strong><span>冻结事实</span></div><div><strong>{{ projection?.completed_count || 0 }}</strong><span>已完成</span></div><div><strong>{{ projection?.failed_count || 0 }}</strong><span>失败</span></div></div>
              <article v-for="fact in currentRevision.candidate_facts" :key="fact.fact_id" class="fact-card">
                <span>{{ fact.fact_type }}</span><strong>{{ fact.evidence }}</strong><p>{{ fact.subject_name || fact.subject_entity_id }} {{ fact.predicate || fact.value }} {{ fact.object_name || fact.object_entity_id || "" }}</p><small>{{ fact.knowledge_scope }} · chapter {{ fact.chapter_number }}</small>
              </article>
              <div v-for="item in projection?.items || []" :key="item.projection_id" class="sink-card">
                <div><strong>{{ item.fact_id }}</strong><small>attempt {{ item.attempts }}</small></div>
                <ul><li :class="{ done: item.memory_projected }">Memory</li><li :class="{ done: item.vector_projected }">Vector</li><li :class="{ done: item.graph_projected }">Graph</li></ul>
                <p v-if="item.last_error">{{ item.last_error }}</p>
              </div>
              <button v-if="projection && projection.status !== 'completed'" type="button" class="wide-button" :disabled="actionBusy !== ''" @click="retryProjection">重试未完成投影</button>
            </template>
            <p v-else class="panel-empty">选择正文修订后查看候选事实与三存储 checkpoint。</p>
          </aside>
        </section>
      </template>
    </main>

    <transition name="toast">
      <div v-if="notice.message" :class="['toast', notice.tone]">{{ notice.message }}</div>
    </transition>

    <AutoPlanningWizard
      v-if="selectedNovelId"
      :open="autoPlanningOpen"
      :novel-id="selectedNovelId"
      :workspace="workspace"
      :provider="workflowForm.provider"
      :model="workflowForm.model"
      @close="autoPlanningOpen = false"
      @notice="relayNotice"
      @refresh="loadWorkspace"
      @complete="completeAutoPlanning"
    />

    <div v-if="quickCreateOpen" class="modal-backdrop" @click.self="closeQuickCreate">
      <form class="modal-card quick-create-modal" novalidate @submit.prevent="quickCreateCandidate ? acceptQuickOutline() : quickCreateBibleCandidate ? acceptQuickStoryBible() : quickCreateBibleAccepted ? generateQuickNovelPlan() : generateQuickOutline()">
        <p class="eyebrow">QUICK AUTHORING</p>
        <h2>{{ quickCreateCandidate ? "确认小说大纲" : quickCreateBibleCandidate ? "确认故事圣经" : quickCreateBibleAccepted ? "生成小说大纲" : "从主题开始创作" }}</h2>
        <p v-if="!quickCreateBibleCandidate && !quickCreateCandidate && !quickCreateBibleAccepted">只需故事设想和目标字数；其余字段均可选。系统保存 Book Brief 并建立可恢复的 Blueprint Run，再统一生成和审核 Story Bible 与 Novel Plan。</p>
        <template v-if="!quickCreateBibleCandidate && !quickCreateCandidate && !quickCreateBibleAccepted">
          <label>创作者 ID <input v-model="userId" maxlength="128" placeholder="例如：author-chen" /></label>
          <label>故事设想 <textarea v-model="quickCreateForm.theme" rows="3" maxlength="8000" placeholder="例如：一名灯塔工程师发现城市调度系统正在篡改事故记录。"></textarea></label>
          <label>小说特色（可选）<textarea v-model="quickCreateForm.features" rows="3" maxlength="4000" placeholder="每行一项，例如：近未来悬疑、海港、证据与责任、合理反转"></textarea></label>
          <div class="modal-grid">
            <label>项目名称（可选）<input v-model="quickCreateForm.title" maxlength="256" placeholder="留空则根据主题生成" /></label>
            <label>类型（可选）<input v-model="quickCreateForm.genre" maxlength="128" placeholder="悬疑 / 科幻" /></label>
            <label>文风（可选）<input v-model="quickCreateForm.tone" maxlength="512" placeholder="冷峻、克制、节奏渐紧" /></label>
            <label>目标读者（可选）<input v-model="quickCreateForm.audience" maxlength="1000" placeholder="成年悬疑读者 / 青少年" /></label>
            <label>叙事视角（可选）<input v-model="quickCreateForm.povStrategy" maxlength="2000" placeholder="第三人称限知，双 POV 交替" /></label>
            <label>目标字数<input v-model.number="quickCreateForm.targetWordCount" type="number" min="1000" max="10000000" /></label>
            <label>单章目标字数（可选）<input v-model.number="quickCreateForm.chapterTargetWordCount" type="number" min="0" max="100000" /></label>
            <label class="modal-wide">结局方向 / 约束（可选）<textarea v-model="quickCreateForm.endingConstraint" rows="2" maxlength="4000" placeholder="例如：苦尽甘来但不复活已牺牲角色；主谜题必须闭环。"></textarea></label>
          </div>
          <div v-if="quickCreateBusy === 'generate'" class="generation-progress" role="status"><strong>{{ quickCreateStage }}</strong><span>已等待 {{ quickCreateElapsed }} 秒</span></div>
          <p v-if="quickCreateError" class="inline-error" role="alert">{{ quickCreateError }}</p>
          <div class="modal-actions"><button type="button" class="quiet-button" :disabled="quickCreateBusy !== ''" @click="closeQuickCreate">取消</button><button type="submit" class="primary-button" :disabled="quickCreateBusy !== ''">{{ quickCreateBusy === 'generate' ? '建立中…' : '建立完整大纲任务' }}</button></div>
          <small v-if="quickCreateBusy === 'generate'" class="button-help">正在保存 Book Brief 和候选任务，请勿重复提交。</small>
        </template>
        <template v-else-if="quickCreateBibleCandidate">
          <p class="planner-help">候选来自当前选定的 {{ quickCreateBibleCandidate.model }}。你可以直接编辑 JSON，再确认故事圣经。</p>
          <label class="editor-field candidate-json">故事圣经候选 JSON<textarea v-model="quickCreateBibleCandidateText" rows="22" spellcheck="false"></textarea></label>
          <p v-if="quickCreateError" class="inline-error" role="alert">{{ quickCreateError }}</p>
          <div class="modal-actions"><button type="button" class="quiet-button" @click="quickCreateBibleCandidate = null; quickCreateBibleCandidateText = ''; quickCreateError = ''">返回修改输入</button><button type="submit" class="primary-button" :disabled="quickCreateBusy !== ''">{{ quickCreateBusy === 'accept-bible' ? '确认中…' : '确认故事圣经并生成大纲' }}</button></div>
        </template>
        <template v-else-if="!quickCreateCandidate">
          <p class="planner-help">故事圣经已经人工确认。现在根据确认后的设定生成 Novel Plan 候选；候选确认前仍不会保存。</p>
          <div v-if="quickCreateBusy === 'generate'" class="generation-progress" role="status"><strong>{{ quickCreateStage }}</strong><span>已等待 {{ quickCreateElapsed }} 秒</span></div>
          <p v-if="quickCreateError" class="inline-error" role="alert">{{ quickCreateError }}</p>
          <div class="modal-actions"><button v-if="quickCreateBusy === 'generate'" type="button" class="quiet-button" @click="cancelQuickOutline">取消生成</button><button v-else type="button" class="quiet-button" @click="closeQuickCreate">稍后继续</button><button type="submit" class="primary-button" :disabled="quickCreateBusy !== ''">{{ quickCreateBusy === 'generate' ? '生成中…' : '生成 Novel Plan 候选' }}</button></div>
        </template>
        <template v-else>
          <p class="planner-help">候选来自当前选定的 {{ quickCreateCandidate.model }}。你可以直接编辑 JSON，再确认保存。</p>
          <label class="editor-field candidate-json">Novel Plan 候选 JSON<textarea v-model="quickCreateCandidateText" rows="22" spellcheck="false"></textarea></label>
          <p v-if="quickCreateError" class="inline-error" role="alert">{{ quickCreateError }}</p>
          <div class="modal-actions"><button type="button" class="quiet-button" @click="quickCreateCandidate = null; quickCreateCandidateText = ''; quickCreateError = ''">重新生成大纲</button><button type="submit" class="primary-button" :disabled="quickCreateBusy !== ''">{{ quickCreateBusy === 'accept' ? '确认中…' : '确认大纲并进入规划' }}</button></div>
        </template>
      </form>
    </div>

    <div v-if="providerConfigOpen" class="modal-backdrop" @click.self="providerConfigOpen = false">
      <form class="modal-card provider-modal" @submit.prevent="testProviderConnection">
        <p class="eyebrow">MODEL CONNECTION</p>
        <h2>DeepSeek 接口测试</h2>
        <p>本次测试只在请求期间使用密钥，不会写入项目数据库、日志或导出文件。</p>
        <div class="modal-grid">
          <label>协议<select v-model="providerTestForm.protocol"><option value="openai_compatible">DeepSeek / OpenAI 兼容</option></select></label>
          <label>模型<input v-model="providerTestForm.model" required maxlength="256" placeholder="deepseek-v4.1-flash" /></label>
        </div>
        <label>Base URL<input v-model="providerTestForm.base_url" required maxlength="2048" placeholder="https://api.deepseek.com" /></label>
        <label>API Key<input v-model="providerTestForm.api_key" type="password" autocomplete="off" maxlength="4096" /></label>
        <label>超时（毫秒）<input v-model.number="providerTestForm.timeout_ms" type="number" min="500" max="30000" /></label>
        <div v-if="providerTestResult" :class="['provider-test-result', providerTestResult.ok ? 'success' : 'danger']">
          <strong>{{ providerTestResult.ok ? '连接成功' : '连接失败' }}</strong>
          <span v-if="providerTestResult.latency_ms">{{ Math.round(providerTestResult.latency_ms) }} ms</span>
          <small>{{ providerTestResult.ok ? `${providerTestResult.model} · ${providerTestResult.message}` : providerTestResult.error }}</small>
        </div>
        <div class="modal-actions"><button type="button" class="quiet-button" @click="providerConfigOpen = false">关闭</button><button type="submit" class="primary-button" :disabled="providerTestBusy">{{ providerTestBusy ? '测试中…' : '测试接口' }}</button></div>
      </form>
    </div>

    <div v-if="createOpen" class="modal-backdrop" @click.self="createOpen = false">
      <form class="modal-card" @submit.prevent="createProject">
        <p class="eyebrow">NEW STORY</p><h2>建立创作项目</h2><p>项目创建后会自动获得 Story Bible 与 Novel Plan 初始 revision。</p>
        <label>项目名称<input v-model="createForm.title" required maxlength="256" placeholder="例如：潮汐档案" /></label>
        <label>作品类型<input v-model="createForm.genre" maxlength="128" placeholder="悬疑 / 奇幻 / 科幻" /></label>
        <label>故事前提<textarea v-model="createForm.premise" rows="5" maxlength="8000" placeholder="一句话描述主角、冲突与代价。"></textarea></label>
        <div class="modal-actions"><button type="button" class="quiet-button" @click="createOpen = false">取消</button><button type="submit" class="primary-button" :disabled="createSubmitting">{{ createSubmitting ? "建立中…" : "建立项目" }}</button></div>
      </form>
    </div>

    <div v-if="workflowOpen" class="modal-backdrop" @click.self="workflowOpen = false">
      <form class="modal-card workflow-modal" @submit.prevent="enqueueChapterWorkflow">
        <p class="eyebrow">CHAPTER WORKFLOW</p><h2>创建单章写作任务</h2><p>任务绑定当前 fresh Chapter Plan revision，并进入持久化异步队列。</p>
        <label>章节规划
          <select v-model="workflowForm.chapter_plan_id" required>
            <option value="" disabled>选择 fresh Chapter Plan</option>
            <option v-for="plan in workspace.chapterPlans" :key="plan.chapter_plan_id" :value="plan.chapter_plan_id" :disabled="plan.is_stale">CH {{ plan.chapter_number }} · {{ plan.title }} · r{{ plan.revision }}{{ plan.is_stale ? '（过期）' : '' }}</option>
          </select>
        </label>
        <label>写作指令<textarea v-model="workflowForm.instruction" rows="5" required maxlength="8000"></textarea></label>
        <div class="modal-grid">
          <label>小说生成 Provider
            <input value="DeepSeek（固定）" readonly aria-label="小说生成 Provider" />
          </label>
          <label>Model
            <select v-if="selectedProvider?.supported_models?.length" v-model="workflowForm.model" required>
              <option v-for="model in selectedProvider.supported_models" :key="model" :value="model">{{ model }}</option>
            </select>
            <input v-else value="由服务端配置的 DeepSeek 默认模型决定" readonly aria-label="DeepSeek 模型" />
          </label>
          <label>最低总分<input v-model.number="workflowForm.minimum_overall_score" type="number" min="0" max="100" /></label>
          <label>最大修订轮数<input v-model.number="workflowForm.max_revision_rounds" type="number" min="0" max="5" /></label>
          <label>评审模式
            <select v-model="workflowForm.critic_mode">
              <option value="deterministic">确定性评审</option>
              <option value="hybrid">专项模型委员会</option>
            </select>
          </label>
          <label v-if="workflowForm.critic_mode === 'hybrid'">委员会 token 预算<input v-model.number="workflowForm.critic_budget_tokens" type="number" min="0" max="1000000" /></label>
          <label v-if="workflowForm.critic_mode === 'hybrid'">输入单价 / 1k<input v-model.number="workflowForm.critic_input_cost_per_1k" type="number" min="0" step="0.0001" /></label>
          <label v-if="workflowForm.critic_mode === 'hybrid'">输出单价 / 1k<input v-model.number="workflowForm.critic_output_cost_per_1k" type="number" min="0" step="0.0001" /></label>
          <label v-if="workflowForm.critic_mode === 'hybrid'">计价币种<input v-model="workflowForm.critic_cost_currency" maxlength="16" /></label>
          <label v-if="workflowForm.critic_mode === 'hybrid'">委员会路由<select v-model="workflowForm.critic_routing"><option value="configured">固定委员会</option><option value="importance">按章节重要度</option></select></label>
          <label>队列优先级<input v-model.number="workflowForm.priority" type="number" min="-100" max="100" /></label>
          <label class="check-field"><input v-model="workflowForm.auto_rewrite" type="checkbox" /> 自动 Rewrite</label>
        </div>
        <p v-if="workflowForm.critic_mode === 'hybrid'" class="field-note">专项委员会会并发调用七个独立评审模型；预算填 0 表示不限制。任一评审超时、输出无证据或预算不足时，任务会暂停为“需要人工评审”。</p>
        <div class="modal-actions"><button type="button" class="quiet-button" @click="workflowOpen = false">取消</button><button type="submit" class="primary-button" :disabled="actionBusy !== ''">{{ actionBusy === 'enqueue-workflow' ? '提交中…' : '进入异步队列' }}</button></div>
      </form>
    </div>
  </div>
</template>
