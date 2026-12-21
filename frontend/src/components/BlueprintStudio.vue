<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from "vue";

import { ApiError, api } from "../lib/api.js";
import {
  blueprintAcceptPayload,
  blueprintArcBatchPayload,
  blueprintCandidateRestorePayload,
  blueprintCandidateUpdatePayload,
  blueprintCriticAdvisoryPayload,
  blueprintChapterBatchPayload,
  blueprintControlPayload,
  blueprintCreatePayload,
  blueprintFullBookAcceptPayload,
  blueprintFullBookCompilationPayload,
  blueprintPlanningCandidateUpdatePayload,
  blueprintOptionalProposals,
  blueprintStages,
  blueprintStatusLabel,
  blueprintStatusTone,
  blueprintSemanticAdvisoryPayload,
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
  needsBlueprintCoverageRevalidation,
  narrativeRhythmLabel,
  semanticAdvisoryStatusLabel,
  storyStageLabel,
} from "../lib/blueprints.js";

const props = defineProps({
  novelId: { type: String, required: true },
  userId: { type: String, required: true },
  provider: { type: String, default: "deepseek" },
  model: { type: String, default: "" },
});
const emit = defineEmits(["notice", "accepted"]);

const runs = ref([]);
const selectedRunId = ref("");
const loading = ref(false);
const busy = ref("");
const error = ref("");
const instruction = ref("");
const confirmUnresolved = ref(false);
const editing = ref(false);
const draftStoryBible = ref(null);
const draftNovelPlan = ref(null);
const editSummary = ref("");
const candidateRevisions = ref([]);
const selectedCandidateRevisionNumber = ref(0);
const candidateDiff = ref(null);
const acceptanceImpact = ref(null);
const semanticAdvisory = ref(null);
const criticAdvisory = ref(null);
const fullBookCompilation = ref(null);
const arcCandidates = ref([]);
const chapterCandidates = ref([]);
const fullBookValidation = ref(null);
const planningReview = ref(null);
const planningHistory = ref([]);
const planningDiff = ref(null);
const planningSelectedRevision = ref(0);
const planningCandidateText = ref("");
const planningEditSummary = ref("");
const historyLoading = ref(false);
let pollTimer = null;

const selectedRun = computed(() =>
  runs.value.find((item) => item.run_id === selectedRunId.value),
);
const stages = computed(() => blueprintStages(selectedRun.value));
const coverage = computed(() => selectedRun.value?.coverage || null);
const storyBible = computed(
  () =>
    selectedRun.value?.candidate?.story_bible ||
    selectedRun.value?.story_bible_result?.candidate ||
    null,
);
const optionalProposals = computed(() =>
  blueprintOptionalProposals(selectedRun.value),
);
const novelPlan = computed(
  () =>
    selectedRun.value?.candidate?.novel_plan ||
    selectedRun.value?.novel_plan_result?.candidate ||
    null,
);
const canResume = computed(() => canResumeBlueprint(selectedRun.value));
const canAccept = computed(() => canAcceptBlueprint(selectedRun.value));
const canCancel = computed(() => canCancelBlueprint(selectedRun.value));
const canEdit = computed(() => canEditBlueprint(selectedRun.value));
const canRevalidate = computed(() =>
  canRevalidateBlueprint(selectedRun.value),
);
const needsCoverageRevalidation = computed(() =>
  needsBlueprintCoverageRevalidation(selectedRun.value),
);
const unresolvedCount = computed(
  () => Number(coverage.value?.unresolved_count || 0),
);
const canRunSemanticAdvisory = computed(
  () =>
    canRevalidate.value &&
    !needsCoverageRevalidation.value &&
    unresolvedCount.value > 0,
);
const canRunCriticAdvisory = computed(
  () =>
    selectedRun.value?.status === "ready" &&
    !selectedRun.value?.is_stale &&
    !selectedRun.value?.authoritative_persisted &&
    Boolean(selectedRun.value?.candidate && coverage.value) &&
    !needsCoverageRevalidation.value,
);
const canCompileFullBook = computed(
  () =>
    selectedRun.value?.status === "ready" &&
    !selectedRun.value?.is_stale &&
    !selectedRun.value?.authoritative_persisted &&
    Boolean(selectedRun.value?.novel_plan_result),
);
const fullBookCompilationArtifact = computed(
  () => selectedRun.value?.full_book_compilation_artifact || null,
);
const canAcceptFoundationOnly = computed(
  () => canAccept.value && !fullBookCompilationArtifact.value,
);
const displayedFullBookCompilation = computed(
  () =>
    fullBookCompilation.value ||
    fullBookCompilationArtifact.value?.compilation ||
    null,
);
const arcReadyCount = computed(
  () => arcCandidates.value.filter((item) => item.status === "ready").length,
);
const arcFailedCount = computed(
  () => arcCandidates.value.filter((item) => item.status === "failed").length,
);
const arcRemainingCount = computed(() =>
  Math.max(
    Number(displayedFullBookCompilation.value?.arc_count || 0) -
      arcReadyCount.value,
    0,
  ),
);
const canGenerateArcBatch = computed(
  () =>
    canCompileFullBook.value &&
    Boolean(fullBookCompilationArtifact.value) &&
    !fullBookCompilationArtifact.value?.is_stale &&
    Boolean(displayedFullBookCompilation.value?.global_director) &&
    (arcRemainingCount.value > 0 || arcFailedCount.value > 0),
);
const chapterReadyCount = computed(
  () =>
    chapterCandidates.value.filter((item) => item.status === "ready").length,
);
const chapterFailedCount = computed(
  () =>
    chapterCandidates.value.filter((item) => item.status === "failed").length,
);
const chapterRemainingCount = computed(() =>
  Math.max(
    Number(displayedFullBookCompilation.value?.chapter_count || 0) -
      chapterReadyCount.value,
    0,
  ),
);
const canGenerateChapterBatch = computed(
  () =>
    canCompileFullBook.value &&
    Boolean(fullBookCompilationArtifact.value) &&
    !fullBookCompilationArtifact.value?.is_stale &&
    arcReadyCount.value > 0 &&
    (chapterRemainingCount.value > 0 || chapterFailedCount.value > 0),
);
const canAcceptFullBook = computed(
  () =>
    Boolean(selectedRun.value) &&
    optionalProposals.value.length === 0 &&
    !selectedRun.value.is_stale &&
    !selectedRun.value.full_book_acceptance_complete &&
    ["ready", "accepted"].includes(selectedRun.value.status) &&
    Boolean(fullBookCompilationArtifact.value) &&
    !fullBookCompilationArtifact.value.is_stale &&
    Boolean(fullBookValidation.value?.acceptance_allowed),
);
const selectedPlanningRevision = computed(() =>
  planningHistory.value.find(
    (item) =>
      Number(item.candidate_revision) ===
      Number(planningSelectedRevision.value),
  ),
);
const planningLatestRevision = computed(
  () => Number(planningHistory.value[0]?.candidate_revision || 0),
);
const canEditPlanningCandidate = computed(
  () =>
    selectedRun.value?.status === "ready" &&
    !selectedRun.value?.is_stale &&
    !selectedRun.value?.authoritative_persisted &&
    Number(planningSelectedRevision.value) === planningLatestRevision.value &&
    selectedPlanningRevision.value?.status === "ready" &&
    !selectedPlanningRevision.value?.is_stale,
);
const canRestorePlanningCandidate = computed(
  () =>
    selectedRun.value?.status === "ready" &&
    !selectedRun.value?.is_stale &&
    !selectedRun.value?.authoritative_persisted &&
    Number(planningSelectedRevision.value) !== planningLatestRevision.value &&
    selectedPlanningRevision.value?.status === "ready" &&
    !selectedPlanningRevision.value?.is_stale,
);
const selectedCandidateRevision = computed(() =>
  candidateRevisions.value.find(
    (item) =>
      Number(item.candidate_revision) ===
      Number(selectedCandidateRevisionNumber.value),
  ),
);
const canRestoreRevision = computed(() =>
  canRestoreBlueprintRevision(
    selectedRun.value,
    selectedCandidateRevision.value,
  ),
);
const semanticAdvisoryByRequirement = computed(() =>
  Object.fromEntries(
    (semanticAdvisory.value?.items || []).map((item) => [
      item.requirement_id,
      item,
    ]),
  ),
);

function announce(message, tone = "info") {
  emit("notice", { message, tone });
}

function explainError(caught) {
  error.value =
    caught instanceof ApiError
      ? caught.message
      : caught?.message || "Blueprint 操作失败";
  announce(error.value, caught?.status >= 500 ? "danger" : "warning");
}

function formatDate(value) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? value
    : date.toLocaleString("zh-CN", { hour12: false });
}

function replaceRun(run) {
  const index = runs.value.findIndex((item) => item.run_id === run.run_id);
  const previousCandidateRevision =
    index >= 0 ? Number(runs.value[index].candidate_revision || 0) : 0;
  if (
    previousCandidateRevision !== Number(run.candidate_revision || 0)
  ) {
    semanticAdvisory.value = null;
    fullBookCompilation.value = null;
  }
  if (index >= 0) runs.value.splice(index, 1, run);
  else runs.value.unshift(run);
  selectedRunId.value = run.run_id;
}

function cloneCandidate(value) {
  return value ? JSON.parse(JSON.stringify(value)) : null;
}

function formatDiffValue(value) {
  if (value === undefined || value === null) return "—";
  const rendered =
    typeof value === "string" ? value : JSON.stringify(value);
  return rendered.length > 180 ? `${rendered.slice(0, 177)}…` : rendered;
}

function listText(values) {
  return Array.isArray(values) ? values.join("\n") : "";
}

function updateStringList(target, key, value) {
  target[key] = String(value || "")
    .split(/\r?\n/)
    .map((item) => item.trim())
    .filter(Boolean);
}

function localCandidateId(prefix) {
  return `${prefix}-${Date.now()}-${Math.random().toString(16).slice(2, 8)}`;
}

function beginEdit() {
  if (!canEdit.value) return;
  draftStoryBible.value = cloneCandidate(storyBible.value);
  draftNovelPlan.value = cloneCandidate(novelPlan.value);
  editSummary.value = "";
  error.value = "";
  editing.value = true;
}

function discardEdit() {
  editing.value = false;
  draftStoryBible.value = null;
  draftNovelPlan.value = null;
  editSummary.value = "";
}

function addCharacter() {
  draftStoryBible.value.characters.push({
    canonical_name: "",
    role: "",
    description: "",
    goal: "",
    fear: "",
    secret: "",
  });
}

function addLocation() {
  draftStoryBible.value.locations.push({
    name: "",
    description: "",
    narrative_function: "",
  });
}

function addRule() {
  draftStoryBible.value.rules.push({
    name: "",
    description: "",
    constraint: "",
    consequence: "",
  });
}

function addPlotBeat() {
  draftNovelPlan.value.main_plot.push({
    beat_id: localCandidateId("beat"),
    order: draftNovelPlan.value.main_plot.length + 1,
    title: "",
    summary: "",
    purpose: "",
    character_ids: [],
  });
}

function addCharacterArc() {
  draftNovelPlan.value.character_arcs.push({
    character_id: localCandidateId("candidate-character"),
    character_name: "",
    start_state: "",
    desire: "",
    need: "",
    end_state: "",
  });
}

function addVolume() {
  draftNovelPlan.value.volume_plans.push({
    volume_number: draftNovelPlan.value.volume_plans.length + 1,
    title: "",
    purpose: "",
    core_conflict: "",
    climax: "",
    target_word_count: 0,
  });
}

