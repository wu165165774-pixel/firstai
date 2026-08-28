# Sprint 11A — Post-v1 创作入口与生产强化基线

## 状态

```text
阶段：Roadmap 2.1 R0
状态：R0 基线收口完成；当前受限会话的复验限制已记录
发布基线：v1.0.0
当前 HEAD：5c452db
目标版本：待 R1 产品范围稳定后决定
```

Sprint 11A 不是新的自动优质成书架构。它负责把 `v1.0.0` 发布后已经形成的创作入口、自动规划、生产恢复和章节连续性增强收敛为可信基线，供 R1 Book Brief 与后续 Director/State/Quality 工作继续扩展。

---

## 1. 目标

- 让作者可以从主题、特色和目标字数启动项目。
- 在 Novel Plan 之前增加可审核的 Story Bible 结构化候选。
- 让现有 Planner 对本地模型截断/无效 JSON 具备一次安全重生成能力。
- 用自动规划向导生成一个 Story Arc 和连续 Chapter Plan 范围。
- 将已审核规划可靠地交给 Novel Orchestrator。
- 改善 Orchestrator 对可恢复 Workflow 的同步和重试行为。
- 强化 accepted prior Manuscript 连续性、分场景写作和确定性质量契约。
- 整理版本状态、当前实现和 Roadmap，停止把历史 Sprint 状态当作当前待办。

---

## 2. 实现范围

### 2.1 Story Bible candidate generation

- 新增 Story Bible generation schema、parser、service 和 API。
- generation 返回严格结构化候选和来源 revision，保持 `persisted=false`。
- 接受是独立请求，重新验证来源 revision 后才更新 Story Bible。
- 结构化输出无效时允许一次低温、无推理重生成。
- Story Bible 接受后显式对齐人物和地点 Canon entities。

### 2.2 Quick Create 与自动规划

- Quick Create 收集主题、特色、类型、文风和目标字数。
- 依次完成 Project、Story Bible candidate/review、Novel Plan candidate/review。
- Auto Planning Wizard 使用固定坐标生成 Story Arc 和连续 Chapter Plan。
- 候选全部由作者显式接受，前端不绕过 Planner/domain 校验。
- 规划完成后可以只进入生产页，或显式启动本轮范围的 Orchestration。

### 2.3 Provider 临时连接测试

- 支持 Ollama、OpenAI-compatible 和 Anthropic 协议。
- 凭证仅存在于请求内，不持久化、不写响应。
- 请求有超时上限，错误内容截断并清理请求密钥。
- 临时测试不修改后台 Worker/Workflow Provider 配置。

### 2.4 Planner 结构化稳定性

- 压缩输出规模，要求一个完整 JSON 对象。
- parser 兼容受控字段别名，最终仍进入严格 candidate schema。
- 首次输出无效或截断时从头重生成一次，不拼接或修补旧输出。
- 重试使用 target-aware token 预算并保留首次失败 metadata。

### 2.5 Orchestrator 恢复与工作台操作

- `waiting_for_workflow` 可以执行安全同步。
- 当前 Workflow 为 `resumable` 时，Orchestrator 建立新的 attempt 并更新绑定。
- 全书任务持有的 Workflow 只能由 Orchestrator 协调恢复，避免普通单章 retry 造成绑定分叉。
- Manuscript 接受后，工作台可推进等待接受的 Orchestration。

### 2.6 Chapter Workflow 强化

- 下一章连续性使用 accepted prior Manuscript 的结尾 excerpt。
- 长章节按照 Chapter Plan scene beats 分段写作。
- scene beat metadata 可提供 required、forbidden 和 future-boundary quality contract。
- 确定性检查阻断旧开场复写、跨章/章内重复、计划越界和长度填充。
- Continuation 拼接裁剪重叠、元话语和重复段落。
- Review/Rewrite 共享相同权威 Grounding，并返回可审计失败原因。
- 不满足硬契约的运行保持可恢复，不导入或接受 Manuscript。

