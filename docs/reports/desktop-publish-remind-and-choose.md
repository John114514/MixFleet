# 桌面端发布频率保护：提醒与选择（issue #23）验收报告

日期：2026-12-23 · 范围：Windows 桌面壳（`mixfleet/publishing.py` / `server.py` / `web/app.js` / `index.html` / `styles.css`）

## 结论

桌面端已删除独立的 `_rate_limit_locked`，所有频率判断统一调用共享核心 FFI `publish.rate_limit_preflight`（#22 单一来源）。立即发布会对每个目标账号做只读预检：仅命中账号进入「频率保护提醒」对话框（本地时间 `HH:MM` + 剩余分钟 +「现在仍要发 / 到点自动发」两个按钮），其余账号照常提交；关闭提醒不产生任务且表单完整保留。提交前命中（定时任务或 `wait` 到点再命中）返回/持久化为 `needs_decision`，不再静默 `blocked`。`override` 正常写入 attempt、计入 24 小时次数、重置冷却并记录显式覆盖事件；`wait` 登记可取消、跨重启保留的预约，到点自动提交且只执行一次并通知；应用未运行时错过的预约在下次启动弹出「立即发送 / 丢弃」提醒。

## 自动化验证

- `python -m unittest tests.test_desktop_rate_limit_decision -v`：新增 9 个用例全部通过，覆盖核心预检（本地时间/剩余分钟/冷却到期/24h 次数）、默认 `reject` 409 兼容、批量仅限频账号进入预约而不连坐、`override` 记账与事件、`wait` 预约登记/到点成功/只执行一次/取消、跨重启保留、应用关闭错过预约的「立即发送 / 丢弃」、到点再命中转 `needs_decision` 并重新预约成功、定时创建跳过冷却与提交前 `needs_decision`、HTTP 路由（`/api/publish/preflight` / `/api/publish/bookings` / `/api/publish/tasks/{id}/decision`）。
- 更新既有用例 `test_publish_adapter.test_rate_limit_protects_accounts_even_for_scheduled_items`：定时提交前命中由旧的 `blocked` 改为 `needs_decision`（不调用发布端口、无 attempt、hint 含两选项）；立即发布默认 `reject` 的 409 保持不变。
- 全量桌面测试 `python -m unittest discover -s tests`：**163 tests OK**（含共享核心契约测试与 FFI 加载）。

## 真实界面证据（Windows + Chrome 实际加载本地应用）

证据目录：`docs/reports/desktop-publish-remind-and-choose/`。演示使用真实 `AppCore` + 本地 HTTP 服务 + `FakeSau`（占位发布底座，仅用于不触网的本地验收），账号「抖音 · 主号」已有一条 1 分钟前的发布 attempt（仍处于 10 分钟间隔保护），「小红书 · 小号」无近期尝试。

1. `form_filled.png` — 发布表单已填写标题「周末收纳小技巧」、描述、标签「收纳 家居好物 生活技巧」，并勾选两个账号。
2. `dialog_remind.png` — 点击「提交发布任务」后：只有被限频的「抖音 · 主号」弹出提醒，文案「账号「主号」还在频率保护，约 11 分钟后（17:34，本地时间）可再发。」；按钮为「稍后再说 / 现在仍要发 / 到点自动发」；弹窗背后的标题、描述、标签、账号勾选均保持原值（无 409 报错）。
3. `dialog_closed_form_kept.png` — 点击「稍后再说」后：无残留弹窗，标题 / 描述 / 标签 / 两个账号勾选全部保留，toast 提示「已取消发布，表单内容已保留。」，未创建任务。
4. `booking_list.png` — 重新提交并选择「到点自动发」后：
   - 「到点自动发预约」卡片出现：抖音 · 主号 ·《周末收纳小技巧》· 预约提交时间 `2026-12-23 17:34` · 状态「等待到点」· 可「取消预约」；
   - 同一发布任务中「小红书 · 小号」立即提交成功（未被限频账号连坐），「抖音 · 主号」回执保持 `待发布` 并显示预约时间；任务保持 `排队中 / 预约 2026-12-23 17:34`；
   - 右下角通知「已提交 1 个发布任务，并登记 1 个到点自动发预约。」
   - 对应回执数据：`receipt_wait_booking.json`（含任务 `wait_until` / `wait_until_epoch_seconds`、回执 `rate_limit.wait_booking`、预约列表）。
5. `dialog_remind_override.png` + `override_receipt.png` — 第二条发布仅勾选「抖音 · 主号」，在提醒中选择「现在仍要发」：
   - 回执 `成功`（退出码 0），任务 `已完成`；
   - 展开日志可见 `[频率保护] 用户显式覆盖频率保护：命中 interval，剩余约 11 分钟，最早可发 2026-12-23 17:34（本地时间），来源 user。`；
   - 对应回执数据：`receipt_override.json`（含 `rate_limit_override.events`、回执 `rate_limit.override_event`、`attempts`、24h 计数）。
6. `dialog_missed.png` + `missed_discarded.png` — 模拟应用关闭期间预约到点（固定时钟 15:01 登记 15:10 预约，15:25 重新启动）：首轮轮询弹出「预约已到点，应用当时未运行」提醒，文案含原预约时间 `2026-12-23 15:10（本地时间）`，按钮「丢弃 / 立即发送」；点击「丢弃」后回执与任务转 `cancelled`、预约列表清空、未调用发布端口。对应回执：`receipt_missed.json`、`receipt_missed_discarded.json`。

## 接口与持久化摘要

- `POST /api/publish/preflight` → 核心 `publish.rate_limit_preflight`（`targets: [{platform, account_id}]`）。
- `POST /api/publish/tasks` 新增每目标 `rate_limit_decision`（`reject/override/wait`，默认 `reject` 保持旧 409 / `blocked` 语义）；带 `schedule` 创建跳过冷却。
- `GET /api/publish/bookings` → 预约列表（`waiting / due / missed / due_hit / needs_decision`，可取消）。
- `POST /api/publish/tasks/{id}/decision` → `override / send_now / wait / discard`（支持 `receipt_id` 或整任务待决策回执）。
- 后台 worker 每轮空转执行 `_tick_publish_bookings` 调度到点预约（`_booking_enqueued` 去重）；启动恢复 `_recover_locked` 保留未来预约、把过期预约标为 `wait_missed` 待提醒，并在任务中断时取消尚未到点的 pending 预约。
- 未新增共享核心状态 / 字段：复用 #22 的 `needs_decision` 与 `rate_limit*` / `wait_until*`（桌面在 `rate_limit` 对象内保存 `decision / source / reason / override_event / wait_booking / wait_due_hit / previous_wait_until / wait_missed / wait_missed_at`）。