import assert from "node:assert/strict";
import test from "node:test";

import { ApiError, api, request, setAccessToken } from "../src/lib/api.js";

test("request unwraps the standard backend envelope", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => (globalThis.fetch = originalFetch));
  globalThis.fetch = async (url, options) => {
    assert.equal(url, "/api/v1/novels?user_id=writer&limit=200");
    assert.equal(options.method, undefined);
    return new Response(
      JSON.stringify({ code: 0, message: "success", data: [{ novel_id: "n1" }] }),
      { status: 200, headers: { "Content-Type": "application/json" } },
    );
  };

  assert.deepEqual(await api.listProjects("writer"), [{ novel_id: "n1" }]);
});

test("Book Brief API uses the typed project intent route", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => (globalThis.fetch = originalFetch));
  const calls = [];
  globalThis.fetch = async (url, options = {}) => {
    calls.push({
      url,
      method: options.method,
      body: options.body ? JSON.parse(options.body) : null,
    });
    return new Response(
      JSON.stringify({
        data: {
          novel_id: "n1",
          project_revision: 2,
          is_ready_for_outline: true,
        },
      }),
      { status: 200 },
    );
  };

  await api.getBookBrief("n1");
  const updated = await api.updateBookBrief("n1", {
    expected_project_revision: 1,
    tones: ["冷峻"],
    additional_requirements: ["合理反转"],
  });

  assert.equal(updated.project_revision, 2);
  assert.deepEqual(calls, [
    {
      url: "/api/v1/novels/n1/book-brief",
      method: undefined,
      body: null,
    },
    {
      url: "/api/v1/novels/n1/book-brief",
      method: "PATCH",
      body: {
        expected_project_revision: 1,
        tones: ["冷峻"],
        additional_requirements: ["合理反转"],
      },
    },
  ]);
});

test("Book Brief history routes are read-only and paginated", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => (globalThis.fetch = originalFetch));
  const calls = [];
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, method: options.method, body: options.body });
    return new Response(JSON.stringify({ data: [] }), { status: 200 });
  };
  await api.listBookBriefRevisions("n1", { limit: 10, offset: 20 });
  await api.getBookBriefRevision("n1", 3);
  await api.getBookBriefSource("n1", 7);
  assert.deepEqual(calls.map((c) => c.url), [
    "/api/v1/novels/n1/book-brief/revisions?limit=10&offset=20",
    "/api/v1/novels/n1/book-brief/revisions/3",
    "/api/v1/novels/n1/book-brief/sources/7",
  ]);
  assert.ok(calls.every((c) => c.method === undefined && c.body === undefined));
});

test("book review and Edition APIs preserve snapshot freeze boundaries", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => (globalThis.fetch = originalFetch));
  const calls = [];
  globalThis.fetch = async (url, options = {}) => {
    calls.push({ url, method: options.method, body: options.body ? JSON.parse(options.body) : null });
    return new Response(JSON.stringify({ data: { edition_id: "e1", snapshot_token: "snap-1" } }), {
      status: options.method === "POST" ? 201 : 200,
      headers: { "Content-Type": "application/json" },
    });
  };

  await api.getBookReview("n1", 4);
  await api.listBookReviewFindings("n1", "snap-1");
  await api.updateBookReviewFinding("n1", "finding-1", {
    snapshot_token: "snap-1",
    expected_revision: 0,
    status: "acknowledged",
  });
  await api.listBookRevisionBranches("n1");
  await api.getBookRevisionBranch("n1", "branch-1");
  await api.getBookRevisionExecutionPlan("n1", "branch-1");
  await api.enqueueBookRevisionTask("n1", "branch-1", "task-1", {
    user_id: "u1",
    novel_id: "n1",
    instruction: "revise",
    chapter_plan_id: "cp-1",
    chapter_plan_revision: 3,
  }, { idempotencyKey: "task-key", priority: 2 });
  await api.createBookRevisionBranch("n1", {
    snapshot_token: "snap-1",
    expected_project_revision: 4,
    finding_ids: ["finding-1"],
    idempotency_key: "branch-1",
  });
  await api.listBookEditions("n1");
  await api.getBookEdition("n1", "e1");
  await api.createBookEdition("n1", { snapshot_token: "snap-1", expected_project_revision: 4 });
  assert.deepEqual(calls, [
    { url: "/api/v1/novels/n1/book-review?expected_project_revision=4", method: undefined, body: null },
    { url: "/api/v1/novels/n1/book-review/findings?snapshot_token=snap-1", method: undefined, body: null },
    { url: "/api/v1/novels/n1/book-review/findings/finding-1", method: "PATCH", body: { snapshot_token: "snap-1", expected_revision: 0, status: "acknowledged" } },
    { url: "/api/v1/novels/n1/book-review/revision-branches", method: undefined, body: null },
    { url: "/api/v1/novels/n1/book-review/revision-branches/branch-1", method: undefined, body: null },
    { url: "/api/v1/novels/n1/book-review/revision-branches/branch-1/execution-plan", method: undefined, body: null },
    { url: "/api/v1/novels/n1/book-review/revision-branches/branch-1/tasks/task-1/enqueue", method: "POST", body: { user_id: "u1", novel_id: "n1", instruction: "revise", chapter_plan_id: "cp-1", chapter_plan_revision: 3 } },
    { url: "/api/v1/novels/n1/book-review/revision-branches", method: "POST", body: { snapshot_token: "snap-1", expected_project_revision: 4, finding_ids: ["finding-1"], idempotency_key: "branch-1" } },
    { url: "/api/v1/novels/n1/editions?limit=100", method: undefined, body: null },
    { url: "/api/v1/novels/n1/editions/e1", method: undefined, body: null },
    { url: "/api/v1/novels/n1/editions", method: "POST", body: { snapshot_token: "snap-1", expected_project_revision: 4 } },
  ]);
});

