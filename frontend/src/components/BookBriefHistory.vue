<script setup>
import { computed, reactive, ref, watch } from "vue";
import { api } from "../lib/api.js";
import { briefHistoryLoader, briefHistoryState } from "../lib/briefHistory.js";

const props = defineProps({ novelId: { type: String, required: true }, projectRevision: { type: Number, default: 0 } });
const open = ref(false);
const selected = ref(null);
const state = reactive(briefHistoryState());
const load = briefHistoryLoader(api, state);
const snapshot = computed(() => state.rows.find((row) => row.revision === selected.value));
watch([() => props.novelId, () => props.projectRevision, open], () => {
  selected.value = null;
  // Invalidate pending requests even while the panel is closed.
  load(open.value ? props.novelId : "", props.projectRevision);
});
</script>

<template>
  <section class="panel section-block">
    <div class="panel-heading">
      <div><p class="eyebrow">BOOK BRIEF HISTORY</p><h2>创作意图版本</h2></div>
      <button type="button" class="quiet-button" :aria-expanded="open" @click="open = !open">{{ open ? "收起" : "查看历史" }}</button>
    </div>
    <template v-if="open">
      <p>只读历史；内容变化才新增 Brief 版本。旧库迁移只记录当时可证实的基线，不补造过去。</p>
      <p v-if="state.error" class="inline-error" role="alert">{{ state.error }}</p>
      <p v-if="state.source && !state.error">当前 Project r{{ state.source.project_revision }} → Brief r{{ state.source.brief_revision }}</p>
      <p v-else-if="state.sourceUnavailable && !state.error">此 Project 版本的来源未记录，不能推定对应的 Brief。</p>
      <button type="button" class="quiet-button" :disabled="state.loading" @click="selected = null; load(novelId, projectRevision)">刷新历史</button>
      <p v-if="state.loading" role="status">正在读取…</p>
      <template v-if="!state.error">
        <div v-for="row in state.rows" :key="row.revision" class="arc-row">
          <button type="button" class="quiet-button" @click="selected = row.revision">Brief r{{ row.revision }}</button>
          <span>首次记录于 Project r{{ row.source_project_revision }} · {{ row.origin === "legacy_baseline" ? "旧库基线" : "内容记录" }}</span>
          <small>{{ row.created_at }}</small>
        </div>
        <button v-if="state.hasMore" type="button" class="quiet-button" :disabled="state.loading" @click="load(novelId, projectRevision, { append: true })">更早版本</button>
        <details v-if="snapshot" :key="snapshot.revision" open>
          <summary>Brief r{{ snapshot.revision }} 完整快照（只读）</summary>
          <pre class="brief-history-json">{{ JSON.stringify(snapshot.snapshot, null, 2) }}</pre>
          <small>内容 SHA-256：{{ snapshot.content_hash }}</small>
        </details>
        <p v-if="!state.loading && !state.rows.length">没有已记录的历史版本。</p>
      </template>
    </template>
  </section>
</template>

<style scoped>
.brief-history-json { white-space: pre-wrap; overflow-wrap: anywhere; max-height: 28rem; overflow-y: auto; }
</style>
