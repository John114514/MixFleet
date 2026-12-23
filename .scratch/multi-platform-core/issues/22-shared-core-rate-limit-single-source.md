# 22: 频率保护收编进共享核心（唯一一份逻辑）

**What to build:** 把发布频率保护（同账号默认 10 分钟内一次 / 24 小时默认 5 条、排除 `cancelled` 尝试、剩余时间与本地最早可发时刻）收进共享核心，只保留这一份判断。核心新增只读预检能力：输入账号与目标时间，返回是否命中、原因（间隔 / 每日上限）、剩余分钟数、本地时间的最早可发时刻，时钟可注入。发布任务创建与提交接受显式的频率保护决策参数：`reject`（默认，保持现有 409 `rate_limited` / `blocked` 行为）、`override`（「现在仍要发」：跳过本次拦截，正常写 attempt、计入 24 小时次数、重置冷却，并记录一条「用户显式覆盖频率保护」事件）、`wait`（「到点自动发」的预约登记语义）。同时修正定时发布的语义：带 `schedule` 创建任务时不检查当前冷却，真正提交前再检查，命中时不再无条件置 `blocked`，而是返回/标记「需要用户决策」。旧调用方式与默认行为不变。

**Blocked by:** None (can start immediately)

**Status:** done

- [x] 核心预检接口可用：命中原因、剩余分钟、本地时间最早可发时刻正确，覆盖冷却到期、每日上限解除、跨日边界（可注入时钟测试）
- [x] 决策参数 `reject / override / wait` 在核心契约测试中全覆盖：默认 `reject` 仍返回 `rate_limited` / `blocked`；`override` 正常记账、重置冷却并写显式覆盖事件；`wait` 可登记预约并在到点提交成功
- [x] 带 `schedule` 创建跳过当前冷却；提交前命中返回「需要用户决策」而非 `blocked`，且不调用发布端口
- [x] 核心频率保护的剩余时间/最早可发时刻按本地时间语义输出（修正原 hint 按 UTC 生成问题）
- [x] 既有核心契约测试、`cargo test --offline` 与桌面既有测试全绿；默认风控数值与设置项保持可调

## 实现与验证摘要

- 时间与时区：`shared-core/src/storage.rs` 新增 `parse_instant`（解析 `Z` / `±HH:MM` / 秒与小数秒为 UTC epoch 秒，旧接口 `parse_iso_minutes` 保持兼容）与 `ceil_to_minute`。频率保护按绝对时刻计算间隔与 24h 滑动窗口（`now-24h < s <= now+1min`，排除 `cancelled`），`remaining_minutes` 向上取整，`earliest_at` / `earliest_hms` / `hint` / `decision_hint` 一律按本地时区渲染（`tz_offset_minutes` 优先，其次取 `now` 自带偏移，最后 UTC），修复旧 hint 直接打印 UTC 的问题。
- 只读预检：`shared-core/src/publish.rs::rate_limit_preflight` + FFI op `publish.rate_limit_preflight`（输入 `state` / `settings` / `account_id` 或 `platform`+`alias` / `now` 可注入时钟 / `tz_offset_minutes`），返回 `hit`、`reason`、`blocking_reasons`、`remaining_minutes`、`earliest_at`、`earliest_hms`、`interval_hit` / `daily_hit` / `daily_count` / `daily_limit` 等分项、`message` / `hint` / `decision_hint` / `options`；同时命中取较晚的最早可发时刻。
- 决策参数：`create_publish_task` 读取 payload 的 `rate_limit_decision`（或 `rate_limit.decision`，`reject / override / wait`，默认 `reject`）+ `rate_limit_source` / `rate_limit_reason`；新增 `PublishRunOptions` 与 `run_publish_task_with_options` / `run_publish_task_with_persist_and_options`（`now`、`tz_offset_minutes`、`decision`、`source`、`reason`、`settings`），旧 `run_publish_task*` 签名与默认 `reject` 行为不变。
  - `reject`：立即发布创建命中仍返回 `code=rate_limited`（409）；立即发布提交前命中仍置 `blocked`（不写 attempt、不调用端口）；定时发布提交前命中改为 `needs_decision`。
  - `override`：创建放行并记录 `rate_limit_override`；提交跳过本次拦截，正常写 attempt（`started_at` 用有效时钟）、计入 24h 次数并重置冷却，任务日志追加 `rate_limit.overridden` 事件（`data.action=explicit_override`、`data.reason=用户显式覆盖频率保护`、原命中原因 / 剩余分钟 / 最早可发时刻 / 来源 / 用户原因）。
  - `wait`：创建即登记预约（任务与回执写 `wait_until` 本地时间 + `wait_until_epoch_seconds`，回执保持 `pending`、任务保持 `queued`）；未到点提交不写 attempt、不调用端口，写 `rate_limit.wait_registered`；到点预检通过正常提交成功；到点仍命中转 `needs_decision` 重新提醒，不静默顺延也不置 `blocked`。
- 定时语义：带 `schedule` 创建跳过当前冷却检查；提交前命中写 `rate_limit.needs_decision` / `task.needs_decision`，回执状态 `needs_decision`（`hint` 含本地最早可发时刻与「现在仍要发 / 到点自动发」两选项，`rate_limit` 携带预检快照），`attempts` 为空且不调用发布端口；`retry_publish_task` 支持重置 `needs_decision` 并清空预约字段，供 `override` / `wait` 重新提交。
- 状态机与契约同步：`states.rs` / `mixfleet/contracts/states.py` / `contracts/cases/task_state.cases.json` 为任务与回执词表加入 `needs_decision` 及迁移（`running→needs_decision`、`needs_decision→queued/cancelled`、`pending↔needs_decision`）；`upgrade.rs`、`package.rs`（导入合并与回执排序）、`task_summary` 同步；`contracts/schema/{state.v1,publish-receipt.v1,task-log-event.v1}.schema.json` 增补 `needs_decision`、`rate_limit*` / `wait_until*` 字段与新日志事件；`docs/contracts/publish-and-accounts.md` §4/§5.1 与 `task-state-machine.md` 更新为共享核心单一来源规范。
- 测试：新增 `shared-core/tests/publish_rate_limit.rs`（6 例）：预检间隔命中/冷却到期/秒级向上取整/设置可调/UTC 存储转本地时间与显式时区、每日上限命中与跨日解除、跨午夜窗口、`cancelled` 不计入、定时创建跳过冷却与提交前 `needs_decision`（不调用端口）、默认 `reject` 的 409 与 `blocked`、`override` 记账/重置冷却/覆盖事件（创建与提交两路径）、`wait` 预约/到点成功/到点再命中重新提醒/二次 `wait` 预约、旧 `run_publish_task` 包装兼容。
- 结果：`cargo test --offline` 12 个测试目标全部通过；`cargo build --offline --release` 重建 `mixfleet_core.dll`；带 FFmpeg 环境跑桌面 Python 全套 `python -m unittest discover -s tests`：154 tests OK。