async function saveCandidate() {
  const run = selectedRun.value;
  if (busy.value || !run || !editing.value) return;
  const originalStory = storyBible.value;
  const originalPlan = novelPlan.value;
  const storyChanged =
    JSON.stringify(draftStoryBible.value) !== JSON.stringify(originalStory);
  const planChanged =
    JSON.stringify(draftNovelPlan.value) !== JSON.stringify(originalPlan);
  if (!storyChanged && !planChanged) {
    error.value = "候选内容没有变化，无需保存。";
    return;
  }
  busy.value = "save-candidate";
  error.value = "";
  try {
    const updated = await api.updateBlueprintRunCandidate(
      props.novelId,
      run.run_id,
      blueprintCandidateUpdatePayload(run, props.userId, {
        storyBible: storyChanged ? draftStoryBible.value : undefined,
        novelPlan: planChanged ? draftNovelPlan.value : undefined,
        editSummary: editSummary.value,
      }),
    );
    replaceRun(updated);
    await loadCandidateHistory({ preferCurrent: true });
    discardEdit();
    confirmUnresolved.value = false;
    announce("候选修订已保存，结构与作者要求覆盖已重新校验", "success");
  } catch (caught) {
    explainError(caught);
    await loadRuns({ silent: true });
  } finally {
    busy.value = "";
  }
}

async function revalidateCoverage() {
  const run = selectedRun.value;
  if (busy.value || !run || !canRevalidate.value) return;
  busy.value = "revalidate";
  error.value = "";
  try {
    const revalidated = await api.revalidateBlueprintRun(
      props.novelId,
      run.run_id,
      blueprintControlPayload(run, props.userId),
    );
    replaceRun(revalidated);
    await loadCandidateHistory({ preferCurrent: true });
    confirmUnresolved.value = false;
    announce("作者要求已使用当前确定性规则重新校验", "success");
  } catch (caught) {
    explainError(caught);
    await loadRuns({ silent: true });
  } finally {
    busy.value = "";
  }
}

async function runSemanticAdvisory() {
  const run = selectedRun.value;
  if (busy.value || !run || !canRunSemanticAdvisory.value) return;
  busy.value = "semantic-advisory";
  error.value = "";
  try {
    const report = await api.runBlueprintCoverageAdvisory(
      props.novelId,
      run.run_id,
      blueprintSemanticAdvisoryPayload(props.userId),
    );
    semanticAdvisory.value = report;
    announce(
      report.available
        ? "语义辅助证据已生成；确定性硬门状态保持不变"
        : `语义辅助当前不可用：${report.error || "embedding 服务不可用"}`,
      report.available ? "success" : "warning",
    );
  } catch (caught) {
    explainError(caught);
    await loadRuns({ silent: true });
  } finally {
    busy.value = "";
  }
}

async function runCriticAdvisory(scope = "full_book") {
  const run = selectedRun.value;
  if (busy.value || !run || !canRunCriticAdvisory.value) return;
  const novelId = props.novelId;
  const userId = props.userId;
  criticAdvisory.value = null;
  busy.value = "critic-advisory";
  error.value = "";
  try {
    const report = await api.runBlueprintCriticAdvisory(
      novelId,
      run.run_id,
      blueprintCriticAdvisoryPayload(userId, scope),
    );
    if (
      props.novelId !== novelId || props.userId !== userId ||
      selectedRun.value?.run_id !== report.run_id ||
      selectedRun.value?.revision !== report.source_revision
    ) {
      announce("审读期间已切换或更新候选，报告不再展示；请针对当前版本重新运行", "warning");
      return;
    }
    criticAdvisory.value = report;
    announce(
      "DeepSeek Blueprint Critic 审读已完成；这是候选辅助意见，不改变硬门或接受状态",
      "success",
    );
  } catch (caught) {
    explainError(caught);
    await loadRuns({ silent: true });
  } finally {
    busy.value = "";
  }
}

async function compileFullBook() {
  const run = selectedRun.value;
  if (busy.value || !run || !canCompileFullBook.value) return;
  busy.value = "full-book-compilation";
  error.value = "";
  try {
    const saved = await api.saveBlueprintFullBookCompilation(
      props.novelId,
      run.run_id,
      blueprintFullBookCompilationPayload(run, props.userId, {
        preferredArcChapterCount: 8,
        fallbackChapterWordCount: 3000,
        toleranceRatio: 0.05,
      }),
    );
    replaceRun(saved);
    fullBookCompilation.value =
      saved.full_book_compilation_artifact?.compilation || null;
    arcCandidates.value = [];
    chapterCandidates.value = [];
    fullBookValidation.value = null;
    closePlanningReview();
    await loadArcCandidates();
    await loadChapterCandidates();
    await loadFullBookValidation({ silent: true });
    announce(
      `全书预算 c${saved.full_book_compilation_revision} 已保存为不可变候选规格；尚未创建正式规划`,
      "success",
    );
  } catch (caught) {
    explainError(caught);
  } finally {
    busy.value = "";
  }
}

async function loadArcCandidates() {
  const run = selectedRun.value;
  const artifact = run?.full_book_compilation_artifact;
  if (!run || !artifact) {
    arcCandidates.value = [];
    return;
  }
  const requestedRunId = run.run_id;
  const requestedCompilationRevision = artifact.compilation_revision;
  try {
    const items = await api.listBlueprintArcCandidates(
      props.novelId,
      requestedRunId,
      props.userId.trim(),
      { compilationRevision: requestedCompilationRevision },
    );
    if (
      selectedRun.value?.run_id === requestedRunId &&
      Number(
        selectedRun.value?.full_book_compilation_artifact
          ?.compilation_revision,
      ) === Number(requestedCompilationRevision)
    ) {
      arcCandidates.value = items;
    }
  } catch (caught) {
    if (selectedRun.value?.run_id === requestedRunId) explainError(caught);
  }
}

async function generateArcBatch() {
  const run = selectedRun.value;
  if (busy.value || !run || !canGenerateArcBatch.value) return;
  busy.value = "arc-batch";
  error.value = "";
  try {
    const result = await api.generateBlueprintArcCandidateBatch(
      props.novelId,
      run.run_id,
      blueprintArcBatchPayload(run, props.userId, { maxItems: 3 }),
    );
    replaceRun(result.run);
    arcCandidates.value = result.items;
    await loadFullBookValidation({ silent: true });
    announce(
      result.failed_count
        ? `本批完成，当前 ${result.ready_count} 个 Arc 可用、${result.failed_count} 个失败；失败项可原位重试`
        : `本批完成，已生成 ${result.ready_count}/${displayedFullBookCompilation.value?.arc_count || 0} 个 Arc 候选`,
      result.failed_count ? "warning" : "success",
    );
  } catch (caught) {
    explainError(caught);
    await loadRuns({ silent: true });
    await loadArcCandidates();
  } finally {
    busy.value = "";
  }
}

async function loadChapterCandidates() {
  const run = selectedRun.value;
  const artifact = run?.full_book_compilation_artifact;
  if (!run || !artifact) {
    chapterCandidates.value = [];
    return;
  }
  const requestedRunId = run.run_id;
  const requestedCompilationRevision = artifact.compilation_revision;
  try {
    const items = await api.listBlueprintChapterCandidates(
      props.novelId,
      requestedRunId,
      props.userId.trim(),
      { compilationRevision: requestedCompilationRevision },
    );
    if (
      selectedRun.value?.run_id === requestedRunId &&
      Number(
        selectedRun.value?.full_book_compilation_artifact
          ?.compilation_revision,
      ) === Number(requestedCompilationRevision)
    ) {
      chapterCandidates.value = items;
    }
  } catch (caught) {
    if (selectedRun.value?.run_id === requestedRunId) explainError(caught);
  }
}

async function generateChapterBatch() {
  const run = selectedRun.value;
  if (busy.value || !run || !canGenerateChapterBatch.value) return;
  busy.value = "chapter-batch";
  error.value = "";
  try {
    const result = await api.generateBlueprintChapterCandidateBatch(
      props.novelId,
      run.run_id,
      blueprintChapterBatchPayload(run, props.userId, { maxItems: 5 }),
    );
    replaceRun(result.run);
    chapterCandidates.value = result.items;
    await loadFullBookValidation({ silent: true });
    announce(
      result.failed_count
        ? `本批完成，当前 ${result.ready_count} 章可用、${result.failed_count} 章失败；失败章可原位重试`
        : `本批完成，已生成 ${result.ready_count}/${displayedFullBookCompilation.value?.chapter_count || 0} 个 Chapter Plan 候选`,
      result.failed_count ? "warning" : "success",
    );
  } catch (caught) {
    explainError(caught);
    await loadRuns({ silent: true });
    await loadChapterCandidates();
  } finally {
    busy.value = "";
  }
}

async function loadFullBookValidation({ silent = false } = {}) {
  const run = selectedRun.value;
  if (!run?.full_book_compilation_artifact) {
    fullBookValidation.value = null;
    return;
  }
  const requestedRunId = run.run_id;
  try {
    const report = await api.validateBlueprintFullBook(
      props.novelId,
      requestedRunId,
      props.userId.trim(),
    );
    if (selectedRun.value?.run_id === requestedRunId) {
      fullBookValidation.value = report;
    }
  } catch (caught) {
    if (!silent && selectedRun.value?.run_id === requestedRunId) {
      explainError(caught);
    }
  }
}

function closePlanningReview() {
  planningReview.value = null;
  planningHistory.value = [];
  planningDiff.value = null;
  planningSelectedRevision.value = 0;
  planningCandidateText.value = "";
  planningEditSummary.value = "";
}

async function openPlanningReview(target, item) {
  if (busy.value || !item) return;
  busy.value = "planning-history";
  error.value = "";
  planningReview.value = { target, item };
  planningDiff.value = null;
  planningEditSummary.value = "";
  try {
    const compilationRevision = item.compilation_revision;
    const history =
      target === "story_arc"
        ? await api.listBlueprintArcCandidateHistory(
            props.novelId,
            item.run_id,
            item.volume_number,
            item.arc_number,
            props.userId.trim(),
            { compilationRevision },
          )
        : await api.listBlueprintChapterCandidateHistory(
            props.novelId,
            item.run_id,
            item.chapter_number,
            props.userId.trim(),
            { compilationRevision },
          );
    planningHistory.value = history;
    const selected = history[0] || item;
    planningSelectedRevision.value = Number(selected.candidate_revision);
    planningCandidateText.value = selected.result
      ? JSON.stringify(selected.result.candidate, null, 2)
      : "";
    planningReview.value = { target, item: selected };
  } catch (caught) {
    explainError(caught);
  } finally {
    busy.value = "";
  }
}

async function choosePlanningRevision(candidateRevision) {
  const review = planningReview.value;
  const selected = planningHistory.value.find(
    (item) => Number(item.candidate_revision) === Number(candidateRevision),
  );
  if (!review || !selected || busy.value) return;
  planningSelectedRevision.value = Number(candidateRevision);
  planningCandidateText.value = selected.result
    ? JSON.stringify(selected.result.candidate, null, 2)
    : "";
  planningDiff.value = null;
  if (Number(candidateRevision) === planningLatestRevision.value) return;
  busy.value = "planning-diff";
  try {
    const options = {
      compilationRevision: selected.compilation_revision,
      fromCandidateRevision: selected.candidate_revision,
      toCandidateRevision: planningLatestRevision.value,
      maxChanges: 500,
    };
    planningDiff.value =
      review.target === "story_arc"
        ? await api.diffBlueprintArcCandidateRevisions(
            props.novelId,
            selected.run_id,
            selected.volume_number,
            selected.arc_number,
            props.userId.trim(),
            options,
          )
        : await api.diffBlueprintChapterCandidateRevisions(
            props.novelId,
            selected.run_id,
            selected.chapter_number,
            props.userId.trim(),
            options,
          );
  } catch (caught) {
    explainError(caught);
  } finally {
    busy.value = "";
  }
}