---

## 3. 保留的边界

- 权威规划链仍为 `Novel Project -> Story Bible -> Novel Plan -> Story Arc -> Chapter Plan`。
- Story Arc 使用稳定 `arc_id`；Chapter Plan 不物理保存卷号或弧号。
- Story Bible/Planner generation 都是 candidate-only，接受前不得写权威规划。
- Orchestrator 不自动接受 Manuscript。
- candidate facts 不直接写 Canon；只有 accepted Manuscript 才能投影。
- 本 Sprint 不增加 schema version，不删除现有数据库或历史失败运行。
- 本 Sprint 不实现 Book Brief、全书蓝图、Director、Dynamic State、Critic Committee 或策略式自动接受。

---

## 4. 当前已知限制

- Quick Create 尚未使用 revisioned Book Brief，作者要求仍主要进入自由文本 instruction。
- Auto Planning Wizard 只生成一个 Story Arc 和指定章节范围，不会按总字数编译完整全书。
- Scene contract 失败会安全停止，但尚未定向重生成当前 scene。
- Review 仍由一个 Agent 同时评价多个质量维度。
- Orchestrator 仍等待每章人工接受。
- 文学质量必须在后续 Roadmap R3-R8 中通过状态系统、Director、专项 Critics 和长篇基准继续证明。

---

## 5. 验收门禁

R0 复验必须实际完成：

1. Story Bible、Planner、Orchestrator、Grounding、Chapter Workflow 和 Provider focused tests。
2. Backend full regression。
3. Frontend full tests、production build 和 bundle verification。
4. Backend/Frontend production image build（如 Docker Engine 权限可用）。
5. `docker-compose.yml` 与 Worker overlay 配置校验。
6. Backend、Frontend 和 Worker 运行健康检查。
7. `git diff --check`。
8. 文档状态、链接、末尾换行和尾随空白检查。

R0 不要求继续用当前测试小说生成第二章；该行为属于模型质量探索，不是基线整理的完成条件。

### 5.1 同一业务源码快照的最近完整结果

```text
Backend focused tests: 66 passed
Backend full regression: 595/595 passed in 132.196s
Frontend tests: 34/34 passed
Frontend production image build: passed
docker-compose config --quiet: passed
git diff --check: exit 0
```

### 5.2 R0 文档收口后的当前会话复验

```text
Frontend tests: 34/34 passed
Python compileall (app + tests): exit 0
Existing Vue bundle verification: passed (453102 bytes)
Base Compose config: exit 0
Worker overlay Compose config: exit 0
Backend health: code 0
Frontend HTTP: 200
Worker health: healthy / accepting_workers=1
OpenAPI Story Bible generation route: present
OpenAPI Provider test route: present
OpenAPI Planner generation route: present
OpenAPI Orchestration route: present
Documentation trailing whitespace: 0
Documentation broken local links: 0
git diff --check: exit 0
```

当前受限宿主 Python 缺少锁定运行依赖 `httpx`，Backend focused test 在收集阶段退出；Docker Engine 命名管道对当前会话返回 Access denied。Vite fresh build 因当前会话禁止 Node 启动子进程而返回 `spawn EPERM`，直接执行 `esbuild.exe --version` 正常。以上是执行环境限制，不记录为测试断言失败，也不冒充本轮重新 PASS。业务源码在最近完整结果后没有改变；R0 改动仅涉及文档。

---

## 6. R0 完成后的下一步

Roadmap R1 / Sprint 11B 从以下内容开始：

- Book Brief schema 和 revision/source contract。
- 作者要求覆盖/冲突报告。
- Story Bible + Novel Plan 聚合 Blueprint candidate read model。
- 接受前权威规划零写入的负向测试。
- 面向作者的结构化大纲审核界面，而不是要求编辑原始 JSON。