test("Arc Review API carries the optimistic Arc revision guard", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => (globalThis.fetch = originalFetch));
  globalThis.fetch = async (url) => {
    assert.equal(url, "/api/v1/novels/n1/arcs/a1/review?expected_arc_revision=3");
    return new Response(JSON.stringify({ data: { status: "review_required" } }), {
      status: 200,
    });
  };

  assert.deepEqual(await api.getArcReview("n1", "a1", 3), {
    status: "review_required",
  });
});

test("Blueprint API keeps generation and aggregate acceptance explicit", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => (globalThis.fetch = originalFetch));
  const calls = [];
  globalThis.fetch = async (url, options = {}) => {
    calls.push({
      url,
      method: options.method,
      idempotencyKey: options.headers.get("Idempotency-Key"),
      body: options.body ? JSON.parse(options.body) : null,
    });
    const data = url.endsWith("/runs")
      ? { run: { run_id: "bp-1", revision: 1 }, deduplicated: false }
      : { run_id: "bp-1", revision: 2 };
    return new Response(JSON.stringify({ data }), { status: 200 });
  };

  const created = await api.createBlueprintRun(
    "n1",
    { user_id: "writer", instruction: "完整大纲" },
    { idempotencyKey: "blueprint-n1-r2" },
  );
  await api.resumeBlueprintRun("n1", created.run.run_id, {
    user_id: "writer",
    expected_revision: 1,
  });
  await api.updateBlueprintRunCandidate("n1", created.run.run_id, {
    user_id: "writer",
    expected_revision: 2,
    novel_plan: { story_premise: "修订后" },
    edit_summary: "作者修订",
  });
  await api.revalidateBlueprintRun("n1", created.run.run_id, {
    user_id: "writer",
    expected_revision: 3,
  });
  await api.acceptBlueprintRun("n1", created.run.run_id, {
    user_id: "writer",
    expected_revision: 4,
    confirm_unresolved_requirements: true,
  });

  assert.deepEqual(calls, [
    {
      url: "/api/v1/novels/n1/blueprints/runs",
      method: "POST",
      idempotencyKey: "blueprint-n1-r2",
      body: { user_id: "writer", instruction: "完整大纲" },
    },
    {
      url: "/api/v1/novels/n1/blueprints/runs/bp-1/resume",
      method: "POST",
      idempotencyKey: null,
      body: { user_id: "writer", expected_revision: 1 },
    },
    {
      url: "/api/v1/novels/n1/blueprints/runs/bp-1/candidate",
      method: "PATCH",
      idempotencyKey: null,
      body: {
        user_id: "writer",
        expected_revision: 2,
        novel_plan: { story_premise: "修订后" },
        edit_summary: "作者修订",
      },
    },
    {
      url: "/api/v1/novels/n1/blueprints/runs/bp-1/revalidate",
      method: "POST",
      idempotencyKey: null,
      body: { user_id: "writer", expected_revision: 3 },
    },
    {
      url: "/api/v1/novels/n1/blueprints/runs/bp-1/accept",
      method: "POST",
      idempotencyKey: null,
      body: {
        user_id: "writer",
        expected_revision: 4,
        confirm_unresolved_requirements: true,
      },
    },
  ]);
});

test("Blueprint API lists, reads, and cancels owner-scoped runs", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => (globalThis.fetch = originalFetch));
  const calls = [];
  globalThis.fetch = async (url, options = {}) => {
    calls.push({
      url,
      method: options.method,
      body: options.body ? JSON.parse(options.body) : null,
    });
    const data = url.includes("?user_id=writer&limit=2")
      ? [{ run_id: "bp-1" }]
      : { run_id: "bp-1", status: "cancelled" };
    return new Response(JSON.stringify({ data }), { status: 200 });
  };

  const listed = await api.listBlueprintRuns("n1", "writer", { limit: 2 });
  const detail = await api.getBlueprintRun("n1", "bp-1", "writer");
  const cancelled = await api.cancelBlueprintRun("n1", "bp-1", {
    user_id: "writer",
    expected_revision: 4,
  });

  assert.equal(listed[0].run_id, "bp-1");
  assert.equal(detail.run_id, "bp-1");
  assert.equal(cancelled.status, "cancelled");
  assert.deepEqual(calls, [
    {
      url: "/api/v1/novels/n1/blueprints/runs?user_id=writer&limit=2",
      method: undefined,
      body: null,
    },
    {
      url: "/api/v1/novels/n1/blueprints/runs/bp-1?user_id=writer",
      method: undefined,
      body: null,
    },
    {
      url: "/api/v1/novels/n1/blueprints/runs/bp-1/cancel",
      method: "POST",
      body: { user_id: "writer", expected_revision: 4 },
    },
  ]);
});

test("Blueprint full-book acceptance uses the recoverable aggregate route", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => (globalThis.fetch = originalFetch));
  globalThis.fetch = async (url, options = {}) => {
    assert.equal(
      url,
      "/api/v1/novels/n1/blueprints/runs/bp-1/accept-full-book",
    );
    assert.equal(options.method, "POST");
    assert.deepEqual(JSON.parse(options.body), {
      user_id: "writer",
      expected_revision: 12,
      confirm_unresolved_requirements: true,
      lease_seconds: 900,
    });
    return new Response(
      JSON.stringify({
        data: {
          run: { run_id: "bp-1", full_book_acceptance_complete: true },
          accepted_story_arc_count: 5,
          accepted_chapter_plan_count: 40,
          persisted: true,
        },
      }),
      { status: 200 },
    );
  };

  const result = await api.acceptBlueprintFullBook("n1", "bp-1", {
    user_id: "writer",
    expected_revision: 12,
    confirm_unresolved_requirements: true,
    lease_seconds: 900,
  });
  assert.equal(result.run.full_book_acceptance_complete, true);
  assert.equal(result.accepted_chapter_plan_count, 40);
});

