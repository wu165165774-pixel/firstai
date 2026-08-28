# Sprint 11G — R7 书级审核首个只读纵切

## 状态

```text
阶段：Roadmap 2.1 R7
状态：首个只读纵切已完成，尚未发布
```

## 已完成

- 新增 `BookReviewService` 和结构化 `BookReview` 契约。
- `GET /api/v1/novels/{novel_id}/book-review` 只读汇总当前规划、accepted Manuscript、Workflow/Committee 质量证据、字数偏差、stale、跨章精确重复和 Story State obligation。
- 书级报告只统计 accepted revision；未接受候选不会进入完成度、字数、重复或质量汇总。
- accepted Manuscript 的 Chapter Plan/Story Arc source revision 不匹配、规划 stale、缺章和非连续章节号会阻断 `pass`，不会静默冻结错误版本。
- 报告携带稳定 `snapshot_token`，用于后续 Edition 创建时的乐观快照绑定；当前不创建 Edition、不接受正文、不写 Canon/Memory/Graph/Story State。
- 新增 4 个后端测试，覆盖 accepted-only、跨章重复、来源错配、项目 revision guard 和 API route。

## 验证

```text
Book Review focused: 4/4 PASS (Compose backend)
Python compileall: PASS
git diff --check: PASS
```

宿主 Python 缺少项目锁定的 `httpx`，聚焦测试使用一次性 Compose backend 容器执行。Docker 当前服务未保持运行，不能据此宣称运行态健康检查通过。

## 尚未完成

1. Book Review 的节奏、人物弧、伏笔/问题回收和术语/风格漂移指标仍需接入更丰富的 Story State/Director 证据。
2. 基于通过的 `snapshot_token` 实现 append-only Book Edition 冻结和幂等导出。
3. 在 Edition 基线上补齐单文件 Markdown、DOCX、EPUB，并验证导出 hash 与冻结章节集合一致。
