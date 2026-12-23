# 任务状态机、任务日志与恢复语义（v1）

参考实现：`mixfleet/contracts/states.py`；schema：`contracts/schema/task-log-event.v1.schema.json`；用例：`contracts/cases/task_state.cases.json`。

## 1. 状态词汇

### 任务（`mix_task` / `publish_task` 共用）

`queued` · `running` · `paused` · `cancelled` · `completed` · `partial` · `failed` · `interrupted` · `needs_decision`

- **活跃态**：`queued`、`running`（由调度器持有）。
- **待人工决策**：`needs_decision`（提交前频率保护命中，等待用户选择「现在仍要发」或「到点自动发」，见 [publish-and-accounts.md](./publish-and-accounts.md) §5.1）。
- **已结束 / 待人工处理**：`completed`、`partial`、`failed`、`cancelled`、`interrupted`、`paused`、`needs_decision`。
- **终态（不可再迁移）**：`completed`。

| 源状态 | 允许迁往 | 触发 |
| --- | --- | --- |
| `queued` | `running`、`paused`、`cancelled` | worker 取任务 / 用户暂停 / 用户停止 |
| `running` | `paused`、`cancelled`、`completed`、`partial`、`failed`、`interrupted`、`needs_decision` | 暂停生效 / 停止生效 / 全部成功 / 部分成功 / 全失败 / 进程崩溃恢复 / 提交前频率保护命中待决策 |
| `paused` | `queued`、`cancelled` | 继续 / 停止 |
| `interrupted` | `queued` | 重试 |
| `failed` | `queued` | 重试 |
| `partial` | `queued` | 重试失败项 |
| `needs_decision` | `queued`、`cancelled` | 用户选择「现在仍要发 / 到点自动发」后重试 / 用户取消 |
| `cancelled` | `queued` | 重试 |
| `completed` | — | 终态 |

### 混剪条目（`mix_item`）

`pending` → `running` → `success` | `failed` | `cancelled`；`pending` 可直接 `cancelled`；`failed` / `cancelled` 可回到 `pending`（重试）；`success` 为终态，**重试永不重跑**。

### 发布回执（`receipt`）

`pending` · `running` · `success` · `failed` · `blocked` · `cancelled` · `needs_decision`

- `pending → running | failed | blocked | cancelled | needs_decision`（提交前检查失败可直接 `failed`：账号删除 / 平台不支持 / 未登录；频率保护命中：立即发布默认 `blocked`，定时发布或 `wait` 到点仍命中转 `needs_decision` 待用户决策）
- `running → success | failed | cancelled`
- `failed | blocked | cancelled | needs_decision → pending`（手动重试；`needs_decision` 重试时清空预约字段）
- `needs_decision` 也可直接 `cancelled`；`wait` 预约等待中的回执保持 `pending` 并携带 `wait_until`
- 桌面端（#23）对 `needs_decision` 使用 `POST /api/publish/tasks/{id}/decision`：`override` / `wait` → `pending`（任务 `queued`），`discard` → `cancelled`（任务无其它可继续项时 `cancelled`）；到点仍命中保持 `needs_decision` 并更新 `rate_limit` 快照（`wait_due_hit`）；应用未运行时错过预约在启动恢复时置 `needs_decision` + `rate_limit.wait_missed`，等待用户选择 `send_now`（`override`）或 `discard`。
- `success` 为终态，已成功的回执不会被重试再次提交。
- `outcome_unknown: boolean`：`failed` / `cancelled` 时若提交结果未知则为 `true`（见 §4）。

### 其余

- **样例预览**（`preview`）：`queued → running → ready | failed`；`queued` 崩溃恢复时直接 `failed`；`ready` / `failed` 为终态（重新生成创建新 id）。
- **扫码登录**（`login`）：`running → succeeded | failed | cancelled`；重启时 `running → failed`。
- **账号状态**（`account`）：`unknown | valid | expired | error`，检测结果只在这四值间切换。

## 2. 幂等步骤与步骤键

| 步骤类型 | 幂等键（`step_key`） | 执行语义 | 运行中崩溃时 | 重试语义 |
| --- | --- | --- | --- | --- |
| `render`（混剪条目） | `mix:{task_id}:item:{index}` | 至少一次（幂等：临时文件 + 原子替换目标成片） | `fail_retryable`：安全重试 | 只重跑 `failed` / `cancelled` / `pending`；`success` 永不重跑 |
| `publish`（发布回执） | `publish:{task_id}:receipt:{receipt_id}` | 提交后至多一次 | `fail_outcome_unknown`：记 `failed` + `outcome_unknown=true`，**禁止自动重试** | 只重跑非 `success` 回执；结果未知的必须人工确认后手动重试 |

ID 格式：`mix_<10 hex>`、`pub_<10 hex>`、`rcpt_<10 hex>`、`pv_<10 hex>`、`tpl_<10 hex>`、`acc_<10 hex>`（随机部分仅需不冲突，不参与契约断言）。`rcpt` 的 `attempts` 只追加不覆盖历史，每次尝试带 `started_at`、`finished_at`、`status`、`returncode`、`message`。

## 3. 追加式任务日志（`task-log.v1.jsonl`）

共享核心 v1 要求把状态变化按行追加写入任务日志（JSON Lines，UTF-8），每行一个符合 `task-log-event.v1` 的事件，`seq` 单调递增：