test("Blueprint planning candidate history supports diff, edit, and restore", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => (globalThis.fetch = originalFetch));
  const calls = [];
  globalThis.fetch = async (url, options = {}) => {
    calls.push({
      url,
      method: options.method,
      body: options.body ? JSON.parse(options.body) : null,
    });
    return new Response(JSON.stringify({ data: {} }), { status: 200 });
  };

  await api.listBlueprintArcCandidateHistory("n1", "bp-1", 1, 2, "writer", {
    compilationRevision: 3,
  });
  await api.diffBlueprintArcCandidateRevisions("n1", "bp-1", 1, 2, "writer", {
    compilationRevision: 3,
    fromCandidateRevision: 1,
    toCandidateRevision: 2,
    maxChanges: 80,
  });
  await api.updateBlueprintArcCandidate("n1", "bp-1", 1, 2, 3, {
    user_id: "writer",
    expected_revision: 9,
    candidate: { title: "第二弧" },
    edit_summary: "修订",
  });
  await api.restoreBlueprintArcCandidateRevision(
    "n1",
    "bp-1",
    1,
    2,
    1,
    3,
    { user_id: "writer", expected_revision: 10, edit_summary: "恢复" },
  );
  await api.listBlueprintChapterCandidateHistory("n1", "bp-1", 7, "writer", {
    compilationRevision: 3,
  });
  await api.diffBlueprintChapterCandidateRevisions("n1", "bp-1", 7, "writer", {
    compilationRevision: 3,
    fromCandidateRevision: 2,
    toCandidateRevision: 3,
    maxChanges: 90,
  });
  await api.updateBlueprintChapterCandidate("n1", "bp-1", 7, 3, {
    user_id: "writer",
    expected_revision: 11,
    candidate: { title: "第七章" },
    edit_summary: "修订",
  });
  await api.restoreBlueprintChapterCandidateRevision(
    "n1",
    "bp-1",
    7,
    2,
    3,
    { user_id: "writer", expected_revision: 12, edit_summary: "恢复" },
  );

  assert.deepEqual(calls, [
    {
      url: "/api/v1/novels/n1/blueprints/runs/bp-1/candidate/story-arcs/1/2/revisions?user_id=writer&compilation_revision=3",
      method: undefined,
      body: null,
    },
    {
      url: "/api/v1/novels/n1/blueprints/runs/bp-1/candidate/story-arcs/1/2/revisions/diff?user_id=writer&compilation_revision=3&from_candidate_revision=1&to_candidate_revision=2&max_changes=80",
      method: undefined,
      body: null,
    },
    {
      url: "/api/v1/novels/n1/blueprints/runs/bp-1/candidate/story-arcs/1/2?compilation_revision=3",
      method: "PATCH",
      body: {
        user_id: "writer",
        expected_revision: 9,
        candidate: { title: "第二弧" },
        edit_summary: "修订",
      },
    },
    {
      url: "/api/v1/novels/n1/blueprints/runs/bp-1/candidate/story-arcs/1/2/revisions/1/restore?compilation_revision=3",
      method: "POST",
      body: { user_id: "writer", expected_revision: 10, edit_summary: "恢复" },
    },
    {
      url: "/api/v1/novels/n1/blueprints/runs/bp-1/candidate/chapters/7/revisions?user_id=writer&compilation_revision=3",
      method: undefined,
      body: null,
    },
    {
      url: "/api/v1/novels/n1/blueprints/runs/bp-1/candidate/chapters/7/revisions/diff?user_id=writer&compilation_revision=3&from_candidate_revision=2&to_candidate_revision=3&max_changes=90",
      method: undefined,
      body: null,
    },
    {
      url: "/api/v1/novels/n1/blueprints/runs/bp-1/candidate/chapters/7?compilation_revision=3",
      method: "PATCH",
      body: {
        user_id: "writer",
        expected_revision: 11,
        candidate: { title: "第七章" },
        edit_summary: "修订",
      },
    },
    {
      url: "/api/v1/novels/n1/blueprints/runs/bp-1/candidate/chapters/7/revisions/2/restore?compilation_revision=3",
      method: "POST",
      body: { user_id: "writer", expected_revision: 12, edit_summary: "恢复" },
    },
  ]);
});