async function refreshPlanningReview(target, coordinate) {
  await loadArcCandidates();
  await loadChapterCandidates();
  await loadFullBookValidation({ silent: true });
  const item =
    target === "story_arc"
      ? arcCandidates.value.find(
          (candidate) =>
            candidate.volume_number === coordinate.volume_number &&
            candidate.arc_number === coordinate.arc_number,
        )
      : chapterCandidates.value.find(
          (candidate) =>
            candidate.chapter_number === coordinate.chapter_number,
        );
  if (item) await openPlanningReview(target, item);
  else closePlanningReview();
}

async function savePlanningCandidate() {
  const run = selectedRun.value;
  const review = planningReview.value;
  const current = planningHistory.value[0];
  if (busy.value || !run || !review || !current || !canEditPlanningCandidate.value) return;
  let candidate;
  try {
    candidate = JSON.parse(planningCandidateText.value);
  } catch (caught) {
    error.value = `候选 JSON 无法解析：${caught.message}`;
    return;
  }
  busy.value = "planning-save";
  error.value = "";
  const coordinate = { ...current };
  try {
    const payload = blueprintPlanningCandidateUpdatePayload(
      run,
      props.userId,
      candidate,
      planningEditSummary.value,
    );
    const result =
      review.target === "story_arc"
        ? await api.updateBlueprintArcCandidate(
            props.novelId,
            run.run_id,
            current.volume_number,
            current.arc_number,
            current.compilation_revision,
            payload,
          )
        : await api.updateBlueprintChapterCandidate(
            props.novelId,
            run.run_id,
            current.chapter_number,
            current.compilation_revision,
            payload,
          );
    replaceRun(result.run);
    confirmUnresolved.value = false;
    announce(
      review.target === "story_arc" && result.invalidated_chapter_count
        ? `Story Arc 新修订已保存；${result.invalidated_chapter_count} 章因绑定旧 Arc 修订而需要重生成`
        : "规划候选新修订已保存，旧版本仍完整保留",
      review.target === "story_arc" && result.invalidated_chapter_count
        ? "warning"
        : "success",
    );
  } catch (caught) {
    explainError(caught);
    await loadRuns({ silent: true });
    return;
  } finally {
    busy.value = "";
  }
  await refreshPlanningReview(review.target, coordinate);
}

async function restorePlanningRevision() {
  const run = selectedRun.value;
  const review = planningReview.value;
  const selected = selectedPlanningRevision.value;
  if (busy.value || !run || !review || !selected || !canRestorePlanningCandidate.value) return;
  busy.value = "planning-restore";
  error.value = "";
  const coordinate = { ...selected };
  try {
    const payload = blueprintCandidateRestorePayload(
      run,
      props.userId,
      planningEditSummary.value || `恢复规划候选 r${selected.candidate_revision}`,
    );
    const result =
      review.target === "story_arc"
        ? await api.restoreBlueprintArcCandidateRevision(
            props.novelId,
            run.run_id,
            selected.volume_number,
            selected.arc_number,
            selected.candidate_revision,
            selected.compilation_revision,
            payload,
          )
        : await api.restoreBlueprintChapterCandidateRevision(
            props.novelId,
            run.run_id,
            selected.chapter_number,
            selected.candidate_revision,
            selected.compilation_revision,
            payload,
          );
    replaceRun(result.run);
    confirmUnresolved.value = false;
    announce(
      review.target === "story_arc" && result.invalidated_chapter_count
        ? `Story Arc 旧版已恢复为新修订；${result.invalidated_chapter_count} 章需要重生成`
        : "旧版已恢复为新的当前修订",
      review.target === "story_arc" && result.invalidated_chapter_count
        ? "warning"
        : "success",
    );
  } catch (caught) {
    explainError(caught);
    await loadRuns({ silent: true });
    return;
  } finally {
    busy.value = "";
  }
  await refreshPlanningReview(review.target, coordinate);
}

async function loadCandidateHistory({ preferCurrent = false } = {}) {
  const run = selectedRun.value;
  if (!run || !run.candidate_revision) {
    candidateRevisions.value = [];
    selectedCandidateRevisionNumber.value = 0;
    candidateDiff.value = null;
    acceptanceImpact.value = null;
    return;
  }
  const requestedRunId = run.run_id;
  historyLoading.value = true;
  try {
    const [result, impact] = await Promise.all([
      api.listBlueprintCandidateRevisions(
        props.novelId,
        requestedRunId,
        props.userId.trim(),
        { limit: 100 },
      ),
      api.getBlueprintAcceptanceImpact(
        props.novelId,
        requestedRunId,
        props.userId.trim(),
      ),
    ]);
    if (selectedRun.value?.run_id !== requestedRunId) return;
    candidateRevisions.value = result;
    acceptanceImpact.value = impact;
    const selectedStillExists = result.some(
      (item) =>
        Number(item.candidate_revision) ===
        Number(selectedCandidateRevisionNumber.value),
    );
    if (preferCurrent || !selectedStillExists) {
      selectedCandidateRevisionNumber.value = Number(
        selectedRun.value?.candidate_revision || result[0]?.candidate_revision || 0,
      );
      candidateDiff.value = null;
    }
  } catch (caught) {
    if (selectedRun.value?.run_id === requestedRunId) explainError(caught);
  } finally {
    if (selectedRun.value?.run_id === requestedRunId) {
      historyLoading.value = false;
    }
  }
}

async function chooseCandidateRevision(candidateRevision) {
  const run = selectedRun.value;
  if (!run || busy.value) return;
  selectedCandidateRevisionNumber.value = Number(candidateRevision);
  candidateDiff.value = null;
  if (Number(candidateRevision) === Number(run.candidate_revision)) return;
  busy.value = "candidate-diff";
  error.value = "";
  try {
    candidateDiff.value = await api.diffBlueprintCandidateRevisions(
      props.novelId,
      run.run_id,
      props.userId.trim(),
      Number(candidateRevision),
      Number(run.candidate_revision),
      { maxChanges: 500 },
    );
  } catch (caught) {
    explainError(caught);
  } finally {
    busy.value = "";
  }
}

async function restoreCandidateRevision() {
  const run = selectedRun.value;
  const revision = selectedCandidateRevision.value;
  if (busy.value || !canRestoreRevision.value || !run || !revision) return;
  busy.value = "candidate-restore";
  error.value = "";
  try {
    const restored = await api.restoreBlueprintCandidateRevision(
      props.novelId,
      run.run_id,
      revision.candidate_revision,
      blueprintCandidateRestorePayload(
        run,
        props.userId,
        `恢复候选 v${revision.candidate_revision}`,
      ),
    );
    replaceRun(restored);
    confirmUnresolved.value = false;
    await loadCandidateHistory({ preferCurrent: true });
    announce(
      restored.status === "pending_novel_plan"
        ? "历史 Story Bible 已恢复为新版本，请重新生成 Novel Plan"
        : "历史候选已恢复为新的当前版本，旧版本仍完整保留",
      "success",
    );
  } catch (caught) {
    explainError(caught);
    await loadRuns({ silent: true });
  } finally {
    busy.value = "";
  }
}

async function loadRuns({ silent = false } = {}) {
  if (!props.novelId || !props.userId.trim()) {
    runs.value = [];
    selectedRunId.value = "";
    return;
  }
  if (!silent) loading.value = true;
  try {
    const result = await api.listBlueprintRuns(
      props.novelId,
      props.userId.trim(),
      { limit: 100 },
    );
    runs.value = result;
    if (!runs.value.some((item) => item.run_id === selectedRunId.value)) {
      selectedRunId.value = runs.value[0]?.run_id || "";
    }
  } catch (caught) {
    if (!silent) explainError(caught);
  } finally {
    if (!silent) loading.value = false;
  }
}

async function selectRun(runId) {
  discardEdit();
  selectedRunId.value = runId;
  error.value = "";
  try {
    const run = await api.getBlueprintRun(
      props.novelId,
      runId,
      props.userId.trim(),
    );
    replaceRun(run);
    await loadCandidateHistory({ preferCurrent: true });
  } catch (caught) {
    explainError(caught);
  }
}

async function createRun() {
  if (busy.value) return;
  if (!props.userId.trim()) {
    error.value = "请先连接创作者 ID。";
    return;
  }
  busy.value = "create";
  error.value = "";
  try {
    const result = await api.createBlueprintRun(
      props.novelId,
      blueprintCreatePayload({
        userId: props.userId,
        instruction: instruction.value,
        provider: props.provider,
        model: props.model,
      }),
    );
    replaceRun(result.run);
    instruction.value = "";
    confirmUnresolved.value = false;
    announce("Blueprint Run 已建立，接受前不会写入正式规划", "success");
  } catch (caught) {
    explainError(caught);
  } finally {
    busy.value = "";
  }
}

async function resumeRun({ all = false } = {}) {
  if (busy.value || !selectedRun.value) return;
  busy.value = all ? "resume-all" : "resume";
  error.value = "";
  try {
    let run = selectedRun.value;
    let remaining = all ? 2 : 1;
    while (remaining > 0 && canResumeBlueprint(run)) {
      run = await api.resumeBlueprintRun(
        props.novelId,
        run.run_id,
        blueprintControlPayload(run, props.userId),
      );
      replaceRun(run);
      remaining -= 1;
    }
    await loadCandidateHistory({ preferCurrent: true });
    announce(
      run.status === "ready"
        ? "完整大纲候选已生成，请进行结构化审核"
        : "Blueprint 阶段已完成，可以继续下一阶段",
      "success",
    );
  } catch (caught) {
    explainError(caught);
    await loadRuns({ silent: true });
  } finally {
    busy.value = "";
  }
}

async function acceptRun() {
  const run = selectedRun.value;
  if (busy.value || !run || !canAcceptBlueprint(run)) return;
  if (unresolvedCount.value && !confirmUnresolved.value) {
    error.value = "仍有未解决要求，请逐项检查并勾选人工确认。";
    return;
  }
  busy.value = "accept";
  error.value = "";
  try {
    const accepted = await api.acceptBlueprintRun(
      props.novelId,
      run.run_id,
      blueprintAcceptPayload(
        run,
        props.userId,
        confirmUnresolved.value,
      ),
    );
    replaceRun(accepted);
    announce("Story Bible 与 Novel Plan 已按 revision 门禁统一接受", "success");
    emit("accepted", accepted);
  } catch (caught) {
    explainError(caught);
    await loadRuns({ silent: true });
  } finally {
    busy.value = "";
  }
}

async function acceptFullBook() {
  const run = selectedRun.value;
  if (busy.value || !run || !canAcceptFullBook.value) return;
  if (
    fullBookValidation.value?.requires_unresolved_confirmation &&
    !confirmUnresolved.value
  ) {
    error.value = "仍有未解决要求，请逐项检查并勾选人工确认。";
    return;
  }
  busy.value = "accept-full-book";
  error.value = "";
  try {
    const accepted = await api.acceptBlueprintFullBook(
      props.novelId,
      run.run_id,
      blueprintFullBookAcceptPayload(
        run,
        props.userId,
        confirmUnresolved.value,
      ),
    );
    replaceRun(accepted.run);
    announce(
      `完整全书蓝图已接受：${accepted.accepted_story_arc_count} 个 Story Arc、${accepted.accepted_chapter_plan_count} 个 Chapter Plan 已正式保存`,
      "success",
    );
    emit("accepted", accepted.run);
  } catch (caught) {
    explainError(caught);
    await loadRuns({ silent: true });
    await loadFullBookValidation({ silent: true });
  } finally {
    busy.value = "";
  }
}