```json
{"contract":"mixfleet.task-log-event","version":1,"seq":7,"at":"2026-12-22T21:00:01+08:00","task_id":"mix_a1b2c3d4e5","task_kind":"mix","event":"step.started","step_key":"mix:mix_a1b2c3d4e5:item:2","attempt":1}
{"contract":"mixfleet.task-log-event","version":1,"seq":8,"at":"2026-12-22T21:00:04+08:00","task_id":"mix_a1b2c3d4e5","task_kind":"mix","event":"step.succeeded","step_key":"mix:mix_a1b2c3d4e5:item:2","attempt":1,"data":{"duration":2.31}}
{"contract":"mixfleet.task-log-event","version":1,"seq":9,"at":"2026-12-22T21:00:04+08:00","task_id":"pub_9f8e7d6c5b","task_kind":"publish","event":"step.failed","step_key":"publish:pub_9f8e7d6c5b:receipt:rcpt_0011223344","attempt":1,"outcome_unknown":true}
```

事件集合：`task.created`、`task.started`、`task.paused`、`task.resumed`、`task.cancelled`、`task.interrupted`、`task.completed`、`task.partial`、`task.failed`、`task.needs_decision`、`task.waiting`、`step.started`、`step.succeeded`、`step.failed`、`step.cancelled`、`step.blocked`、`rate_limit.overridden`、`rate_limit.wait_registered`、`rate_limit.needs_decision`、`recovery.applied`。

- `rate_limit.overridden`：用户显式覆盖频率保护（`data.reason = "用户显式覆盖频率保护"`、`action = explicit_override`，并带原命中原因、剩余分钟、最早可发时刻、来源与用户原因）。
- `rate_limit.wait_registered`：`wait` 预约登记（带 `wait_until`）。
- `rate_limit.needs_decision`：提交前/到点仍命中频率保护，等待用户决策（不调用发布端口）。

- 每个 `step.*` 事件必须带 `step_key` 与 `attempt`。
- 崩溃恢复时写入 `recovery.applied`，`data` 记录 `{"action": "...", "step_action": "..."}`。
- 日志只存状态与结构化元数据；**不得**写入 Cookie、二维码路径/内容、`sau_account` 或完整命令行环境。

## 4. 恢复语义（启动时发现持久化状态）

| 持久化状态 | 恢复动作 `action` | 新状态 | 运行中步骤处理 `step_action` |
| --- | --- | --- | --- |
| 混剪任务 `queued` | `requeue`（自动入队续跑） | `queued` | `none` |
| 混剪任务 `running` | `interrupt` | `interrupted` | `fail_retryable`：运行中的条目 `failed`，`progress=0`，提示可重试；已 `success` 的条目不重跑 |
| 发布任务 `queued` | `requeue`（仅重新入队 `pending` 回执） | `queued` | `none` |
| 发布任务 `running` | `interrupt` | `interrupted` | `fail_outcome_unknown`：运行中的回执 `failed` + `outcome_unknown=true`，提示先到平台后台确认 |
| 任务 `paused` | `keep_paused` | `paused` | `none`（清 `pause_requested`） |
| 任务已结束（`completed`/`partial`/`failed`/`cancelled`/`interrupted`/`needs_decision`） | `keep` | 不变 | `none` |
| 样例 `queued` / `running` | `fail` | `failed`，提示重新生成 | `fail_retryable` |
| 登录 `running` | `fail` | `failed`，提示重新扫码 | `fail_retryable` |
| 账号 `checking=true` | `clear_flag` | 清除标记 | `none` |

**`outcome_unknown` 判定**：发布回执处于 `failed` 或 `cancelled` 且无法确认平台是否受理时为 `true`（中断、超时、取消发生在提交之后均属此类）。共享核心 v1 显式持久化该布尔值；桌面遗留实现通过消息/提示文本表达，legacy seam 以 `states.receipt_outcome_unknown()` 做唯一映射（提示中含「结果未知 / 是否已发出 / 平台后台确认 / 平台是否受理未知」之一）。

**恢复原则**：

1. 已成功步骤不重做；渲染可安全重跑。
2. 发布一旦开始提交（`running`），恢复时**绝不自动重新提交**；未知结果必须人工确认。
3. `queued` 任务自动续跑不需要人工干预；`interrupted` 任务需要人工点击重试（或 Android 前台服务恢复后按任务日志自动续跑，见 #06/#12 目标）。

## 5. 桌面遗留实现映射（现状）

| 契约要求 | 桌面现状（legacy） | 缺口 / 计划 |
| --- | --- | --- |
| 任务 / 条目 / 回执状态词汇与迁移表 | 一致（`AppCore` / `PublishingMixin` 经 legacy seam 验证） | 无 |
| `queued` 自动续跑、`running → interrupted`、paused 保持、preview/login 清理 | 一致（`_recover_locked`，经 `LegacyRecoverySeam` 验证） | 无 |
| 运行中混剪条目 `failed` 可重试、已成功项不重跑 | 一致 | 无 |
| 运行中发布回执 `failed` 且不自动重提 | 一致；`outcome_unknown` 由消息/提示文本推导 | #06 持久化显式布尔值，并在重试前给出确认 |
| 追加式 `task-log.v1.jsonl` | 尚未写入（状态整文件原子写入 `state.json`） | #06 实现逐步追加日志与崩溃续跑 |
| 渲染步骤自动续跑 | 需人工点「重试失败」 | #06 |