test("Blueprint candidate history exposes list, detail, diff, and restore", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => (globalThis.fetch = originalFetch));
  const calls = [];
  globalThis.fetch = async (url, options = {}) => {
    calls.push({
      url,
      method: options.method,
      body: options.body ? JSON.parse(options.body) : null,
    });
    return new Response(JSON.stringify({ data: {} }), { status: 200 });
  };

  await api.listBlueprintCandidateRevisions("n1", "bp-1", "writer", {
    limit: 20,
  });
  await api.getBlueprintAcceptanceImpact("n1", "bp-1", "writer");
  await api.compileBlueprintFullBook("n1", "bp-1", "writer", {
    preferredArcChapterCount: 8,
    fallbackChapterWordCount: 3200,
    toleranceRatio: 0.05,
  });
  await api.saveBlueprintFullBookCompilation("n1", "bp-1", {
    user_id: "writer",
    expected_revision: 7,
    preferred_arc_chapter_count: 8,
    fallback_chapter_word_count: 3200,
    tolerance_ratio: 0.05,
  });
  await api.listBlueprintArcCandidates("n1", "bp-1", "writer", {
    compilationRevision: 2,
  });
  await api.generateBlueprintArcCandidateBatch("n1", "bp-1", {
    user_id: "writer",
    expected_revision: 8,
    max_items: 3,
    retry_failed: true,
    instruction: "",
    lease_seconds: 900,
  });
  await api.listBlueprintChapterCandidates("n1", "bp-1", "writer", {
    compilationRevision: 2,
  });
  await api.generateBlueprintChapterCandidateBatch("n1", "bp-1", {
    user_id: "writer",
    expected_revision: 10,
    max_items: 5,
    retry_failed: true,
    instruction: "",
    lease_seconds: 900,
  });
  await api.validateBlueprintFullBook("n1", "bp-1", "writer");
  await api.runBlueprintCoverageAdvisory("n1", "bp-1", {
    user_id: "writer",
    similarity_threshold: 0.72,
    max_evidence_strings: 300,
    max_matches_per_requirement: 3,
  });
  await api.runBlueprintCriticAdvisory("n1", "bp-1", {
    user_id: "writer",
    scope: "full_book",
  });
  await api.getBlueprintCandidateRevision("n1", "bp-1", 2, "writer");
  await api.diffBlueprintCandidateRevisions(
    "n1",
    "bp-1",
    "writer",
    1,
    3,
    { maxChanges: 80 },
  );
  await api.restoreBlueprintCandidateRevision("n1", "bp-1", 2, {
    user_id: "writer",
    expected_revision: 7,
    edit_summary: "恢复首版",
  });

  assert.deepEqual(calls, [
    {
      url: "/api/v1/novels/n1/blueprints/runs/bp-1/candidate/revisions?user_id=writer&limit=20",
      method: undefined,
      body: null,
    },
    {
      url: "/api/v1/novels/n1/blueprints/runs/bp-1/candidate/impact?user_id=writer",
      method: undefined,
      body: null,
    },
    {
      url: "/api/v1/novels/n1/blueprints/runs/bp-1/candidate/full-book-compilation?user_id=writer&preferred_arc_chapter_count=8&fallback_chapter_word_count=3200&tolerance_ratio=0.05",
      method: undefined,
      body: null,
    },
    {
      url: "/api/v1/novels/n1/blueprints/runs/bp-1/candidate/full-book-compilation",
      method: "POST",
      body: {
        user_id: "writer",
        expected_revision: 7,
        preferred_arc_chapter_count: 8,
        fallback_chapter_word_count: 3200,
        tolerance_ratio: 0.05,
      },
    },
    {
      url: "/api/v1/novels/n1/blueprints/runs/bp-1/candidate/story-arcs?user_id=writer&compilation_revision=2",
      method: undefined,
      body: null,
    },
    {
      url: "/api/v1/novels/n1/blueprints/runs/bp-1/candidate/story-arcs/generate-batch",
      method: "POST",
      body: {
        user_id: "writer",
        expected_revision: 8,
        max_items: 3,
        retry_failed: true,
        instruction: "",
        lease_seconds: 900,
      },
    },
    {
      url: "/api/v1/novels/n1/blueprints/runs/bp-1/candidate/chapters?user_id=writer&compilation_revision=2",
      method: undefined,
      body: null,
    },
    {
      url: "/api/v1/novels/n1/blueprints/runs/bp-1/candidate/chapters/generate-batch",
      method: "POST",
      body: {
        user_id: "writer",
        expected_revision: 10,
        max_items: 5,
        retry_failed: true,
        instruction: "",
        lease_seconds: 900,
      },
    },
    {
      url: "/api/v1/novels/n1/blueprints/runs/bp-1/candidate/full-book-validation?user_id=writer",
      method: undefined,
      body: null,
    },
    {
      url: "/api/v1/novels/n1/blueprints/runs/bp-1/candidate/coverage-advisory",
      method: "POST",
      body: {
        user_id: "writer",
        similarity_threshold: 0.72,
        max_evidence_strings: 300,
        max_matches_per_requirement: 3,
      },
    },
    {
      url: "/api/v1/novels/n1/blueprints/runs/bp-1/candidate/critic-advisory",
      method: "POST",
      body: { user_id: "writer", scope: "full_book" },
    },
    {
      url: "/api/v1/novels/n1/blueprints/runs/bp-1/candidate/revisions/2?user_id=writer",
      method: undefined,
      body: null,
    },
    {
      url: "/api/v1/novels/n1/blueprints/runs/bp-1/candidate/revisions/diff?user_id=writer&from_candidate_revision=1&to_candidate_revision=3&max_changes=80",
      method: undefined,
      body: null,
    },
    {
      url: "/api/v1/novels/n1/blueprints/runs/bp-1/candidate/revisions/2/restore",
      method: "POST",
      body: {
        user_id: "writer",
        expected_revision: 7,
        edit_summary: "恢复首版",
      },
    },
  ]);
});

test("provider catalog requests a bounded availability probe", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => (globalThis.fetch = originalFetch));
  globalThis.fetch = async (url) => {
    assert.equal(url, "/api/v1/providers?probe=true&timeout_ms=2500");
    return new Response(
      JSON.stringify({ data: { providers: ["qwen_local"], catalog: [], probed: true } }),
      { status: 200 },
    );
  };

  const result = await api.listProviders({ probe: true, timeoutMs: 2500 });
  assert.equal(result.probed, true);
});

test("ephemeral provider test sends configuration only in the request body", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => (globalThis.fetch = originalFetch));
  globalThis.fetch = async (url, options) => {
    assert.equal(url, "/api/v1/providers/test");
    assert.equal(options.method, "POST");
    assert.deepEqual(JSON.parse(options.body), {
      protocol: "openai_compatible",
      base_url: "https://provider.example.test/v1",
      api_key: "session-only",
      model: "writer-test",
      timeout_ms: 8000,
    });
    return new Response(
      JSON.stringify({ data: { ok: true, model: "writer-test" } }),
      { status: 200 },
    );
  };

  const result = await api.testProvider({
    protocol: "openai_compatible",
    base_url: "https://provider.example.test/v1",
    api_key: "session-only",
    model: "writer-test",
    timeout_ms: 8000,
  });
  assert.equal(result.ok, true);
});

