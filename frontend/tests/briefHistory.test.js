import assert from "node:assert/strict";
import test from "node:test";
import { briefHistoryLoader, briefHistoryState } from "../src/lib/briefHistory.js";

test("Brief history keeps exact source mapping, appends pages, and resets on project changes", async () => {
  const state = briefHistoryState();
  const offsets = [];
  const load = briefHistoryLoader({
    listBookBriefRevisions: async (id, { offset }) => {
      offsets.push(offset);
      return offset ? [{ revision: 1 }] : Array.from({ length: 20 }, (_, i) => ({ revision: 21 - i }));
    },
    getBookBriefSource: async (id, projectRevision) => ({ project_revision: projectRevision, brief_revision: 21 }),
  }, state);
  await load("a", 50);
  assert.equal(state.source.brief_revision, 21);
  assert.equal(state.hasMore, true);
  await load("a", 50, { append: true });
  assert.equal(state.rows.length, 21);
  assert.equal(state.hasMore, false);
  await load("b", 1, { append: true });
  assert.deepEqual(offsets, [0, 20, 0]);
  assert.equal(state.rows.length, 20);
});

test("Unknown legacy Project source stays unknown, never inferred from history", async () => {
  const state = briefHistoryState();
  await briefHistoryLoader({
    listBookBriefRevisions: async () => [{ revision: 1 }],
    getBookBriefSource: async () => { throw Object.assign(new Error("missing"), { status: 404 }); },
  }, state)("a", 1);
  assert.equal(state.source, null);
  assert.equal(state.sourceUnavailable, true);
  assert.equal(state.error, "");
});

test("Missing migration/integrity errors are not treated as unknown legacy versions", async () => {
  const state = briefHistoryState();
  await briefHistoryLoader({
    listBookBriefRevisions: async () => [],
    getBookBriefSource: async () => { throw Object.assign(new Error("migration required"), { status: 409 }); },
  }, state)("a", 1);
  assert.equal(state.error, "migration required");
  assert.equal(state.sourceUnavailable, false);
  assert.equal(state.loading, false);
});

test("Late responses and errors cannot replace another project's history", async () => {
  const state = briefHistoryState();
  let finishOld;
  const oldRows = new Promise((resolve) => { finishOld = resolve; });
  const load = briefHistoryLoader({
    listBookBriefRevisions: async (id) => id === "old" ? oldRows : [{ revision: 9 }],
    getBookBriefSource: async (id) => ({ novel_id: id }),
  }, state);
  const old = load("old", 1);
  await load("new", 1);
  finishOld([{ revision: 1 }]);
  await old;
  assert.equal(state.source.novel_id, "new");
  assert.deepEqual(state.rows, [{ revision: 9 }]);
  assert.equal(state.loading, false);
});

test("Closing history invalidates outstanding requests and clears previous snapshots", async () => {
  const state = briefHistoryState();
  let rejectOld;
  const rows = new Promise((resolve, reject) => { rejectOld = reject; });
  const load = briefHistoryLoader({
    listBookBriefRevisions: async () => rows,
    getBookBriefSource: async () => ({}),
  }, state);
  const old = load("a", 1);
  await load("", 1);
  rejectOld(new Error("late failure"));
  await old;
  assert.deepEqual(state, briefHistoryState());
});
