export function briefHistoryState() {
  return { rows: [], source: null, sourceUnavailable: false, loading: false, error: "", hasMore: false };
}

// A response for a previously selected project must never replace current history.
export function briefHistoryLoader(api, state) {
  let generation = 0;
  let context = "";
  return async function load(novelId, projectRevision, { append = false } = {}) {
    const key = JSON.stringify([novelId, projectRevision]);
    if (key !== context) append = false;
    context = key;
    const token = ++generation;
    const offset = append ? state.rows.length : 0;
    if (!append) Object.assign(state, briefHistoryState());
    if (!novelId || !projectRevision) return;
    state.loading = true;
    state.error = "";
    try {
      const [rows, source] = await Promise.all([
        api.listBookBriefRevisions(novelId, { limit: 20, offset }),
        api.getBookBriefSource(novelId, projectRevision).catch((error) => {
          if (error.status === 404) return null; // Unknown legacy revision: do not infer.
          throw error;
        }),
      ]);
      if (token !== generation) return;
      state.rows = append ? [...state.rows, ...rows] : rows;
      state.source = source;
      state.sourceUnavailable = source === null;
      state.hasMore = rows.length === 20;
    } catch (error) {
      if (token !== generation) return;
      state.error = error.message || "无法读取创作意图历史";
    } finally {
      if (token === generation) state.loading = false;
    }
  };
}