test("Story Bible candidate generation and acceptance use review-only routes", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => (globalThis.fetch = originalFetch));
  const calls = [];
  globalThis.fetch = async (url, options) => {
    calls.push({ url, method: options.method, body: JSON.parse(options.body) });
    const data = url.endsWith("/generate")
      ? {
          candidate: { world: {}, characters: [], themes: ["责任"] },
          source_revisions: { project_revision: 1, story_bible_revision: 1 },
          persisted: false,
        }
      : url.endsWith("/entities/align")
        ? { story_bible: { revision: 3 }, changed: true }
        : { persisted: true, story_bible: { revision: 2 } };
    return new Response(
      JSON.stringify({
        data,
      }),
      { status: 200 },
    );
  };

  const generated = await api.generateStoryBibleCandidate("n1", {
    instruction: "根据主题生成故事圣经",
  });
  assert.equal(generated.persisted, false);
  const accepted = await api.acceptStoryBibleCandidate("n1", {
    candidate: generated.candidate,
    source_revisions: generated.source_revisions,
  });
  assert.equal(accepted.persisted, true);
  const aligned = await api.alignStoryBibleEntities("n1", {
    expected_revision: accepted.story_bible.revision,
    create_missing: true,
  });
  assert.equal(aligned.changed, true);
  assert.deepEqual(
    calls.map(({ url, method }) => ({ url, method })),
    [
      {
        url: "/api/v1/novels/n1/story-bible/generate",
        method: "POST",
      },
      {
        url: "/api/v1/novels/n1/story-bible/accept",
        method: "POST",
      },
      {
        url: "/api/v1/novels/n1/story-bible/entities/align",
        method: "POST",
      },
    ],
  );
});

test("request serializes mutation bodies as JSON", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => (globalThis.fetch = originalFetch));
  globalThis.fetch = async (url, options) => {
    assert.equal(url, "/api/v1/novels/n1/manuscript/chapters/import-workflow");
    assert.equal(options.method, "POST");
    assert.match(options.headers.get("Content-Type"), /application\/json/);
    assert.deepEqual(JSON.parse(options.body), {
      workflow_run_id: "run1",
      expected_manuscript_revision: null,
    });
    return new Response(JSON.stringify({ data: { deduplicated: false } }), {
      status: 201,
    });
  };

  assert.deepEqual(await api.importWorkflow("n1", "run1"), {
    deduplicated: false,
  });
});

test("workflow re-import carries manuscript optimistic revision", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => (globalThis.fetch = originalFetch));
  globalThis.fetch = async (_url, options) => {
    assert.equal(JSON.parse(options.body).expected_manuscript_revision, 4);
    return new Response(JSON.stringify({ data: { deduplicated: true } }), {
      status: 200,
    });
  };

  assert.deepEqual(await api.importWorkflow("n1", "run1", 4), {
    deduplicated: true,
  });
});

test("async workflow submission carries queue headers and grounded payload", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => (globalThis.fetch = originalFetch));
  globalThis.fetch = async (url, options) => {
    assert.equal(url, "/api/v1/workflows/chapter/runs/async");
    assert.equal(options.headers.get("Idempotency-Key"), "ui-key");
    assert.equal(options.headers.get("X-Workflow-Priority"), "7");
    assert.equal(JSON.parse(options.body).chapter_plan_revision, 3);
    return new Response(
      JSON.stringify({ data: { run: { run_id: "run-ui" }, job: {} } }),
      { status: 202 },
    );
  };

  const result = await api.enqueueWorkflow(
    { chapter_plan_id: "cp-1", chapter_plan_revision: 3 },
    { idempotencyKey: "ui-key", priority: 7 },
  );
  assert.equal(result.run.run_id, "run-ui");
});

test("workflow resume sends review budget overrides", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => (globalThis.fetch = originalFetch));
  globalThis.fetch = async (url, options) => {
    assert.equal(url, "/api/v1/workflows/runs/run-1/resume");
    assert.equal(options.method, "POST");
    assert.deepEqual(JSON.parse(options.body), {
      request_overrides: {
        review_max_tokens: 3600,
        review_retry_attempts: 1,
      },
    });
    return new Response(
      JSON.stringify({ data: { run_id: "run-2", parent_run_id: "run-1" } }),
      { status: 200 },
    );
  };

  const result = await api.resumeWorkflow("run-1", {
    review_max_tokens: 3600,
    review_retry_attempts: 1,
  });
  assert.equal(result.parent_run_id, "run-1");
});

test("workflow cancellation targets the selected workflow run", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => (globalThis.fetch = originalFetch));
  globalThis.fetch = async (url, options) => {
    assert.equal(url, "/api/v1/workflows/runs/run-1/cancel");
    assert.equal(options.method, "POST");
    return new Response(
      JSON.stringify({
        data: {
          run: { run_id: "run-1", execution_status: "cancelling" },
          job: { queue_status: "cancelling" },
        },
      }),
      { status: 200 },
    );
  };

  const result = await api.cancelWorkflow("run-1");
  assert.equal(result.run.run_id, "run-1");
  assert.equal(result.job.queue_status, "cancelling");
});

test("reviewed auto planning starts a range-scoped orchestration", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => (globalThis.fetch = originalFetch));
  globalThis.fetch = async (url, options) => {
    assert.equal(url, "/api/v1/novels/n1/orchestrations");
    assert.equal(options.method, "POST");
    assert.equal(options.headers.get("Idempotency-Key"), "auto-planning:n1:arc-7:8-9");
    assert.deepEqual(JSON.parse(options.body), {
      user_id: "writer",
      arc_ids: ["arc-7"],
      start_chapter_number: 8,
      end_chapter_number: 9,
    });
    return new Response(
      JSON.stringify({
        data: {
          orchestration: { orchestration_id: "book-run-1" },
          deduplicated: false,
        },
      }),
      { status: 201 },
    );
  };

  const result = await api.createOrchestration(
    "n1",
    {
      user_id: "writer",
      arc_ids: ["arc-7"],
      start_chapter_number: 8,
      end_chapter_number: 9,
    },
    "auto-planning:n1:arc-7:8-9",
  );
  assert.equal(result.orchestration.orchestration_id, "book-run-1");
});

test("candidate rejection retries orchestration with optimistic revision", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => (globalThis.fetch = originalFetch));
  globalThis.fetch = async (url, options) => {
    assert.equal(url, "/api/v1/novels/n1/orchestrations/book-1/retry");
    assert.equal(options.method, "POST");
    assert.deepEqual(JSON.parse(options.body), { expected_revision: 22 });
    return new Response(
      JSON.stringify({ data: { status: "waiting_for_workflow", revision: 23 } }),
      { status: 200 },
    );
  };

  const result = await api.controlOrchestration("n1", "book-1", "retry", 22);
  assert.equal(result.status, "waiting_for_workflow");
  assert.equal(result.revision, 23);
});