async function cancelRun() {
  const run = selectedRun.value;
  if (busy.value || !run || !canCancelBlueprint(run)) return;
  busy.value = "cancel";
  error.value = "";
  try {
    const cancelled = await api.cancelBlueprintRun(
      props.novelId,
      run.run_id,
      blueprintControlPayload(run, props.userId),
    );
    replaceRun(cancelled);
    announce("Blueprint Run 已取消，正式规划没有变化", "success");
  } catch (caught) {
    explainError(caught);
  } finally {
    busy.value = "";
  }
}

watch(
  () => [props.novelId, props.userId],
  () => {
    selectedRunId.value = "";
    confirmUnresolved.value = false;
    void loadRuns();
  },
  { immediate: true },
);

watch(selectedRunId, () => {
  confirmUnresolved.value = false;
  candidateRevisions.value = [];
  selectedCandidateRevisionNumber.value = 0;
  candidateDiff.value = null;
  acceptanceImpact.value = null;
  semanticAdvisory.value = null;
  criticAdvisory.value = null;
  fullBookCompilation.value = null;
  arcCandidates.value = [];
  chapterCandidates.value = [];
  fullBookValidation.value = null;
  closePlanningReview();
  if (editing.value) discardEdit();
  void loadCandidateHistory({ preferCurrent: true });
  void loadArcCandidates();
  void loadChapterCandidates();
  void loadFullBookValidation({ silent: true });
});

watch(() => selectedRun.value?.revision, () => {
  criticAdvisory.value = null;
});

watch(
  () => [
    selectedRun.value?.candidate_revision,
    selectedRun.value?.full_book_compilation_revision,
  ],
  () => {
    criticAdvisory.value = null;
    void loadArcCandidates();
    void loadChapterCandidates();
    void loadFullBookValidation({ silent: true });
  },
);

onMounted(() => {
  pollTimer = window.setInterval(() => {
    if (
      runs.value.some((run) =>
        String(run.status || "").match(
          /^(generating_|accepting_|building_)/,
        ),
      )
    ) {
      void loadRuns({ silent: true });
    }
  }, 5000);
});

onUnmounted(() => {
  if (pollTimer) window.clearInterval(pollTimer);
});
</script>

