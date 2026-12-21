<script setup>
import { computed, reactive, ref, watch } from "vue";

import { ApiError, api } from "../lib/api.js";
import {
  buildChapterInstruction,
  buildStoryArcInstruction,
  nextArcNumber,
  nextChapterNumber,
  planningCompletion,
  planningRange,
} from "../lib/auto-planning.js";
import { plannerAcceptPayload } from "../lib/planning.js";

const props = defineProps({
  open: { type: Boolean, default: false },
  novelId: { type: String, required: true },
  workspace: { type: Object, required: true },
  provider: { type: String, default: "deepseek" },
  model: { type: String, default: "" },
});
const emit = defineEmits(["close", "notice", "refresh", "complete"]);

const step = ref("setup");
const busy = ref("");
const error = ref("");
const elapsed = ref(0);
const stageMessage = ref("");
const generated = ref(null);
const candidateText = ref("");
const acceptedArc = ref(null);
const acceptedChapters = ref([]);
const currentChapterNumber = ref(1);
const form = reactive({
  volumeNumber: 1,
  arcNumber: 1,
  startChapter: 1,
  chapterCount: 3,
  targetWordCount: 3000,
});

let abortController = null;
let elapsedTimer = null;
let timeoutTimer = null;
let timedOut = false;

const range = computed(() => {
  try {
    return planningRange(form.startChapter, form.chapterCount);
  } catch {
    return null;
  }
});
const progressLabel = computed(() => {
  if (!range.value) return "";
  return `${acceptedChapters.value.length} / ${range.value.count} 章已接受`;
});

function announce(message, tone = "info") {
  emit("notice", { message, tone });
}

function reset() {
  stopGeneration();
  const volumeNumber = 1;
  Object.assign(form, {
    volumeNumber,
    arcNumber: nextArcNumber(props.workspace.arcs, volumeNumber),
    startChapter: nextChapterNumber(props.workspace.chapterPlans),
    chapterCount: 3,
    targetWordCount: 3000,
  });
  step.value = "setup";
  busy.value = "";
  error.value = "";
  generated.value = null;
  candidateText.value = "";
  acceptedArc.value = null;
  acceptedChapters.value = [];
  currentChapterNumber.value = form.startChapter;
}

function stopGeneration() {
  if (elapsedTimer) clearInterval(elapsedTimer);
  if (timeoutTimer) clearTimeout(timeoutTimer);
  elapsedTimer = null;
  timeoutTimer = null;
  abortController = null;
  stageMessage.value = "";
}

function beginGeneration(message) {
  error.value = "";
  elapsed.value = 0;
  stageMessage.value = message;
  timedOut = false;
  abortController = new AbortController();
  elapsedTimer = setInterval(() => {
    elapsed.value += 1;
  }, 1000);
  timeoutTimer = setTimeout(() => {
    timedOut = true;
    abortController?.abort();
  }, 180000);
  return abortController.signal;
}

function cancelGeneration() {
  abortController?.abort();
}

function generationError(caught) {
  if (caught?.name === "AbortError") {
    return timedOut
      ? "生成超过 180 秒，已自动取消。请检查 DeepSeek 配置与服务后重试。"
      : "已取消本次生成，可以重新尝试。";
  }
  return caught instanceof ApiError
    ? caught.message
    : caught?.message || "自动规划操作失败";
}

function validateSetup() {
  if (!props.workspace.plan) throw new Error("必须先确认 Novel Plan");
  if (props.workspace.plan.is_stale) {
    throw new Error("Novel Plan 已过期，请先刷新大纲");
  }
  const resolvedRange = planningRange(form.startChapter, form.chapterCount);
  if (
    props.workspace.arcs.some(
      (arc) =>
        Number(arc.volume_number) === Number(form.volumeNumber) &&
        Number(arc.arc_number) === Number(form.arcNumber),
    )
  ) {
    throw new Error("该卷号和弧号已经存在，请更换故事弧坐标");
  }
  const occupied = new Set(
    props.workspace.chapterPlans.map((item) => Number(item.chapter_number)),
  );
  for (
    let chapterNumber = resolvedRange.start;
    chapterNumber <= resolvedRange.end;
    chapterNumber += 1
  ) {
    if (occupied.has(chapterNumber)) {
      throw new Error(`第 ${chapterNumber} 章已经存在，请调整章节范围`);
    }
  }
  const volumeNumber = Number(form.volumeNumber);
  const arcNumber = Number(form.arcNumber);
  if (!Number.isInteger(volumeNumber) || volumeNumber < 1) {
    throw new Error("卷号必须是大于等于 1 的整数");
  }
  if (!Number.isInteger(arcNumber) || arcNumber < 1) {
    throw new Error("弧号必须是大于等于 1 的整数");
  }
  const targetWordCount = Number(form.targetWordCount);
  if (!Number.isInteger(targetWordCount) || targetWordCount < 500) {
    throw new Error("每章目标字数必须是大于等于 500 的整数");
  }
  return resolvedRange;
}