test("orchestration detail uses the novel-scoped detail route", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => (globalThis.fetch = originalFetch));
  globalThis.fetch = async (url, options) => {
    assert.equal(url, "/api/v1/novels/n1/orchestrations/book-1");
    assert.equal(options.method, undefined);
    return new Response(JSON.stringify({ data: { orchestration_id: "book-1", steps: [] } }), {
      status: 200,
    });
  };
  const result = await api.getOrchestration("n1", "book-1");
  assert.equal(result.orchestration_id, "book-1");
});

test("orchestration recovery assessment is read-only and revision-bound", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => (globalThis.fetch = originalFetch));
  globalThis.fetch = async (url, options) => {
    assert.equal(
      url,
      "/api/v1/novels/n1/orchestrations/book-1/recovery?expected_revision=23",
    );
    assert.equal(options.method, undefined);
    return new Response(
      JSON.stringify({
        data: {
          status: "blocked_by_review",
          orchestration_revision: 23,
          recommended_action: "accept_candidate",
        },
      }),
      { status: 200 },
    );
  };

  const result = await api.getOrchestrationRecovery("n1", "book-1", 23);
  assert.equal(result.status, "blocked_by_review");
  assert.equal(result.recommended_action, "accept_candidate");
});

test("book revision post-acceptance assessment is read-only", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => (globalThis.fetch = originalFetch));
  globalThis.fetch = async (url, options) => {
    assert.equal(
      url,
      "/api/v1/novels/n1/book-review/revision-branches/branch-1/post-acceptance-assessment",
    );
    assert.equal(options.method, undefined);
    return new Response(
      JSON.stringify({
        data: {
          status: "recheck_required",
          branch_id: "branch-1",
          branch_candidate_accepted_chapter_numbers: [3],
          story_state_replay_from_chapter: 3,
          story_state_replay_required: true,
        },
      }),
      { status: 200 },
    );
  };

  const result = await api.getBookRevisionPostAcceptanceAssessment(
    "n1",
    "branch-1",
  );
  assert.equal(result.status, "recheck_required");
  assert.deepEqual(result.branch_candidate_accepted_chapter_numbers, [3]);
  assert.equal(result.story_state_replay_required, true);
});

test("book revision continuity recheck report uses a branch-scoped read-only route", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => (globalThis.fetch = originalFetch));
  globalThis.fetch = async (url, options) => {
    assert.equal(
      url,
      "/api/v1/novels/n1/book-review/revision-branches/branch-1/post-acceptance-assessment/continuity-recheck",
    );
    assert.equal(options.method, undefined);
    return new Response(
      JSON.stringify({
        data: {
          status: "review_required",
          checked_chapter_numbers: [1, 2],
          finding_count: 1,
          report_digest: "b".repeat(64),
        },
      }),
      { status: 200 },
    );
  };

  const result = await api.getBookRevisionContinuityRecheckReport(
    "n1",
    "branch-1",
  );
  assert.equal(result.status, "review_required");
  assert.deepEqual(result.checked_chapter_numbers, [1, 2]);
  assert.equal(result.finding_count, 1);
});

test("book revision action plan uses a branch-scoped read-only route", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => (globalThis.fetch = originalFetch));
  globalThis.fetch = async (url, options) => {
    assert.equal(
      url,
      "/api/v1/novels/n1/book-review/revision-branches/branch-1/post-acceptance-assessment/action-plan",
    );
    assert.equal(options.method, undefined);
    return new Response(
      JSON.stringify({
        data: {
          status: "ready",
          assessment_digest: "a".repeat(64),
          plan_digest: "b".repeat(64),
          steps: [
            { sequence: 1, action: "retry_fact_projection", status: "ready" },
          ],
        },
      }),
      { status: 200 },
    );
  };

  const result = await api.getBookRevisionAssessmentActionPlan("n1", "branch-1");
  assert.equal(result.status, "ready");
  assert.equal(result.steps[0].action, "retry_fact_projection");
  assert.equal(result.plan_digest, "b".repeat(64));
});

test("book revision assessment actions carry the frozen digest and remain explicit", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => (globalThis.fetch = originalFetch));
  let calls = 0;
  globalThis.fetch = async (url, options) => {
    calls += 1;
    assert.equal(
      url,
      "/api/v1/novels/n1/book-review/revision-branches/branch-1/post-acceptance-assessment/actions",
    );
    assert.equal(options.method, "POST");
    assert.deepEqual(JSON.parse(options.body), {
      assessment_digest: "a".repeat(64),
      action: "retry_fact_projection",
      idempotency_key: "action-1",
    });
    return new Response(JSON.stringify({ data: { status: "completed", action: "retry_fact_projection" } }), { status: 202 });
  };
  const result = await api.executeBookRevisionAssessmentAction("n1", "branch-1", {
    assessment_digest: "a".repeat(64),
    action: "retry_fact_projection",
    idempotency_key: "action-1",
  });
  assert.equal(result.status, "completed");
  assert.equal(calls, 1);
});

test("book revision assessment batch binds the plan digest and explicit confirmation", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => (globalThis.fetch = originalFetch));
  globalThis.fetch = async (url, options) => {
    assert.equal(
      url,
      "/api/v1/novels/n1/book-review/revision-branches/branch-1/post-acceptance-assessment/action-plan/execute",
    );
    assert.equal(options.method, "POST");
    assert.deepEqual(JSON.parse(options.body), {
      assessment_digest: "a".repeat(64),
      plan_digest: "b".repeat(64),
      actions: ["retry_fact_projection", "refresh_book_review"],
      idempotency_key: "batch-1",
      confirm_plan: true,
    });
    return new Response(
      JSON.stringify({ data: { status: "completed", plan_digest: "b".repeat(64) } }),
      { status: 202 },
    );
  };
  const result = await api.executeBookRevisionAssessmentBatch("n1", "branch-1", {
    assessment_digest: "a".repeat(64),
    plan_digest: "b".repeat(64),
    actions: ["retry_fact_projection", "refresh_book_review"],
    idempotency_key: "batch-1",
    confirm_plan: true,
  });
  assert.equal(result.status, "completed");
});