<template>
  <section class="blueprint-studio">
    <aside class="blueprint-runs panel">
      <div class="panel-heading blueprint-heading">
        <div>
          <p class="eyebrow">BLUEPRINT RUNS</p>
          <h2>大纲候选</h2>
        </div>
        <button type="button" class="icon-button" title="刷新" @click="loadRuns">↻</button>
      </div>

      <label class="blueprint-instruction">
        本次补充要求
        <textarea
          v-model="instruction"
          rows="4"
          maxlength="16000"
          placeholder="例如：加强关系线，但保持悬疑公平性。"
        ></textarea>
      </label>
      <button
        type="button"
        class="wide-button"
        :disabled="Boolean(busy) || loading"
        @click="createRun"
      >
        {{ busy === "create" ? "建立中…" : "新建 Blueprint Run" }}
      </button>

      <div class="blueprint-run-list">
        <button
          v-for="run in runs"
          :key="run.run_id"
          type="button"
          :class="['blueprint-run-link', { active: selectedRunId === run.run_id }]"
          @click="selectRun(run.run_id)"
        >
          <span :class="['blueprint-dot', blueprintStatusTone(run.status)]"></span>
          <span>
            <strong>{{ blueprintStatusLabel(run.status) }}</strong>
            <small>
              Run r{{ run.revision }} · 候选 v{{ run.candidate_revision || 0 }} ·
              {{ formatDate(run.updated_at) }}
            </small>
          </span>
          <b v-if="run.is_stale">STALE</b>
        </button>
        <p v-if="!runs.length && !loading" class="panel-empty">
          先保存 Book Brief，再建立第一份大纲候选。
        </p>
      </div>
    </aside>

    <main class="blueprint-review panel">
      <div v-if="selectedRun" class="blueprint-review-content">
        <header class="blueprint-title">
          <div>
            <p class="eyebrow">AGGREGATE CANDIDATE</p>
            <h2>{{ blueprintStatusLabel(selectedRun.status) }}</h2>
            <p>
              Project r{{ selectedRun.source_revisions.project_revision }} ·
              Bible r{{ selectedRun.source_revisions.story_bible_revision }} ·
              Plan r{{ selectedRun.source_revisions.novel_plan_revision }} ·
              Candidate v{{ selectedRun.candidate_revision || 0 }}
            </p>
          </div>
          <div class="blueprint-title-actions">
            <button
              v-if="fullBookCompilationArtifact && !editing"
              type="button"
              class="quiet-button"
              :disabled="Boolean(busy)"
              @click="loadFullBookValidation()"
            >校验全书候选</button>
            <button
              v-if="canGenerateChapterBatch && !editing"
              type="button"
              class="quiet-button"
              :disabled="Boolean(busy)"
              @click="generateChapterBatch"
            >{{ busy === "chapter-batch" ? "生成中…" : `生成下一批章节（${chapterReadyCount}/${displayedFullBookCompilation?.chapter_count || 0}）` }}</button>
            <button
              v-if="canGenerateArcBatch && !editing"
              type="button"
              class="quiet-button"
              :disabled="Boolean(busy)"
              @click="generateArcBatch"
            >{{ busy === "arc-batch" ? "生成中…" : `生成下一批 Arc（${arcReadyCount}/${displayedFullBookCompilation?.arc_count || 0}）` }}</button>
            <button
              v-if="canCompileFullBook && !editing"
              type="button"
              class="quiet-button"
              :disabled="Boolean(busy)"
              @click="compileFullBook"
            >{{ busy === "full-book-compilation" ? "编译中…" : (fullBookCompilationArtifact ? "重新编译并保存" : "编译并保存全书预算") }}</button>
            <button
              v-if="canEdit && !editing"
              type="button"
              class="quiet-button"
              :disabled="Boolean(busy)"
              @click="beginEdit"
            >编辑候选</button>
            <span :class="['status-chip', blueprintStatusTone(selectedRun.status)]">
              {{ selectedRun.workspace_persisted ? "工作区已保存" : "未保存" }}
            </span>
          </div>
        </header>

        <div class="blueprint-pipeline">
          <div
            v-for="(stage, index) in stages"
            :key="stage.key"
            :class="['blueprint-stage', stage.state]"
          >
            <span>{{ index + 1 }}</span>
            <div><strong>{{ stage.label }}</strong><small>{{ stage.state }}</small></div>
          </div>
        </div>

        <div v-if="selectedRun.is_stale" class="blueprint-warning">
          来源已变化：{{ selectedRun.stale_reasons.join("、") }}。旧候选仍可查看，但不能继续生成或接受。
        </div>
        <div v-if="needsCoverageRevalidation" class="blueprint-warning">
          这份候选仍使用旧版要求覆盖规则。请先重新校验，再决定是否接受。
        </div>
        <div v-if="selectedRun.error" class="inline-error">{{ selectedRun.error }}</div>
        <div v-if="error" class="inline-error" role="alert">{{ error }}</div>

        <section
          v-if="candidateRevisions.length && !editing"
          class="blueprint-section blueprint-history"
        >
          <div class="blueprint-section-title">
            <div><p class="eyebrow">IMMUTABLE HISTORY</p><h3>候选版本历史</h3></div>
            <span>{{ candidateRevisions.length }} 个快照</span>
          </div>
          <div class="blueprint-revision-strip">
            <button
              v-for="revision in candidateRevisions"
              :key="revision.candidate_revision"
              type="button"
              :class="[
                'blueprint-revision-button',
                {
                  active:
                    Number(selectedCandidateRevisionNumber) ===
                    Number(revision.candidate_revision),
                  current:
                    Number(selectedRun.candidate_revision) ===
                    Number(revision.candidate_revision),
                },
              ]"
              :disabled="Boolean(busy)"
              @click="chooseCandidateRevision(revision.candidate_revision)"
            >
              <strong>v{{ revision.candidate_revision }}</strong>
              <span>{{ candidateRevisionKindLabel(revision.kind) }}</span>
              <small>{{ revision.is_complete ? "完整候选" : "仅 Story Bible" }}</small>
            </button>
          </div>
          <p v-if="historyLoading" class="blueprint-history-note">正在读取版本历史…</p>
          <div v-if="acceptanceImpact" class="blueprint-acceptance-impact">
            <header>
              <strong>接受当前 v{{ acceptanceImpact.candidate_revision }} 的影响</strong>
              <span :class="{ blocked: !acceptanceImpact.acceptance_allowed }">
                {{ acceptanceImpact.acceptance_allowed ? "硬门可通过" : "当前不可接受" }}
              </span>
            </header>
            <div>
              <article><b>{{ acceptanceImpact.story_bible_change_count }}</b><small>Story Bible 字段变化</small></article>
              <article><b>{{ acceptanceImpact.novel_plan_change_count }}</b><small>Novel Plan 字段变化</small></article>
              <article><b>{{ acceptanceImpact.existing_story_arc_count }}</b><small>现有 Story Arc</small></article>
              <article><b>{{ acceptanceImpact.existing_chapter_plan_count }}</b><small>现有 Chapter Plan</small></article>
            </div>
            <p v-if="acceptanceImpact.downstream_will_be_stale" class="blueprint-history-note warning">
              接受会产生新的 Bible / Plan revision，现有 Story Arc 与 Chapter Plan 将按来源 revision 标为 stale，不会被静默改写。
            </p>
            <p v-if="acceptanceImpact.requires_unresolved_confirmation" class="blueprint-history-note warning">
              仍有 unresolved 作者要求，接受时需要显式人工确认。
            </p>
            <p v-if="acceptanceImpact.blocking_reasons.length" class="blueprint-history-note warning">
              阻断原因：{{ acceptanceImpact.blocking_reasons.join("、") }}
            </p>
          </div>
          <div
            v-if="selectedCandidateRevision && selectedCandidateRevision.edit_summary"
            class="blueprint-history-note"
          >
            修订说明：{{ selectedCandidateRevision.edit_summary }}
          </div>
          <div v-if="candidateDiff" class="blueprint-diff-panel">
            <header>
              <div>
                <strong>
                  v{{ candidateDiff.from_candidate_revision }} → 当前
                  v{{ candidateDiff.to_candidate_revision }}
                </strong>
                <small>
                  {{ candidateDiff.total_change_count }} 项字段变化
                  <template v-if="candidateDiff.truncated">（仅显示前 {{ candidateDiff.changes.length }} 项）</template>
                </small>
              </div>
              <button
                v-if="canRestoreRevision"
                type="button"
                class="quiet-button"
                :disabled="Boolean(busy)"
                @click="restoreCandidateRevision"
              >{{ busy === "candidate-restore" ? "恢复中…" : "恢复此版为新版本" }}</button>
            </header>
            <div v-if="candidateDiff.impact.affected_targets.length" class="blueprint-impact-list">
              <span
                v-for="target in candidateDiff.impact.affected_targets"
                :key="target"
              >{{ candidateImpactLabel(target) }}</span>
            </div>
            <p v-if="candidateDiff.impact.novel_plan_review_required" class="blueprint-history-note warning">
              Story Bible 发生变化，恢复后需要复核 Novel Plan；若恢复的是早期半成品，系统会回到 Novel Plan 生成阶段。
            </p>
            <div class="blueprint-diff-list">
              <article
                v-for="change in candidateDiff.changes.slice(0, 40)"
                :key="`${change.path}-${change.change_type}`"
              >
                <b>{{ candidateChangeTypeLabel(change.change_type) }}</b>
                <code>{{ change.path }}</code>
                <small>{{ formatDiffValue(change.before) }} → {{ formatDiffValue(change.after) }}</small>
              </article>
            </div>
            <p v-if="candidateDiff.changes.length > 40" class="blueprint-history-note">
              页面先展示 40 项；完整差异仍由 API 保留。
            </p>
          </div>
          <p
            v-else-if="selectedCandidateRevisionNumber === selectedRun.candidate_revision"
            class="blueprint-history-note"
          >当前正在审核这一版。选择较早版本即可查看逐字段差异和恢复影响。</p>
        </section>

        <section
          v-if="displayedFullBookCompilation && !editing"
          class="blueprint-section full-book-compilation"
        >
          <div class="blueprint-section-title">
            <div><p class="eyebrow">FULL-BOOK COMPILATION</p><h3>全书坐标与节奏预算</h3></div>
            <span>
              c{{ fullBookCompilationArtifact?.compilation_revision || "预览" }} ·
              {{ displayedFullBookCompilation.compiler_version }}
            </span>
          </div>
          <div
            v-if="fullBookCompilationArtifact?.is_stale"
            class="blueprint-warning"
          >
            这份 c{{ fullBookCompilationArtifact.compilation_revision }} 来自 Candidate
            v{{ fullBookCompilationArtifact.source_candidate_revision }}，当前候选已变化；请重新编译后再用于后续批量生成。
          </div>
          <p class="blueprint-history-note">
            这是 Candidate v{{ displayedFullBookCompilation.candidate_revision }} 的确定性展开规格，已保存在候选工作区；当前没有创建任何正式 Story Arc 或 Chapter Plan。
          </p>
          <section
            v-if="displayedFullBookCompilation.global_director"
            class="global-director-panel"
          >
            <header>
              <div>
                <p class="eyebrow">GLOBAL STORY DIRECTOR</p>
                <h4>整本书控制路线</h4>
              </div>
              <span>
                {{ displayedFullBookCompilation.global_director.director_version }} ·
                运行时状态未初始化
              </span>
            </header>
            <div class="global-director-summary">
              <article>
                <small>主线目标</small>
                <p>{{ displayedFullBookCompilation.global_director.mainline_goal }}</p>
              </article>
              <article>
                <small>核心冲突</small>
                <p>{{ displayedFullBookCompilation.global_director.core_conflict }}</p>
              </article>
              <article>
                <small>核心悬念</small>
                <p>{{ displayedFullBookCompilation.global_director.central_question }}</p>
              </article>
              <article>
                <small>高潮窗口</small>
                <p>
                  第 {{ displayedFullBookCompilation.global_director.climax_chapter_start }}–{{ displayedFullBookCompilation.global_director.climax_chapter_end }} 章
                </p>
              </article>
            </div>
            <details class="blueprint-details" open>
              <summary>
                八阶段控制指令（{{ displayedFullBookCompilation.global_director.stage_directives.length }}）
              </summary>
              <div class="global-director-stage-list">
                <article
                  v-for="directive in displayedFullBookCompilation.global_director.stage_directives"
                  :key="directive.story_stage"
                >
                  <b>{{ storyStageLabel(directive.story_stage) }}</b>
                  <span>第 {{ directive.target_chapter_start }}–{{ directive.target_chapter_end }} 章</span>
                  <p>{{ directive.mainline_objective }}</p>
                  <small>
                    情绪：{{ directive.emotional_target }}
                    <template v-if="directive.theme_focus.length"> · 主题：{{ directive.theme_focus.join("、") }}</template>
                  </small>
                </article>
              </div>
            </details>
            <div class="global-director-registers">
              <details class="blueprint-details">
                <summary>
                  人物弧里程碑（{{ displayedFullBookCompilation.global_director.character_arc_milestones.length }}）
                </summary>
                <div>
                  <article
                    v-for="arc in displayedFullBookCompilation.global_director.character_arc_milestones"
                    :key="arc.character_id"
                  >
                    <b>{{ arc.character_name || arc.character_id }}</b>
                    <span>{{ arc.start_state || "起点待细化" }} → {{ arc.end_state || "终点待细化" }}</span>
                    <small>中点变化：第 {{ arc.midpoint_chapter }} 章 · 终局兑现：第 {{ arc.resolution_chapter_start }}–{{ arc.resolution_chapter_end }} 章</small>
                  </article>
                </div>
              </details>
              <details class="blueprint-details">
                <summary>
                  悬念与伏笔窗口（{{ displayedFullBookCompilation.global_director.narrative_questions.length }} / {{ displayedFullBookCompilation.global_director.foreshadow_windows.length }}）
                </summary>
                <div>
                  <article
                    v-for="question in displayedFullBookCompilation.global_director.narrative_questions"
                    :key="question.question_id"
                  >
                    <b>{{ question.question_id }}</b>
                    <span>{{ question.question }}</span>
                    <small>第 {{ question.open_chapter }} 章打开 · 第 {{ question.expected_resolution_chapter_start }}–{{ question.expected_resolution_chapter_end }} 章回答</small>
                  </article>
                  <article
                    v-for="foreshadow in displayedFullBookCompilation.global_director.foreshadow_windows"
                    :key="foreshadow.foreshadow_id"
                  >
                    <b>{{ foreshadow.foreshadow_id }}</b>
                    <span>{{ foreshadow.intended_payoff }}</span>
                    <small>第 {{ foreshadow.setup_chapter_start }}–{{ foreshadow.setup_chapter_end }} 章铺设 · 第 {{ foreshadow.payoff_chapter_start }} 章兑现</small>
                  </article>
                </div>
              </details>
            </div>
          </section>
          <section class="arc-candidate-panel">
            <header>
              <div>
                <p class="eyebrow">RECOVERABLE ARC BATCH</p>
                <h4>Story Arc 候选进度</h4>
              </div>
              <span>
                {{ arcReadyCount }}/{{ displayedFullBookCompilation.arc_count }} ready
                <template v-if="arcFailedCount"> · {{ arcFailedCount }} failed</template>
              </span>
            </header>
            <p v-if="!arcCandidates.length" class="blueprint-history-note">
              全书坐标已冻结。点击“生成下一批 Arc”后，每批最多生成 3 个；失败项保留历史并可从原坐标重试。
            </p>
            <div v-else class="arc-candidate-grid">
              <article
                v-for="item in arcCandidates"
                :key="`${item.compilation_revision}-${item.volume_number}-${item.arc_number}`"
                :class="[`arc-status-${item.status}`, { stale: item.is_stale }]"
              >
                <header>
                  <b>V{{ item.volume_number }} / A{{ item.arc_number }}</b>
                  <span>r{{ item.candidate_revision }} · {{ item.status }}</span>
                </header>
                <strong v-if="item.result">{{ item.result.candidate.title }}</strong>
                <p v-if="item.result">{{ item.result.candidate.objective || item.result.candidate.summary }}</p>
                <p v-else-if="item.error" class="inline-error">{{ item.error }}</p>
                <small>
                  第 {{ item.target_chapter_start }}–{{ item.target_chapter_end }} 章
                  <template v-if="item.is_stale"> · 已过期</template>
                </small>
                <button
                  v-if="item.result"
                  type="button"
                  class="quiet-button"
                  :disabled="Boolean(busy)"
                  @click="openPlanningReview('story_arc', item)"
                >审核 / 版本</button>
              </article>
            </div>
          </section>
          <section class="chapter-candidate-panel">
            <header>
              <div>
                <p class="eyebrow">RECOVERABLE CHAPTER BATCH</p>
                <h4>Chapter Plan 候选进度</h4>
              </div>
              <span>
                {{ chapterReadyCount }}/{{ displayedFullBookCompilation.chapter_count }} ready
                <template v-if="chapterFailedCount"> · {{ chapterFailedCount }} failed</template>
              </span>
            </header>
            <p v-if="!arcReadyCount" class="blueprint-history-note warning">
              先生成至少一个 ready Story Arc；章节只能在所属 Arc 候选冻结后生成。
            </p>
            <p v-else-if="!chapterCandidates.length" class="blueprint-history-note">
              已有 {{ arcReadyCount }} 个 Arc 可作为 grounding。每批最多生成 5 章，章节号、字数、阶段与节奏均由 compilation 固定。
            </p>
            <div v-else class="chapter-candidate-grid">
              <article
                v-for="item in chapterCandidates"
                :key="`${item.compilation_revision}-${item.chapter_number}`"
                :class="[`chapter-status-${item.status}`, { stale: item.is_stale }]"
              >
                <header>
                  <b>CH {{ item.chapter_number }}</b>
                  <span>r{{ item.candidate_revision }} · {{ item.status }}</span>
                </header>
                <strong v-if="item.result">{{ item.result.candidate.title }}</strong>
                <p v-if="item.result">{{ item.result.candidate.objective || item.result.candidate.summary }}</p>
                <p v-else-if="item.error" class="inline-error">{{ item.error }}</p>
                <small>
                  V{{ item.volume_number }}/A{{ item.arc_number }} ·
                  {{ storyStageLabel(item.story_stage) }} ·
                  {{ narrativeRhythmLabel(item.rhythm) }} ·
                  {{ item.target_word_count.toLocaleString() }} 字
                  <template v-if="item.is_stale"> · 已过期</template>
                </small>
                <button
                  v-if="item.result"
                  type="button"
                  class="quiet-button"
                  :disabled="Boolean(busy)"
                  @click="openPlanningReview('chapter_plan', item)"
                >审核 / 版本</button>
              </article>
            </div>
          </section>
          <section
            v-if="planningReview"
            class="blueprint-section planning-candidate-review"
          >
            <div class="blueprint-section-title">
              <div>
                <p class="eyebrow">PLANNING CANDIDATE HISTORY</p>
                <h4>
                  {{ planningReview.target === 'story_arc'
                    ? `V${planningReview.item.volume_number}/A${planningReview.item.arc_number} Story Arc`
                    : `第 ${planningReview.item.chapter_number} 章 Chapter Plan` }}
                </h4>
              </div>
              <button type="button" class="quiet-button" :disabled="Boolean(busy)" @click="closePlanningReview">关闭</button>
            </div>
            <div class="blueprint-revision-strip">
              <button
                v-for="revision in planningHistory"
                :key="revision.candidate_revision"
                type="button"
                :class="['blueprint-revision-button', {
                  active: Number(planningSelectedRevision) === Number(revision.candidate_revision),
                  current: Number(planningLatestRevision) === Number(revision.candidate_revision),
                }]"
                :disabled="Boolean(busy)"
                @click="choosePlanningRevision(revision.candidate_revision)"
              >
                <strong>r{{ revision.candidate_revision }}</strong>
                <span>{{ revision.status }}</span>
                <small v-if="revision.restored_from_candidate_revision">恢复自 r{{ revision.restored_from_candidate_revision }}</small>
                <small v-else>{{ revision.edit_summary || formatDate(revision.created_at) }}</small>
              </button>
            </div>
            <div v-if="planningDiff" class="blueprint-diff-panel">
              <header>
                <div>
                  <strong>r{{ planningDiff.from_candidate_revision }} → r{{ planningDiff.to_candidate_revision }}</strong>
                  <small>{{ planningDiff.total_change_count }} 项字段变化</small>
                </div>
              </header>
              <p v-if="planningDiff.requires_chapter_regeneration" class="blueprint-history-note warning">
                切换这一 Arc 会使 {{ planningDiff.affected_coordinates.length }} 个 Chapter 候选失效；系统不会静默沿用旧 Arc 绑定。
              </p>
              <div class="blueprint-diff-list">
                <article
                  v-for="change in planningDiff.changes.slice(0, 40)"
                  :key="`${change.path}-${change.change_type}`"
                >
                  <b>{{ candidateChangeTypeLabel(change.change_type) }}</b>
                  <code>{{ change.path }}</code>
                  <small>{{ formatDiffValue(change.before) }} → {{ formatDiffValue(change.after) }}</small>
                </article>
              </div>
            </div>
            <label v-if="selectedPlanningRevision?.result" class="editor-field candidate-json">
              候选 JSON（仅当前修订可编辑）
              <textarea
                v-model="planningCandidateText"
                rows="22"
                spellcheck="false"
                :readonly="!canEditPlanningCandidate"
              ></textarea>
            </label>
            <label v-if="selectedPlanningRevision?.status === 'ready'" class="editor-field">
              修订说明
              <input v-model="planningEditSummary" maxlength="1000" placeholder="说明这次编辑或恢复的原因" />
            </label>
            <div class="blueprint-actions">
              <button
                v-if="canRestorePlanningCandidate"
                type="button"
                class="quiet-button"
                :disabled="Boolean(busy)"
                @click="restorePlanningRevision"
              >{{ busy === 'planning-restore' ? '恢复中…' : '恢复此版为新修订' }}</button>
              <button
                v-if="canEditPlanningCandidate"
                type="button"
                class="primary-button"
                :disabled="Boolean(busy)"
                @click="savePlanningCandidate"
              >{{ busy === 'planning-save' ? '校验并保存中…' : '保存为新修订' }}</button>
            </div>
          </section>
          <section
            v-if="fullBookValidation"
            class="full-book-validation-panel"
          >
            <header>
              <div>
                <p class="eyebrow">FULL-BOOK VALIDATOR</p>
                <h4>全书候选可接受性</h4>
              </div>
              <span :class="{ pass: fullBookValidation.acceptance_allowed }">
                {{ fullBookValidation.acceptance_allowed ? "硬门通过" : "尚不可统一接受" }}
              </span>
            </header>
            <div class="full-book-validation-metrics">
              <article><b>{{ fullBookValidation.ready_arc_count }}/{{ fullBookValidation.expected_arc_count }}</b><small>Arc ready</small></article>
              <article><b>{{ fullBookValidation.ready_chapter_count }}/{{ fullBookValidation.expected_chapter_count }}</b><small>Chapter ready</small></article>
              <article><b>{{ fullBookValidation.ready_chapter_word_count.toLocaleString() }}</b><small>ready 字数预算</small></article>
              <article><b>{{ fullBookValidation.error_count }}</b><small>硬错误</small></article>
              <article><b>{{ fullBookValidation.warning_count }}</b><small>警告</small></article>
            </div>
            <p
              v-if="fullBookValidation.requires_unresolved_confirmation"
              class="blueprint-history-note warning"
            >仍有作者要求无法由确定性证据判断；未来统一接受时必须显式确认。</p>
            <div
              v-if="fullBookValidation.issues.length"
              class="full-book-validation-issues"
            >
              <article
                v-for="issue in fullBookValidation.issues.slice(0, 40)"
                :key="`${issue.code}-${issue.path}`"
                :class="issue.severity"
              >
                <b>{{ issue.severity }}</b>
                <code>{{ issue.code }} · {{ issue.path }}</code>
                <p>{{ issue.detail }}</p>
              </article>
            </div>
            <p v-else class="blueprint-history-note">
              坐标、来源、Arc/Chapter 绑定、字数、阶段、节奏、场景与状态变化硬门均通过。
            </p>
            <p
              v-if="selectedRun.full_book_acceptance_complete"
              class="blueprint-history-note"
            >完整全书蓝图已正式保存：{{ selectedRun.accepted_story_arc_count }} 个 Story Arc、{{ selectedRun.accepted_chapter_plan_count }} 个 Chapter Plan。</p>
          </section>
          <div class="full-book-metrics">
            <article><b>{{ displayedFullBookCompilation.volume_count }}</b><small>卷</small></article>
            <article><b>{{ displayedFullBookCompilation.arc_count }}</b><small>故事弧</small></article>
            <article><b>{{ displayedFullBookCompilation.chapter_count }}</b><small>章节</small></article>
            <article><b>{{ displayedFullBookCompilation.compiled_word_count.toLocaleString() }}</b><small>分配字数</small></article>
            <article><b>{{ displayedFullBookCompilation.word_count_delta }}</b><small>字数偏差</small></article>
          </div>
          <div class="full-book-stage-track">
            <article
              v-for="stage in displayedFullBookCompilation.story_stages"
              :key="stage.stage"
              :style="{ flexGrow: stage.target_chapter_count }"
            >
              <strong>{{ storyStageLabel(stage.stage) }}</strong>
              <small>第 {{ stage.target_chapter_start }}–{{ stage.target_chapter_end }} 章</small>
              <p>{{ stage.director_focus }}</p>
            </article>
          </div>
          <div class="full-book-volume-grid">
            <article
              v-for="volume in displayedFullBookCompilation.volumes"
              :key="volume.volume_number"
            >
              <strong>第 {{ volume.volume_number }} 卷 {{ volume.title }}</strong>
              <span>第 {{ volume.target_chapter_start }}–{{ volume.target_chapter_end }} 章</span>
              <small>{{ volume.arc_count }} 弧 · {{ volume.target_word_count.toLocaleString() }} 字</small>
            </article>
          </div>
          <details class="blueprint-details" open>
            <summary>Story Arc 坐标候选（{{ displayedFullBookCompilation.arcs.length }}）</summary>
            <div class="full-book-arc-list">
              <article
                v-for="arc in displayedFullBookCompilation.arcs"
                :key="`${arc.volume_number}-${arc.arc_number}`"
              >
                <b>V{{ arc.volume_number }} / A{{ arc.arc_number }}</b>
                <span>第 {{ arc.target_chapter_start }}–{{ arc.target_chapter_end }} 章</span>
                <small>
                  {{ storyStageLabel(arc.stage_start) }} → {{ storyStageLabel(arc.stage_end) }} ·
                  {{ arc.target_word_count.toLocaleString() }} 字
                </small>
              </article>
            </div>
          </details>
          <details class="blueprint-details">
            <summary>章节 Narrative Rhythm（{{ displayedFullBookCompilation.chapters.length }}）</summary>
            <div class="full-book-rhythm-grid">
              <span
                v-for="chapter in displayedFullBookCompilation.chapters"
                :key="chapter.chapter_number"
                :class="`rhythm-${chapter.rhythm}`"
                :title="`第 ${chapter.chapter_number} 章 · ${storyStageLabel(chapter.story_stage)} · ${chapter.target_word_count} 字`"
              >
                <b>{{ chapter.chapter_number }}</b>
                <small>{{ narrativeRhythmLabel(chapter.rhythm) }}</small>
              </span>
            </div>
          </details>
        </section>

        <section v-if="editing" class="blueprint-editor">
          <div class="blueprint-editor-intro">
            <div>
              <p class="eyebrow">AUTHOR REVISION</p>
              <h3>修订大纲候选</h3>
            </div>
            <p>保存时会重验完整结构、人物引用和要求覆盖；未显示字段保持原值。</p>
          </div>

          <template v-if="draftStoryBible">
            <details
              v-if="draftStoryBible.optional_proposals?.length"
              class="blueprint-edit-group"
              open
            >
              <summary>待作者裁决的可选提案（{{ draftStoryBible.optional_proposals.length }}）</summary>
              <p class="blueprint-history-note warning">
                提案不是正史。若决定采纳，请先把内容明确写入对应的 Story Bible 正史字段，再移除提案；移除提案本身只解除接受门禁，不会采纳其中设定。
              </p>
              <article
                v-for="(proposal, index) in draftStoryBible.optional_proposals"
                :key="proposal.proposal_id"
                class="blueprint-edit-item"
              >
                <header>
                  <strong>提案 {{ index + 1 }} · 需作者批准</strong>
                  <button
                    type="button"
                    :aria-label="`撤回提案：${proposal.title}`"
                    @click="draftStoryBible.optional_proposals.splice(index, 1)"
                  >撤回提案（不代表采纳）</button>
                </header>
                <div class="blueprint-edit-grid">
                  <label>标题<input v-model="proposal.title" maxlength="256" /></label>
                  <label class="wide">
                    提案内容
                    <textarea v-model="proposal.proposal" rows="3" maxlength="4000"></textarea>
                  </label>
                  <label class="wide">
                    影响字段（每行一项）
                    <textarea
                      :value="listText(proposal.affected_fields)"
                      rows="2"
                      @input="updateStringList(proposal, 'affected_fields', $event.target.value)"
                    ></textarea>
                  </label>
                  <label>
                    提出理由
                    <textarea v-model="proposal.rationale" rows="2" maxlength="2000"></textarea>
                  </label>
                  <label>
                    风险
                    <textarea v-model="proposal.risks" rows="2" maxlength="2000"></textarea>
                  </label>
                </div>
              </article>
            </details>

            <details class="blueprint-edit-group" open>
              <summary>Story Bible · 世界与主题</summary>
              <div class="blueprint-edit-grid">
                <label>世界名称<input v-model="draftStoryBible.world.name" maxlength="256" /></label>
                <label>时代<input v-model="draftStoryBible.world.era" maxlength="512" /></label>
                <label class="wide">
                  世界前提
                  <textarea
                    v-model="draftStoryBible.world.premise"
                    rows="4"
                    maxlength="8000"
                  ></textarea>
                </label>
                <label class="wide">
                  氛围
                  <textarea
                    v-model="draftStoryBible.world.atmosphere"
                    rows="3"
                    maxlength="4000"
                  ></textarea>
                </label>
                <label class="wide">
                  主题（每行一项）
                  <textarea
                    :value="listText(draftStoryBible.themes)"
                    rows="3"
                    @input="updateStringList(draftStoryBible, 'themes', $event.target.value)"
                  ></textarea>
                </label>
              </div>
            </details>

            <details class="blueprint-edit-group" open>
              <summary>Story Bible · 角色（{{ draftStoryBible.characters.length }}）</summary>
              <article
                v-for="(character, index) in draftStoryBible.characters"
                :key="`character-${index}`"
                class="blueprint-edit-item"
              >
                <header>
                  <strong>角色 {{ index + 1 }}</strong>
                  <button type="button" @click="draftStoryBible.characters.splice(index, 1)">删除</button>
                </header>
                <div class="blueprint-edit-grid">
                  <label>姓名<input v-model="character.canonical_name" maxlength="256" /></label>
                  <label>角色定位<input v-model="character.role" maxlength="256" /></label>
                  <label class="wide">
                    描述
                    <textarea
                      v-model="character.description"
                      rows="2"
                      maxlength="8000"
                    ></textarea>
                  </label>
                  <label class="wide">目标<textarea v-model="character.goal" rows="2" maxlength="4000"></textarea></label>
                  <label>恐惧<textarea v-model="character.fear" rows="2" maxlength="4000"></textarea></label>
                  <label>秘密<textarea v-model="character.secret" rows="2" maxlength="8000"></textarea></label>
                </div>
              </article>
              <button type="button" class="blueprint-add-button" @click="addCharacter">＋ 添加角色</button>
            </details>

            <details class="blueprint-edit-group">
              <summary>Story Bible · 地点与规则</summary>
              <h4>地点</h4>
              <article
                v-for="(location, index) in draftStoryBible.locations"
                :key="`location-${index}`"
                class="blueprint-edit-item compact"
              >
                <header>
                  <strong>地点 {{ index + 1 }}</strong>
                  <button type="button" @click="draftStoryBible.locations.splice(index, 1)">删除</button>
                </header>
                <div class="blueprint-edit-grid">
                  <label>名称<input v-model="location.name" maxlength="256" /></label>
                  <label>叙事功能<input v-model="location.narrative_function" maxlength="4000" /></label>
                  <label class="wide">
                    描述
                    <textarea
                      v-model="location.description"
                      rows="2"
                      maxlength="8000"
                    ></textarea>
                  </label>
                </div>
              </article>
              <button type="button" class="blueprint-add-button" @click="addLocation">＋ 添加地点</button>

              <h4>规则</h4>
              <article
                v-for="(rule, index) in draftStoryBible.rules"
                :key="`rule-${index}`"
                class="blueprint-edit-item compact"
              >
                <header>
                  <strong>规则 {{ index + 1 }}</strong>
                  <button type="button" @click="draftStoryBible.rules.splice(index, 1)">删除</button>
                </header>
                <div class="blueprint-edit-grid">
                  <label>名称<input v-model="rule.name" maxlength="256" /></label>
                  <label>后果<input v-model="rule.consequence" maxlength="8000" /></label>
                  <label class="wide">
                    约束
                    <textarea
                      v-model="rule.constraint"
                      rows="2"
                      maxlength="8000"
                    ></textarea>
                  </label>
                </div>
              </article>
              <button type="button" class="blueprint-add-button" @click="addRule">＋ 添加规则</button>
            </details>
          </template>

          <template v-if="draftNovelPlan">
            <details class="blueprint-edit-group" open>
              <summary>Novel Plan · 核心方向</summary>
              <div class="blueprint-edit-grid">
                <label class="wide">
                  故事前提
                  <textarea
                    v-model="draftNovelPlan.story_premise"
                    rows="3"
                    maxlength="12000"
                  ></textarea>
                </label>
                <label class="wide">
                  核心冲突
                  <textarea
                    v-model="draftNovelPlan.core_conflict"
                    rows="3"
                    maxlength="12000"
                  ></textarea>
                </label>
                <label>
                  核心问题
                  <textarea
                    v-model="draftNovelPlan.central_question"
                    rows="3"
                    maxlength="8000"
                  ></textarea>
                </label>
                <label>
                  结局方向
                  <textarea
                    v-model="draftNovelPlan.ending_direction"
                    rows="3"
                    maxlength="12000"
                  ></textarea>
                </label>
                <label class="wide">
                  主题（每行一项）
                  <textarea
                    :value="listText(draftNovelPlan.themes)"
                    rows="3"
                    @input="updateStringList(draftNovelPlan, 'themes', $event.target.value)"
                  ></textarea>
                </label>
              </div>
            </details>

            <details class="blueprint-edit-group" open>
              <summary>Novel Plan · 主线节拍（{{ draftNovelPlan.main_plot.length }}）</summary>
              <article
                v-for="(beat, index) in draftNovelPlan.main_plot"
                :key="beat.beat_id"
                class="blueprint-edit-item"
              >
                <header>
                  <strong>节拍 {{ index + 1 }}</strong>
                  <button type="button" @click="draftNovelPlan.main_plot.splice(index, 1)">删除</button>
                </header>
                <div class="blueprint-edit-grid">
                  <label>顺序<input v-model.number="beat.order" type="number" min="1" max="100000" /></label>
                  <label>标题<input v-model="beat.title" maxlength="256" /></label>
                  <label class="wide">摘要<textarea v-model="beat.summary" rows="2" maxlength="8000"></textarea></label>
                  <label class="wide">
                    参与角色名称/候选 ID（每行一项）
                    <textarea
                      :value="listText(beat.character_ids)"
                      rows="2"
                      @input="updateStringList(beat, 'character_ids', $event.target.value)"
                    ></textarea>
                  </label>
                </div>
              </article>
              <button type="button" class="blueprint-add-button" @click="addPlotBeat">＋ 添加主线节拍</button>
            </details>

            <details class="blueprint-edit-group">
              <summary>Novel Plan · 人物弧与分卷</summary>
              <h4>人物弧</h4>
              <article
                v-for="(arc, index) in draftNovelPlan.character_arcs"
                :key="`arc-${index}-${arc.character_id}`"
                class="blueprint-edit-item compact"
              >
                <header>
                  <strong>人物弧 {{ index + 1 }}</strong>
                  <button type="button" @click="draftNovelPlan.character_arcs.splice(index, 1)">删除</button>
                </header>
                <div class="blueprint-edit-grid">
                  <label>角色姓名<input v-model="arc.character_name" maxlength="256" /></label>
                  <label>候选引用 ID<input v-model="arc.character_id" maxlength="128" /></label>
                  <label>起始状态<textarea v-model="arc.start_state" rows="2" maxlength="8000"></textarea></label>
                  <label>结束状态<textarea v-model="arc.end_state" rows="2" maxlength="8000"></textarea></label>
                </div>
              </article>
              <button type="button" class="blueprint-add-button" @click="addCharacterArc">＋ 添加人物弧</button>

              <h4>分卷规划</h4>
              <article
                v-for="(volume, index) in draftNovelPlan.volume_plans"
                :key="`volume-${index}`"
                class="blueprint-edit-item compact"
              >
                <header>
                  <strong>分卷 {{ index + 1 }}</strong>
                  <button type="button" @click="draftNovelPlan.volume_plans.splice(index, 1)">删除</button>
                </header>
                <div class="blueprint-edit-grid">
                  <label>卷号<input v-model.number="volume.volume_number" type="number" min="1" max="10000" /></label>
                  <label>标题<input v-model="volume.title" maxlength="256" /></label>
                  <label class="wide">目的<textarea v-model="volume.purpose" rows="2" maxlength="8000"></textarea></label>
                  <label class="wide">
                    核心冲突
                    <textarea
                      v-model="volume.core_conflict"
                      rows="2"
                      maxlength="8000"
                    ></textarea>
                  </label>
                </div>
              </article>
              <button type="button" class="blueprint-add-button" @click="addVolume">＋ 添加分卷</button>
            </details>
          </template>

          <label class="blueprint-edit-summary">
            修订说明（可选）
            <input v-model="editSummary" maxlength="1000" placeholder="例如：补足第二主角动机，并调整终局方向。" />
          </label>
        </section>

        <section v-if="storyBible && !editing" class="blueprint-section">
          <div class="blueprint-section-title">
            <div><p class="eyebrow">STORY BIBLE</p><h3>故事世界与角色</h3></div>
            <span>{{ storyBible.characters?.length || 0 }} 名角色</span>
          </div>
          <article class="blueprint-lead-card">
            <small>{{ storyBible.world?.era || "时代待定" }}</small>
            <h4>{{ storyBible.world?.name || "未命名世界" }}</h4>
            <p>{{ storyBible.world?.premise || storyBible.world?.atmosphere || "暂无世界摘要" }}</p>
          </article>
          <p v-if="optionalProposals.length" class="blueprint-history-note warning">
            有 {{ optionalProposals.length }} 项可选设定仍待作者裁决。它们不会进入正史，且故事圣经/完整全书接受门禁会保持关闭；请在编辑候选时逐项处理。
          </p>
          <details v-if="optionalProposals.length" class="blueprint-details" open>
            <summary>待作者裁决的可选提案（{{ optionalProposals.length }}）</summary>
            <article
              v-for="proposal in optionalProposals"
              :key="proposal.proposal_id"
              class="blueprint-card"
            >
              <small>需作者批准 · {{ proposal.affected_fields.join("、") }}</small>
              <h4>{{ proposal.title }}</h4>
              <p>{{ proposal.proposal }}</p>
              <p v-if="proposal.rationale"><b>理由：</b>{{ proposal.rationale }}</p>
              <p v-if="proposal.risks"><b>风险：</b>{{ proposal.risks }}</p>
            </article>
          </details>
          <div class="blueprint-card-grid">
            <article
              v-for="character in storyBible.characters || []"
              :key="character.canonical_name"
              class="blueprint-card"
            >
              <small>{{ character.role || "角色" }}</small>
              <h4>{{ character.canonical_name }}</h4>
              <p>{{ character.goal || character.description || "暂无目标" }}</p>
              <dl>
                <template v-if="character.fear"><dt>恐惧</dt><dd>{{ character.fear }}</dd></template>
                <template v-if="character.secret"><dt>秘密</dt><dd>{{ character.secret }}</dd></template>
              </dl>
            </article>
          </div>
          <div class="blueprint-tag-row">
            <span v-for="theme in storyBible.themes || []" :key="theme">{{ theme }}</span>
          </div>
          <details class="blueprint-details">
            <summary>地点、规则与时间线</summary>
            <div class="blueprint-detail-grid">
              <div>
                <h4>地点</h4>
                <p v-for="item in storyBible.locations || []" :key="item.name">
                  <b>{{ item.name }}</b> · {{ item.description }}
                </p>
              </div>
              <div>
                <h4>规则</h4>
                <p v-for="item in storyBible.rules || []" :key="item.name">
                  <b>{{ item.name }}</b> · {{ item.constraint || item.description }}
                </p>
              </div>
              <div>
                <h4>时间线</h4>
                <p
                  v-for="item in storyBible.timeline || []"
                  :key="`${item.order}-${item.event}`"
                >
                  <b>{{ item.order }}</b> · {{ item.event }}
                </p>
              </div>
            </div>
          </details>
        </section>

        <section v-if="novelPlan && !editing" class="blueprint-section">
          <div class="blueprint-section-title">
            <div><p class="eyebrow">NOVEL PLAN</p><h3>全书主线与结构</h3></div>
            <span>{{ novelPlan.volume_plans?.length || 0 }} 卷</span>
          </div>
          <div class="blueprint-plan-summary">
            <article><small>故事前提</small><p>{{ novelPlan.story_premise || "—" }}</p></article>
            <article><small>核心冲突</small><p>{{ novelPlan.core_conflict || "—" }}</p></article>
            <article><small>核心问题</small><p>{{ novelPlan.central_question || "—" }}</p></article>
            <article><small>结局方向</small><p>{{ novelPlan.ending_direction || "—" }}</p></article>
          </div>
          <div class="blueprint-timeline">
            <article
              v-for="beat in novelPlan.main_plot || []"
              :key="beat.beat_id"
            >
              <span>{{ beat.order }}</span>
              <div><h4>{{ beat.title }}</h4><p>{{ beat.summary || beat.purpose }}</p></div>
            </article>
          </div>
          <details class="blueprint-details">
            <summary>人物弧与分卷规划</summary>
            <div class="blueprint-detail-grid two-columns">
              <div>
                <h4>人物弧</h4>
                <p
                  v-for="item in novelPlan.character_arcs || []"
                  :key="item.character_id"
                >
                  <b>{{ item.character_name || item.character_id }}</b> ·
                  {{ item.start_state }} → {{ item.end_state }}
                </p>
              </div>
              <div>
                <h4>分卷</h4>
                <p
                  v-for="item in novelPlan.volume_plans || []"
                  :key="item.volume_number"
                >
                  <b>第 {{ item.volume_number }} 卷 · {{ item.title }}</b><br />
                  {{ item.purpose || item.core_conflict }}
                </p>
              </div>
            </div>
          </details>
        </section>

        <section v-if="coverage && !editing" class="blueprint-section coverage-section">
          <div class="blueprint-section-title">
            <div><p class="eyebrow">REQUIREMENT COVERAGE</p><h3>作者要求覆盖</h3></div>
            <span>
              {{ coverage.covered_count }} / {{ coverage.requirements.length }} ·
              {{ coverage.validator_version }}
            </span>
          </div>
          <article
            v-for="item in coverage.requirements"
            :key="item.requirement_id"
            :class="['coverage-row', item.status]"
          >
            <span>{{ item.requirement_id }}</span>
            <div>
              <strong>{{ item.requirement }}</strong>
              <small class="coverage-analysis">
                {{ coverageIntentLabel(item.intent) }} · 对象：{{ item.subject || "未抽取" }} ·
                {{ coverageMethodLabel(item.validation_method) }}
              </small>
              <small>{{ item.detail }}</small>
              <small
                v-for="(excerpt, index) in item.evidence_excerpts || []"
                :key="`${item.requirement_id}-evidence-${index}`"
                class="coverage-evidence"
              >
                {{ item.evidence_paths?.[index] || "candidate" }}：{{ excerpt }}
              </small>
              <small v-if="item.related_requirement_ids?.length" class="coverage-related">
                关联要求：{{ item.related_requirement_ids.join("、") }}
              </small>
              <div
                v-if="semanticAdvisoryByRequirement[item.requirement_id]"
                class="coverage-semantic-advisory"
              >
                <strong>
                  Embedding 辅助：{{ semanticAdvisoryStatusLabel(semanticAdvisoryByRequirement[item.requirement_id].status) }}
                  <template v-if="semanticAdvisoryByRequirement[item.requirement_id].best_similarity !== null">
                    · {{ semanticAdvisoryByRequirement[item.requirement_id].best_similarity.toFixed(3) }}
                  </template>
                </strong>
                <small>{{ semanticAdvisoryByRequirement[item.requirement_id].detail }}</small>
                <small
                  v-for="evidence in semanticAdvisoryByRequirement[item.requirement_id].evidence"
                  :key="`${item.requirement_id}-${evidence.path}`"
                  class="coverage-semantic-evidence"
                >
                  {{ evidence.path }} · {{ evidence.similarity.toFixed(3) }}：{{ evidence.excerpt }}
                </small>
              </div>
            </div>
            <b>{{ coverageStatusLabel(item.status) }}</b>
          </article>
          <div v-if="canRunSemanticAdvisory" class="coverage-advisory-action">
            <div>
              <strong>同义表达辅助审查</strong>
              <small>使用本地 embedding 模型查找可能相关的候选文本，只提供人工线索，绝不会把 unresolved 自动改为 covered；小说文本生成固定使用 DeepSeek。</small>
            </div>
            <button
              type="button"
              class="quiet-button"
              :disabled="Boolean(busy)"
              @click="runSemanticAdvisory"
            >{{ busy === "semantic-advisory" ? "分析中…" : "运行语义辅助" }}</button>
          </div>
          <div
            v-if="semanticAdvisory && !semanticAdvisory.available"
            class="blueprint-warning"
          >语义辅助不可用：{{ semanticAdvisory.error }}。确定性 coverage 和接受门禁未受影响。</div>
          <div v-if="canRunCriticAdvisory" class="coverage-advisory-action">
            <div>
              <strong>DeepSeek Blueprint Critic</strong>
              <small>全书审读包含当前完整 Arc/Chapter 计划，缺章或失效则拒绝调用。基础审读仅含 Brief、Story Bible、Novel Plan，不能判断章节覆盖。引文校验不等于意见正确，两者均不改变硬门、接受门或正文。</small>
            </div>
            <button
              type="button"
              class="quiet-button"
              :disabled="Boolean(busy)"
              @click="runCriticAdvisory('foundation')"
            >{{ busy === "critic-advisory" ? "审读中…" : "仅审读基础候选" }}</button>
            <button
              v-if="fullBookCompilationArtifact"
              type="button"
              class="quiet-button"
              :disabled="Boolean(busy)"
              @click="runCriticAdvisory('full_book')"
            >运行完整全书 Critic</button>
          </div>
          <article v-if="criticAdvisory" class="blueprint-critic-report">
            <div class="blueprint-section-title">
              <div>
                <p class="eyebrow">DEEPSEEK BLUEPRINT CRITIC · {{ criticAdvisory.model }}</p>
                <h3>{{ criticAdvisory.decision === "review_required" ? "发现额外风险" : "未发现额外问题（不代表接受）" }}</h3>
              </div>
              <span>{{ criticAdvisory.review_scope === "full_book" ? "完整全书" : "仅基础候选" }} · 候选修订 {{ criticAdvisory.candidate_revision }} · {{ criticAdvisory.findings.length }} 项</span>
            </div>
            <p>{{ criticAdvisory.summary }}</p>
            <small>审读范围：{{ criticAdvisory.reviewed_arc_count }} 弧 / {{ criticAdvisory.reviewed_chapter_count }} 章。已逐字校验引文，未证明语义结论正确；这是模型意见，仍需核对上下文。</small>
            <small>确定性版本 {{ criticAdvisory.coverage_validator_version }}：{{ criticAdvisory.unresolved_requirement_count }} 项待确认、{{ criticAdvisory.conflicting_requirement_count }} 项冲突；本报告不改变这些硬门。Brief SHA-256：{{ criticAdvisory.brief_sha256 }}</small>
            <div
              v-for="(finding, index) in criticAdvisory.findings"
              :key="criticAdvisory.candidate_revision + '-' + index"
              class="blueprint-critic-finding"
            >
              <strong>{{ finding.severity }} · {{ finding.category }} · {{ finding.requirement_ids.join("、") || "全局风险" }}</strong>
              <p>{{ finding.issue }}</p>
              <small v-if="finding.brief_path">Brief · {{ finding.brief_path }}：{{ finding.brief_excerpt }}</small>
              <small v-if="finding.candidate_path">候选 · {{ finding.candidate_path }}：{{ finding.candidate_excerpt }}</small>
              <small>建议：{{ finding.recommendation }}</small>
            </div>
          </article>
          <label v-if="unresolvedCount" class="blueprint-confirm">
            <input v-model="confirmUnresolved" type="checkbox" />
            <span>我已人工检查 {{ unresolvedCount }} 项待确认要求，仍决定接受当前候选。</span>
          </label>
        </section>

        <details v-if="selectedRun.candidate && !editing" class="blueprint-json">
          <summary>查看完整候选 JSON</summary>
          <pre>{{ JSON.stringify(selectedRun.candidate, null, 2) }}</pre>
        </details>

        <footer class="blueprint-actions">
          <button
            v-if="editing"
            type="button"
            class="quiet-button"
            :disabled="Boolean(busy)"
            @click="discardEdit"
          >放弃修订</button>
          <button
            v-if="editing"
            type="button"
            class="primary-button"
            :disabled="Boolean(busy)"
            @click="saveCandidate"
          >{{ busy === "save-candidate" ? "校验并保存中…" : "重新校验并保存" }}</button>
          <button
            v-if="!editing && canCancel"
            type="button"
            class="quiet-button"
            :disabled="Boolean(busy)"
            @click="cancelRun"
          >取消候选</button>
          <button
            v-if="!editing && canResume"
            type="button"
            class="quiet-button"
            :disabled="Boolean(busy)"
            @click="resumeRun()"
          >{{ busy === "resume" ? "生成中…" : "继续下一阶段" }}</button>
          <button
            v-if="!editing && canResume"
            type="button"
            class="primary-button"
            :disabled="Boolean(busy)"
            @click="resumeRun({ all: true })"
          >{{ busy === "resume-all" ? "完整生成中…" : "生成完整大纲候选" }}</button>
          <button
            v-if="!editing && needsCoverageRevalidation && canRevalidate"
            type="button"
            class="primary-button"
            :disabled="Boolean(busy)"
            @click="revalidateCoverage"
          >{{ busy === "revalidate" ? "重新校验中…" : "重新校验作者要求" }}</button>
          <button
            v-if="!editing && canAcceptFoundationOnly"
            type="button"
            class="primary-button"
            :disabled="Boolean(busy) || (unresolvedCount > 0 && !confirmUnresolved)"
            @click="acceptRun"
          >{{ busy === "accept" ? "接受中…" : "统一接受 Story Bible 与 Novel Plan" }}</button>
          <button
            v-if="!editing && canAcceptFullBook"
            type="button"
            class="primary-button"
            :disabled="Boolean(busy) || (fullBookValidation.requires_unresolved_confirmation && !confirmUnresolved)"
            @click="acceptFullBook"
          >{{ busy === "accept-full-book" ? "正在写入（可恢复）…" : "统一接受完整全书蓝图" }}</button>
        </footer>
      </div>

      <div v-else class="reader-empty blueprint-empty">
        <span>纲</span>
        <h2>{{ loading ? "正在加载候选" : "还没有 Blueprint Run" }}</h2>
        <p>建立候选后，系统会分阶段生成 Story Bible 与 Novel Plan，接受前不写正式规划。</p>
      </div>
    </main>

    <aside class="blueprint-audit panel">
      <p class="eyebrow">AUDIT TRAIL</p>
      <h2>来源与事件</h2>
      <template v-if="selectedRun">
        <dl class="blueprint-sources">
          <dt>Run revision</dt><dd>r{{ selectedRun.revision }}</dd>
          <dt>Candidate revision</dt><dd>v{{ selectedRun.candidate_revision || 0 }}</dd>
          <dt>Project source</dt><dd>r{{ selectedRun.source_revisions.project_revision }}</dd>
          <dt>Bible source</dt><dd>r{{ selectedRun.source_revisions.story_bible_revision }}</dd>
          <dt>Plan source</dt><dd>r{{ selectedRun.source_revisions.novel_plan_revision }}</dd>
          <dt>正式写入</dt><dd>{{ selectedRun.authoritative_persisted ? "是" : "否" }}</dd>
          <dt>接受完成</dt><dd>{{ selectedRun.acceptance_complete ? "是" : "否" }}</dd>
          <dt>全书蓝图接受</dt><dd>{{ selectedRun.full_book_acceptance_complete ? "是" : "否" }}</dd>
          <dt>正式 Arc / Chapter</dt><dd>{{ selectedRun.accepted_story_arc_count || 0 }} / {{ selectedRun.accepted_chapter_plan_count || 0 }}</dd>
        </dl>
        <div class="blueprint-brief">
          <h3>冻结 Book Brief</h3>
          <p>{{ selectedRun.book_brief.premise }}</p>
          <span>{{ selectedRun.book_brief.target_word_count.toLocaleString() }} 字</span>
          <span>{{ selectedRun.book_brief.estimated_chapter_count || "—" }} 章估算</span>
          <span v-if="selectedRun.book_brief.chapter_target_word_count">
            单章 {{ selectedRun.book_brief.chapter_target_word_count.toLocaleString() }} 字
          </span>
          <p v-if="selectedRun.book_brief.audience">
            <b>读者：</b>{{ selectedRun.book_brief.audience }}
          </p>
          <p v-if="selectedRun.book_brief.pov_strategy">
            <b>POV：</b>{{ selectedRun.book_brief.pov_strategy }}
          </p>
          <p v-if="selectedRun.book_brief.ending_constraint">
            <b>结局约束：</b>{{ selectedRun.book_brief.ending_constraint }}
          </p>
        </div>
        <ol class="blueprint-events">
          <li v-for="event in selectedRun.events" :key="event.event_id">
            <i></i>
            <div><strong>{{ event.event_type }}</strong><small>{{ formatDate(event.created_at) }}</small></div>
          </li>
        </ol>
      </template>
      <p v-else class="panel-empty">选择一份 Run 查看完整来源和恢复事件。</p>
    </aside>
  </section>
</template>
