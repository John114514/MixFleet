# 23: 桌面端发布改为「提醒 + 用户选」并支持到点自动发

**What to build:** 桌面端删掉自己那份频率保护判断，改调共享核心同一个预检与决策接口。点「立即发布」时逐账号预检：未命中的账号照常提交；被限频的账号不再返回 409 让整批失败，而是弹提醒「账号「X」还在频率保护，约 N 分钟后（HH:MM，本地时间）可再发」，给两个按钮：「现在仍要发」（用显式覆盖提交，正常记账并留覆盖事件）和「到点自动发」（登记预约，冷却结束 / 每日上限解除的较晚时刻自动提交并通知）。预约在发布列表可见、可取消、跨重启保留；到点应用未运行则下次启动提示「立即发送 / 丢弃」；到点再次命中重新提醒，不静默失败也不顺延。定时发布随时可用、创建跳过冷却；提交前命中频率保护时同样提醒 + 用户选，不再静默置「已拦截」。提醒不打断发布表单填写（标题、简介、标签保留）。默认 API 拒绝语义保持旧行为。

**Blocked by:** #22 频率保护收编进共享核心（唯一一份逻辑）

**Status:** done

- [x] 桌面端不再保留独立频率保护判断，立即发布与提交前检查都调用共享核心同一接口
- [x] 立即发布命中频率保护不出现 409：弹本地时间提醒（HH:MM + 剩余分钟）与「现在仍要发 / 到点自动发」两选项，表单输入保留
- [x] 批量提交中仅被限频账号进入待决策，其余账号照常提交，不连坐
- [x] 「现在仍要发」成功提交，回执成功、attempt 与 24 小时次数增加、冷却重置，并记录显式覆盖事件
- [x] 「到点自动发」预约持久化、列表可见可取消、到点自动提交成功且只执行一次并通知；应用未运行时下次启动提示立即发送 / 丢弃；到点再次命中重新提醒
- [x] 定时发布创建不被冷却拦，提交前命中走提醒 + 两选项而非 `blocked`；默认 `reject` 调用仍返回原 409 / `blocked`
- [x] 现有桌面测试与核心测试全过，并留下 Windows 桌面对话框截图与回执证据

**实现摘要（2026-12-23）**

- 删除了 `mixfleet/publishing.py` 中的旧 `_rate_limit_locked`，改为 `_rate_limit_preflight_locked` 统一调用核心 FFI `publish.rate_limit_preflight`（传入 `state` / `settings` / `account_id` / `platform` / `now` / `tz_offset_minutes`）；模块级 `_normalize_rate_decision` 归一 `reject / override / wait`。
- 创建阶段：`_validate_target_locked` 对默认 `reject` 保持 409 `rate_limited`；`override` 记录 `rate_limit` 快照与 `override_intent`；`wait` 登记 `wait_until / wait_until_epoch_seconds` 与 `rate_limit.wait_booking`，回执保持 `pending`、任务 `queued`；`_prepare_publish_item_locked` 支持 payload/item/target 三级 `rate_limit_decision`；带 `schedule` 创建跳过冷却。
- 提交阶段：`_begin_receipt` 调核心预检；立即发布默认 `reject` 仍 `blocked`；定时发布与 `wait` 到点再命中一律转 `needs_decision`（不写 attempt、不调用端口，`wait_due_hit` / `previous_wait_until` 保留再次决策上下文）；`override` 记录事件并正常提交。
- 决策与预约：新增 `preflight_publish_targets` / `list_publish_bookings` / `decide_publish_rate_limit(task_id, decision in override|send_now|wait|discard)`；`override` 写入 `rate_limit_override.events`、回执 `rate_limit.override_event` 和日志 `[频率保护] 用户显式覆盖频率保护：…`；到点调度 `_tick_publish_bookings` + `_booking_enqueued` 去重保证只执行一次；`cancel_publish_task` / `discard` 可取消预约；`resume_publish_task` / `retry_publish_task` 不重跑预约与待决策。
- 跨重启：`core._recover_locked` 保留未来预约等待调度；过期预约标记 `rate_limit.wait_missed` 并置任务 `needs_decision`，首轮轮询弹「预约已到点，应用当时未运行」（立即发送 / 丢弃）；`running` 中断时未来到点的 pending 预约置 `cancelled`。
- 服务端新增 `POST /api/publish/preflight`、`GET /api/publish/bookings`、`POST /api/publish/tasks/{id}/decision`。
- 前端：立即发布前逐账号预检，命中账号依次弹「频率保护提醒」；关闭弹窗取消整次提交并保留表单；选择后所有账号一起提交，`wait` 账号登记预约。新增「到点自动发预约」卡片（可见、可取消、错过/再命中可处理）；轮询自动弹出 `needs_decision` 提醒并按 `decisionShown` 去重；到点自动提交成功后 toast 通知（localStorage 去重）；任务/回执行展示预约时间与「处理提醒 / 取消预约」。
- 验证：新增 `tests/test_desktop_rate_limit_decision.py`（9 tests）并更新 `tests/test_publish_adapter.py` 定时场景断言；`python -m unittest discover -s tests` 全量 **163 tests OK**；Windows Chrome 实测截图与回执见 `docs/reports/desktop-publish-remind-and-choose/`（摘要见 `docs/reports/desktop-publish-remind-and-choose.md`）。
- 文档：`docs/contracts/publish-and-accounts.md` §4.4/§5.2/§6、`docs/contracts/task-state-machine.md`、`docs/architecture/desktop-shared-core.md` 已同步桌面现状。