test("book revision dedicated authorization routes preserve scope and lifecycle", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => (globalThis.fetch = originalFetch));
  const calls = [];
  globalThis.fetch = async (url, options) => {
    calls.push({ url, method: options.method, body: options.body ? JSON.parse(options.body) : null });
    return new Response(
      JSON.stringify({
        data: url.endsWith("authorized-execute")
          ? { status: "completed", execution_mode: "authorized" }
          : url.includes("authorizations?limit=")
            ? [{ authorization_id: "authorization-1", status: "active" }]
            : { authorization_id: "authorization-1", revision: 1, status: "active" },
      }),
      { status: url.endsWith("authorized-execute") ? 202 : 200 },
    );
  };
  const createPayload = {
    assessment_digest: "a".repeat(64),
    plan_digest: "b".repeat(64),
    actions: ["retry_fact_projection"],
    expires_at: "2026-08-28T12:00:00Z",
    idempotency_key: "authorization-create",
  };
  await api.createBookRevisionActionAuthorization("n1", "branch-1", createPayload);
  await api.listBookRevisionActionAuthorizations("n1", "branch-1", 20);
  await api.revokeBookRevisionActionAuthorization(
    "n1",
    "branch-1",
    "authorization-1",
    { expected_revision: 1, idempotency_key: "authorization-revoke", reason: "author_revoked" },
  );
  const execution = await api.executeAuthorizedBookRevisionAssessmentBatch(
    "n1",
    "branch-1",
    {
      authorization_id: "authorization-1",
      authorization_revision: 1,
      assessment_digest: "a".repeat(64),
      plan_digest: "b".repeat(64),
      actions: ["retry_fact_projection"],
      idempotency_key: "authorization-execute",
    },
  );
  assert.equal(execution.execution_mode, "authorized");
  assert.deepEqual(calls, [
    {
      url: "/api/v1/novels/n1/book-review/revision-branches/branch-1/post-acceptance-assessment/action-plan/authorizations",
      method: "POST",
      body: createPayload,
    },
    {
      url: "/api/v1/novels/n1/book-review/revision-branches/branch-1/post-acceptance-assessment/action-plan/authorizations?limit=20",
      method: undefined,
      body: null,
    },
    {
      url: "/api/v1/novels/n1/book-review/revision-branches/branch-1/post-acceptance-assessment/action-plan/authorizations/authorization-1/revoke",
      method: "POST",
      body: { expected_revision: 1, idempotency_key: "authorization-revoke", reason: "author_revoked" },
    },
    {
      url: "/api/v1/novels/n1/book-review/revision-branches/branch-1/post-acceptance-assessment/action-plan/authorized-execute",
      method: "POST",
      body: {
        authorization_id: "authorization-1",
        authorization_revision: 1,
        assessment_digest: "a".repeat(64),
        plan_digest: "b".repeat(64),
        actions: ["retry_fact_projection"],
        idempotency_key: "authorization-execute",
      },
    },
  ]);
});

test("book revision coordinator routes preserve durable one-step scope", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => (globalThis.fetch = originalFetch));
  const calls = [];
  globalThis.fetch = async (url, options) => {
    calls.push({ url, method: options.method, body: options.body ? JSON.parse(options.body) : null });
    const isList = url.includes("coordinators?limit=");
    return new Response(JSON.stringify({ data: isList ? [] : { coordinator_id: "coordinator-1", revision: 2, status: "ready" } }), { status: url.endsWith("coordinators") ? 201 : url.endsWith("advance") ? 202 : 200 });
  };
  const startPayload = {
    authorization_id: "authorization-1",
    authorization_revision: 1,
    assessment_digest: "a".repeat(64),
    plan_digest: "b".repeat(64),
    actions: ["retry_fact_projection"],
    max_attempts_per_action: 3,
    idempotency_key: "coordinator-start",
  };
  await api.createBookRevisionActionCoordinator("n1", "branch-1", startPayload);
  await api.listBookRevisionActionCoordinators("n1", "branch-1", 20);
  await api.getBookRevisionActionCoordinator("n1", "branch-1", "coordinator-1");
  await api.advanceBookRevisionActionCoordinator("n1", "branch-1", "coordinator-1", {
    expected_revision: 1,
    idempotency_key: "coordinator-advance-1",
  });
  assert.deepEqual(calls, [
    {
      url: "/api/v1/novels/n1/book-review/revision-branches/branch-1/post-acceptance-assessment/coordinators",
      method: "POST",
      body: startPayload,
    },
    {
      url: "/api/v1/novels/n1/book-review/revision-branches/branch-1/post-acceptance-assessment/coordinators?limit=20",
      method: undefined,
      body: null,
    },
    {
      url: "/api/v1/novels/n1/book-review/revision-branches/branch-1/post-acceptance-assessment/coordinators/coordinator-1",
      method: undefined,
      body: null,
    },
    {
      url: "/api/v1/novels/n1/book-review/revision-branches/branch-1/post-acceptance-assessment/coordinators/coordinator-1/advance",
      method: "POST",
      body: { expected_revision: 1, idempotency_key: "coordinator-advance-1" },
    },
  ]);
});

test("book revision assessment action history uses the branch-scoped route", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => (globalThis.fetch = originalFetch));
  globalThis.fetch = async (url, options) => {
    assert.equal(
      url,
      "/api/v1/novels/n1/book-review/revision-branches/branch-1/post-acceptance-assessment/actions?limit=20",
    );
    assert.equal(options.method, undefined);
    return new Response(JSON.stringify({ data: [] }), { status: 200 });
  };
  const result = await api.listBookRevisionAssessmentActions("n1", "branch-1", 20);
  assert.deepEqual(result, []);
});