async function generateArcCandidate() {
  if (busy.value) return;
  busy.value = "generate-arc";
  try {
    const resolvedRange = validateSetup();
    const signal = beginGeneration("AI 正在准备 Story Arc 候选");
    const result = await api.generatePlanCandidate(
      props.novelId,
      {
        target: "story_arc",
        instruction: buildStoryArcInstruction({
          volumeNumber: Number(form.volumeNumber),
          arcNumber: Number(form.arcNumber),
          startChapter: resolvedRange.start,
          endChapter: resolvedRange.end,
        }),
        provider: props.provider,
        ...(props.model ? { model: props.model } : {}),
        use_memory: false,
        reasoning_effort: "medium",
        temperature: 0.2,
        max_tokens: 2600,
        volume_number: Number(form.volumeNumber),
        arc_number: Number(form.arcNumber),
      },
      { signal },
    );
    generated.value = result;
    candidateText.value = JSON.stringify(
      {
        ...result.candidate,
        target_chapter_start: resolvedRange.start,
        target_chapter_end: resolvedRange.end,
      },
      null,
      2,
    );
    step.value = "arc-candidate";
    announce("故事弧候选已生成，确认前不会持久化", "success");
  } catch (caught) {
    error.value = generationError(caught);
  } finally {
    stopGeneration();
    busy.value = "";
  }
}

function parseCandidate() {
  try {
    return JSON.parse(candidateText.value);
  } catch (caught) {
    throw new Error(`候选 JSON 无效：${caught.message}`);
  }
}

async function acceptArcCandidate() {
  if (!generated.value || busy.value) return;
  busy.value = "accept-arc";
  error.value = "";
  try {
    const result = await api.acceptPlanCandidate(
      props.novelId,
      plannerAcceptPayload(generated.value, parseCandidate()),
    );
    acceptedArc.value = result.story_arc;
    emit("refresh");
    currentChapterNumber.value = range.value.start;
    generated.value = null;
    candidateText.value = "";
    step.value = "chapter-pending";
    announce("故事弧已接受，正在准备第一章规划", "success");
    busy.value = "";
    await generateChapterCandidate();
  } catch (caught) {
    error.value = generationError(caught);
  } finally {
    if (busy.value === "accept-arc") busy.value = "";
  }
}

async function generateChapterCandidate() {
  if (busy.value || !acceptedArc.value || !range.value) return;
  busy.value = "generate-chapter";
  try {
    const signal = beginGeneration(
      `AI 正在准备第 ${currentChapterNumber.value} 章规划`,
    );
    const result = await api.generatePlanCandidate(
      props.novelId,
      {
        target: "chapter_plan",
        instruction: buildChapterInstruction({
          chapterNumber: currentChapterNumber.value,
          startChapter: range.value.start,
          endChapter: range.value.end,
          targetWordCount: Number(form.targetWordCount),
        }),
        provider: props.provider,
        ...(props.model ? { model: props.model } : {}),
        use_memory: false,
        reasoning_effort: "medium",
        temperature: 0.2,
        max_tokens: 2600,
        arc_id: acceptedArc.value.arc_id,
        chapter_number: currentChapterNumber.value,
      },
      { signal },
    );
    generated.value = result;
    candidateText.value = JSON.stringify(
      {
        ...result.candidate,
        target_word_count: Number(form.targetWordCount),
      },
      null,
      2,
    );
    step.value = "chapter-candidate";
    announce(
      `第 ${currentChapterNumber.value} 章候选已生成，确认前不会持久化`,
      "success",
    );
  } catch (caught) {
    error.value = generationError(caught);
  } finally {
    stopGeneration();
    busy.value = "";
  }
}

async function acceptChapterCandidate() {
  if (!generated.value || busy.value) return;
  busy.value = "accept-chapter";
  error.value = "";
  try {
    const result = await api.acceptPlanCandidate(
      props.novelId,
      plannerAcceptPayload(generated.value, parseCandidate()),
    );
    acceptedChapters.value.push(result.chapter_plan);
    emit("refresh");
    if (currentChapterNumber.value >= range.value.end) {
      generated.value = null;
      candidateText.value = "";
      step.value = "complete";
      announce("本轮故事弧和章节规划已全部接受", "success");
      return;
    }
    currentChapterNumber.value += 1;
    generated.value = null;
    candidateText.value = "";
    step.value = "chapter-pending";
    busy.value = "";
    await generateChapterCandidate();
  } catch (caught) {
    error.value = generationError(caught);
  } finally {
    if (busy.value === "accept-chapter") busy.value = "";
  }
}

function close() {
  if (busy.value.startsWith("generate")) {
    cancelGeneration();
    return;
  }
  if (busy.value) return;
  emit("close");
}

function finish(startProduction = false) {
  emit(
    "complete",
    planningCompletion({
      acceptedArc: acceptedArc.value,
      acceptedChapters: acceptedChapters.value,
      range: range.value,
      targetWordCount: Number(form.targetWordCount),
      startProduction,
    }),
  );
  emit("close");
}

