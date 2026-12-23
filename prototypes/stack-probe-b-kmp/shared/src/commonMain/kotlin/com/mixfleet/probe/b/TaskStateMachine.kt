package com.mixfleet.probe.b

/** Port of mixfleet/contracts/states.py (contract v1). Pure, no platform APIs. */
object TaskStateMachine {
    val TASK_STATUSES = listOf("queued", "running", "paused", "cancelled", "completed", "partial", "failed", "interrupted")
    val MIX_ITEM_STATUSES = listOf("pending", "running", "success", "failed", "cancelled")
    val RECEIPT_STATUSES = listOf("pending", "running", "success", "failed", "blocked", "cancelled")
    val PREVIEW_STATUSES = listOf("queued", "running", "ready", "failed")
    val LOGIN_STATUSES = listOf("running", "succeeded", "failed", "cancelled")
    val ACCOUNT_STATUSES = listOf("unknown", "valid", "expired", "error")

    private val taskTable = mapOf(
        "queued" to setOf("running", "paused", "cancelled"),
        "running" to setOf("paused", "cancelled", "completed", "partial", "failed", "interrupted"),
        "paused" to setOf("queued", "cancelled"),
        "interrupted" to setOf("queued"),
        "failed" to setOf("queued"),
        "partial" to setOf("queued"),
        "cancelled" to setOf("queued"),
        "completed" to emptySet(),
    )

    val TRANSITIONS: Map<String, Map<String, Set<String>>> = mapOf(
        "mix_task" to taskTable,
        "publish_task" to taskTable,
        "mix_item" to mapOf(
            "pending" to setOf("running", "cancelled"),
            "running" to setOf("success", "failed", "cancelled"),
            "failed" to setOf("pending"),
            "cancelled" to setOf("pending"),
            "success" to emptySet(),
        ),
        "receipt" to mapOf(
            "pending" to setOf("running", "failed", "blocked", "cancelled"),
            "running" to setOf("success", "failed", "cancelled"),
            "failed" to setOf("pending"),
            "blocked" to setOf("pending"),
            "cancelled" to setOf("pending"),
            "success" to emptySet(),
        ),
        "preview" to mapOf(
            "queued" to setOf("running", "failed"),
            "running" to setOf("ready", "failed"),
            "ready" to emptySet(),
            "failed" to emptySet(),
        ),
        "login" to mapOf(
            "running" to setOf("succeeded", "failed", "cancelled"),
            "succeeded" to emptySet(),
            "failed" to emptySet(),
            "cancelled" to emptySet(),
        ),
        "account" to mapOf(
            "unknown" to setOf("unknown", "valid", "expired", "error"),
            "valid" to setOf("valid", "expired", "error"),
            "expired" to setOf("expired", "valid", "error"),
            "error" to setOf("error", "valid", "expired"),
        ),
    )

    val STATES_BY_KIND: Map<String, List<String>> = mapOf(
        "mix_task" to TASK_STATUSES,
        "publish_task" to TASK_STATUSES,
        "mix_item" to MIX_ITEM_STATUSES,
        "receipt" to RECEIPT_STATUSES,
        "preview" to PREVIEW_STATUSES,
        "login" to LOGIN_STATUSES,
        "account" to ACCOUNT_STATUSES,
    )

    val TERMINAL_STATES: Map<String, Set<String>> = TRANSITIONS.mapValues { (_, table) ->
        table.filterValues { it.isEmpty() }.keys
    }

    val ACTIVE_TASK_STATES = setOf("queued", "running")

    fun renderStepKey(taskId: String, index: Int): String = "mix:$taskId:item:$index"
    fun publishStepKey(taskId: String, receiptId: String): String = "publish:$taskId:receipt:$receiptId"

    fun canTransition(kind: String, src: String, dst: String): Boolean {
        val table = TRANSITIONS[kind] ?: return false
        val vocabulary = STATES_BY_KIND[kind] ?: return false
        return src in table && dst in vocabulary && dst in table.getValue(src)
    }

    fun isTerminal(kind: String, status: String): Boolean = status in (TERMINAL_STATES[kind] ?: emptySet())
    fun isActiveTask(status: String): Boolean = status in ACTIVE_TASK_STATES

    fun crashStepOutcome(stepType: String): String = when (stepType) {
        "render" -> "retryable"
        "publish" -> "manual_confirm"
        else -> throw ContractException("未知步骤类型：$stepType")
    }

    /** Returns action / new_status / step_action triple for a persisted status found at startup. */
    fun recoveryRule(kind: String, status: String): Map<String, String> {
        if (kind == "mix_task" || kind == "publish_task") {
            return when (status) {
                "queued" -> mapOf("action" to "requeue", "new_status" to "queued", "step_action" to "none")
                "running" -> mapOf(
                    "action" to "interrupt",
                    "new_status" to "interrupted",
                    "step_action" to if (kind == "mix_task") "fail_retryable" else "fail_outcome_unknown",
                )
                "paused" -> mapOf("action" to "keep_paused", "new_status" to "paused", "step_action" to "none")
                else -> mapOf("action" to "keep", "new_status" to status, "step_action" to "none")
            }
        }
        if (kind == "preview" || kind == "login") {
            return if (status == "queued" || status == "running") {
                mapOf("action" to "fail", "new_status" to "failed", "step_action" to "fail_retryable")
            } else {
                mapOf("action" to "keep", "new_status" to status, "step_action" to "none")
            }
        }
        if (kind == "account_check") {
            return if (status == "checking") {
                mapOf("action" to "clear_flag", "new_status" to "idle", "step_action" to "none")
            } else {
                mapOf("action" to "keep", "new_status" to "idle", "step_action" to "none")
            }
        }
        throw ContractException("未知任务类型：$kind")
    }

    fun receiptOutcomeUnknown(status: String, message: String = "", hint: String = ""): Boolean {
        if (status != "failed" && status != "cancelled") return false
        val text = "$message $hint"
        return listOf("结果未知", "是否已发出", "平台后台确认", "平台是否受理未知").any { it in text }
    }
}