test("orchestration recovery action carries optimistic revision and action", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => (globalThis.fetch = originalFetch));
  globalThis.fetch = async (url, options) => {
    assert.equal(url, "/api/v1/novels/n1/orchestrations/book-1/recovery");
    assert.equal(options.method, "POST");
    assert.deepEqual(JSON.parse(options.body), {
      expected_revision: 23,
      action: "retry",
      reset_attempts: false,
    });
    return new Response(JSON.stringify({ data: { status: "waiting_for_workflow" } }), {
      status: 200,
    });
  };
  const result = await api.recoverOrchestration("n1", "book-1", 23, "retry", {
    resetAttempts: false,
  });
  assert.equal(result.status, "waiting_for_workflow");
});

test("orchestration authorization update sends the complete authorization payload", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => (globalThis.fetch = originalFetch));
  globalThis.fetch = async (url, options) => {
    assert.equal(
      url,
      "/api/v1/novels/n1/orchestrations/book-1/update-authorization",
    );
    assert.equal(options.method, "POST");
    assert.deepEqual(JSON.parse(options.body), {
      expected_revision: 7,
      authorization_id: "approval-2",
      authorization_revision: 4,
      authorization_expires_at: "2030-01-01T00:00:00.000Z",
      reason: "renewed",
    });
    return new Response(JSON.stringify({ data: { revision: 8 } }), {
      status: 200,
    });
  };

  const result = await api.updateOrchestrationAuthorization(
    "n1",
    "book-1",
    7,
    {
      authorization_id: "approval-2",
      authorization_revision: 4,
      authorization_expires_at: "2030-01-01T00:00:00.000Z",
      reason: "renewed",
    },
  );
  assert.equal(result.revision, 8);
});

test("request exposes backend validation messages", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => (globalThis.fetch = originalFetch));
  globalThis.fetch = async () =>
    new Response(JSON.stringify({ detail: "revision conflict" }), {
      status: 409,
    });

  await assert.rejects(
    () => request("/conflict"),
    (error) =>
      error instanceof ApiError &&
      error.status === 409 &&
      error.message === "revision conflict",
  );
});

test("configured access token is sent as a bearer header", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => {
    globalThis.fetch = originalFetch;
    setAccessToken("", { persist: false });
  });
  setAccessToken("session-secret", { persist: false });
  globalThis.fetch = async (_url, options) => {
    assert.equal(options.headers.get("Authorization"), "Bearer session-secret");
    return new Response(
      JSON.stringify({ data: { authenticated: true, user_id: "writer" } }),
      { status: 200 },
    );
  };

  const identity = await api.identity();
  assert.equal(identity.user_id, "writer");
});

test("novel export downloads a named archive with verification metadata", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => {
    globalThis.fetch = originalFetch;
    setAccessToken("", { persist: false });
  });
  setAccessToken("export-session-secret", { persist: false });
  globalThis.fetch = async (url, options) => {
    assert.equal(url, "/api/v1/novels/n1/export");
    assert.equal(options.headers.get("Authorization"), "Bearer export-session-secret");
    return new Response(new Uint8Array([80, 75, 3, 4]), {
      status: 200,
      headers: {
        "Content-Type": "application/zip",
        "Content-Disposition": 'attachment; filename="novelforge-n1.zip"',
        "X-NovelForge-Manifest-SHA256": "abc123",
        "X-NovelForge-Accepted-Chapters": "7",
      },
    });
  };

  const result = await api.exportNovel("n1");
  assert.equal(result.filename, "novelforge-n1.zip");
  assert.equal(result.manifestSha256, "abc123");
  assert.equal(result.acceptedChapterCount, 7);
  assert.deepEqual(
    [...new Uint8Array(await result.blob.arrayBuffer())],
    [80, 75, 3, 4],
  );
});

test("frozen Edition export keeps the Edition coordinate in the download", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => {
    globalThis.fetch = originalFetch;
    setAccessToken("", { persist: false });
  });
  setAccessToken("edition-session-secret", { persist: false });
  globalThis.fetch = async (url, options) => {
    assert.equal(url, "/api/v1/novels/n1/editions/edition-1/export");
    assert.equal(options.headers.get("Authorization"), "Bearer edition-session-secret");
    return new Response(new Uint8Array([80, 75, 3, 4]), {
      status: 200,
      headers: {
        "Content-Type": "application/zip",
        "Content-Disposition": 'attachment; filename="novelforge-n1-edition-2.zip"',
        "X-NovelForge-Manifest-SHA256": "edition-sha",
        "X-NovelForge-Accepted-Chapters": "4",
        "X-NovelForge-Edition-ID": "edition-1",
      },
    });
  };

  const result = await api.exportBookEdition("n1", "edition-1", 2);
  assert.equal(result.filename, "novelforge-n1-edition-2.zip");
  assert.equal(result.manifestSha256, "edition-sha");
  assert.equal(result.acceptedChapterCount, 4);
});

test("frozen Edition document export selects the requested format", async (context) => {
  const originalFetch = globalThis.fetch;
  context.after(() => {
    globalThis.fetch = originalFetch;
    setAccessToken("", { persist: false });
  });
  setAccessToken("edition-document-secret", { persist: false });
  globalThis.fetch = async (url, options) => {
    assert.equal(url, "/api/v1/novels/n1/editions/edition-1/export/epub");
    assert.equal(options.headers.get("Authorization"), "Bearer edition-document-secret");
    return new Response(new Uint8Array([80, 75, 3, 4]), {
      status: 200,
      headers: {
        "Content-Type": "application/epub+zip",
        "Content-Disposition": 'attachment; filename="novelforge-n1-edition-2.epub"',
        "X-NovelForge-Manifest-SHA256": "epub-sha",
        "X-NovelForge-Accepted-Chapters": "4",
      },
    });
  };

  const result = await api.exportBookEditionFormat("n1", "edition-1", "epub", 2);
  assert.equal(result.filename, "novelforge-n1-edition-2.epub");
  assert.equal(result.manifestSha256, "epub-sha");
});