watch(
  () => props.open,
  (open) => {
    if (open) reset();
  },
  { immediate: true },
);
watch(
  () => form.volumeNumber,
  (volumeNumber) => {
    if (step.value === "setup") {
      form.arcNumber = nextArcNumber(props.workspace.arcs, volumeNumber);
    }
  },
);
</script>

<template>
  <div v-if="open" class="modal-backdrop" @click.self="close">
    <section class="modal-card auto-planning-modal">
      <p class="eyebrow">REVIEWED AUTO PLANNING</p>
      <h2>自动规划向导</h2>
      <p>系统自动准备下一候选；每个 Story Arc 和 Chapter Plan 仍需你明确接受后才会保存。</p>

      <template v-if="step === 'setup'">
        <div class="modal-grid">
          <label>卷号<input v-model.number="form.volumeNumber" type="number" min="1" /></label>
          <label>弧号<input v-model.number="form.arcNumber" type="number" min="1" /></label>
          <label>起始章节<input v-model.number="form.startChapter" type="number" min="1" /></label>
          <label>本轮章节数<input v-model.number="form.chapterCount" type="number" min="1" max="200" /></label>
          <label>每章目标字数<input v-model.number="form.targetWordCount" type="number" min="500" max="100000" /></label>
        </div>
        <div v-if="range" class="planning-range-summary">
          <strong>本轮范围：第 {{ range.start }}—{{ range.end }} 章</strong>
          <span>先生成 1 个故事弧，再逐章准备 {{ range.count }} 个章节候选。</span>
        </div>
        <p v-if="error" class="inline-error" role="alert">{{ error }}</p>
        <div class="modal-actions">
          <button type="button" class="quiet-button" @click="close">关闭</button>
          <button type="button" class="primary-button" :disabled="busy !== ''" @click="generateArcCandidate">生成故事弧候选</button>
        </div>
      </template>

      <template v-else-if="step === 'arc-candidate'">
        <div class="wizard-progress"><strong>步骤 1 / 2 · 故事弧审核</strong><span>persisted = {{ generated?.persisted }}</span></div>
        <label class="editor-field candidate-json">Story Arc 候选 JSON
          <textarea v-model="candidateText" rows="20" spellcheck="false"></textarea>
        </label>
        <p v-if="error" class="inline-error" role="alert">{{ error }}</p>
        <div class="modal-actions">
          <button type="button" class="quiet-button" :disabled="busy !== ''" @click="step = 'setup'; generated = null; candidateText = ''; error = ''">返回配置</button>
          <button type="button" class="primary-button" :disabled="busy !== ''" @click="acceptArcCandidate">{{ busy === 'accept-arc' ? '接受中…' : '接受故事弧并继续' }}</button>
        </div>
      </template>

      <template v-else-if="step === 'chapter-candidate' || step === 'chapter-pending'">
        <div class="wizard-progress"><strong>步骤 2 / 2 · 第 {{ currentChapterNumber }} 章审核</strong><span>{{ progressLabel }}</span></div>
        <template v-if="generated">
          <label class="editor-field candidate-json">Chapter Plan 候选 JSON
            <textarea v-model="candidateText" rows="20" spellcheck="false"></textarea>
          </label>
        </template>
        <div v-else class="chapter-pending-copy">
          <strong>等待生成第 {{ currentChapterNumber }} 章候选</strong>
          <span>已经接受的 Story Arc 和此前章节不会被撤销或重复保存。</span>
        </div>
        <p v-if="error" class="inline-error" role="alert">{{ error }}</p>
        <div class="modal-actions">
          <button type="button" class="quiet-button" :disabled="busy !== ''" @click="generateChapterCandidate">{{ generated ? '重新生成本章' : '生成本章候选' }}</button>
          <button v-if="generated" type="button" class="primary-button" :disabled="busy !== ''" @click="acceptChapterCandidate">{{ busy === 'accept-chapter' ? '接受中…' : currentChapterNumber >= range.end ? '接受并完成' : '接受并生成下一章' }}</button>
        </div>
      </template>

      <template v-else-if="step === 'complete'">
        <div class="wizard-complete">
          <span>✓</span>
          <h3>本轮自动规划完成</h3>
          <p>已接受 1 个 Story Arc 和 {{ acceptedChapters.length }} 个 Chapter Plan。</p>
        </div>
        <div class="modal-actions wizard-complete-actions">
          <button type="button" class="quiet-button" @click="emit('close')">留在规划工作台</button>
          <button type="button" class="quiet-button" @click="finish(false)">仅进入章节生产</button>
          <button type="button" class="primary-button" @click="finish(true)">进入并启动本轮生产</button>
        </div>
      </template>

      <div v-if="busy.startsWith('generate')" class="wizard-generation" role="status">
        <strong>{{ stageMessage }}</strong>
        <span>已等待 {{ elapsed }} 秒</span>
        <button type="button" @click="cancelGeneration">取消生成</button>
      </div>
    </section>
  </div>
</template>
