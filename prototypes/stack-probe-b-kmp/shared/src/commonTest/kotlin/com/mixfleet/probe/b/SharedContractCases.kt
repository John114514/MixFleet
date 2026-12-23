package com.mixfleet.probe.b

import kotlinx.serialization.decodeFromString
import kotlinx.serialization.json.*

/** Platform-neutral fixture reader; JVM reads repo files, Android reads bundled assets. */
interface ContractFixtures {
    fun readJson(relative: String): String
}

data class SuiteResult(val name: String, val passed: Int, val failed: List<String>)

/** Executes the shared contract cases and goldens against the KMP commonMain core. */
class SharedContractCases(private val fixtures: ContractFixtures) {
    private fun load(relative: String): JsonObject =
        ContractJson.default.parseToJsonElement(fixtures.readJson(relative)).jsonObject

    private fun assertError(spec: JsonObject, block: () -> Unit) {
        try {
            block()
            throw AssertionError("expected ContractException but succeeded")
        } catch (e: ContractException) {
            val contains = MixPlanner.asText(spec["message_contains"]) ?: ""
            if (contains.isNotEmpty() && contains !in e.messageText) {
                throw AssertionError("expected message to contain '$contains', got '${e.messageText}'")
            }
            if (spec["hint_required"]?.jsonPrimitive?.booleanOrNull == true && e.hintText.isEmpty()) {
                throw AssertionError("expected non-empty hint for '${e.messageText}'")
            }
        }
    }

    fun runPlanCases(): SuiteResult {
        val data = load("cases/plan.cases.json")
        val failures = mutableListOf<String>()
        var passed = 0
        for (case in data["cases"]!!.jsonArray) {
            val id = case.jsonObject["id"]!!.jsonPrimitive.content
            try {
                val actual = MixPlanner.planContract(case.jsonObject)
                val expect = case.jsonObject["expect"]!!.jsonObject
                val actualJson = ContractJson.default.encodeToJsonElement(MixPlan.serializer(), actual).jsonObject
                for (key in listOf("options", "items", "summary")) {
                    JsonAssert.assertEqual(expect.getValue(key), actualJson.getValue(key), "$id.$key")
                }
                passed++
            } catch (e: Throwable) {
                if (case.jsonObject["expect_error"] != null || case.jsonObject["error"] != null) {
                    try {
                        assertError(case.jsonObject["expect_error"]?.jsonObject ?: case.jsonObject["error"]!!.jsonObject) {
                            MixPlanner.planContract(case.jsonObject)
                        }
                        passed++
                    } catch (e2: Throwable) {
                        failures.add("$id: $e2")
                    }
                } else failures.add("$id: $e")
            }
        }
        return SuiteResult("plan.cases", passed, failures)
    }

    fun runRenderGolden(): SuiteResult {
        val data = load("golden/render_spec.golden.json")
        val failures = mutableListOf<String>()
        var passed = 0
        for (case in data["cases"]!!.jsonArray) {
            val id = case.jsonObject["id"]!!.jsonPrimitive.content
            try {
                val probes = ContractJson.default.decodeFromJsonElement<List<Probe>>(case.jsonObject["probes"]!!)
                val spec = RenderSpecBuilder.build(case.jsonObject["config"]!!.jsonObject, case.jsonObject["item"]!!.jsonObject, probes)
                val actual = ContractJson.default.encodeToJsonElement(RenderSpec.serializer(), spec)
                JsonAssert.assertEqual(case.jsonObject["expect"]!!, actual, id)
                passed++
            } catch (e: Throwable) {
                failures.add("$id: $e")
            }
        }
        return SuiteResult("render_spec.golden", passed, failures)
    }

    fun runRenderSpecCases(): SuiteResult {
        val data = load("cases/render_spec.cases.json")
        val failures = mutableListOf<String>()
        var passed = 0
        for (case in data["cases"]!!.jsonArray) {
            val id = case.jsonObject["id"]!!.jsonPrimitive.content
            val config = case.jsonObject["config"]!!.jsonObject
            val item = case.jsonObject["item"]!!.jsonObject
            val probes = ContractJson.default.decodeFromJsonElement<List<Probe>>(case.jsonObject["probes"]!!)
            val font = if ("font" in case.jsonObject) MixPlanner.asText(case.jsonObject["font"]) else "<FONT>"
            try {
                val actual = RenderSpecBuilder.build(config, item, probes, font = font)
                val expect = case.jsonObject["expect"]!!.jsonObject
                for (key in listOf("width", "height", "expected_duration", "title_file", "title_text")) {
                    val actualValue: JsonElement = when (key) {
                        "width" -> JsonPrimitive(actual.width)
                        "height" -> JsonPrimitive(actual.height)
                        "expected_duration" -> JsonPrimitive(actual.expectedDuration)
                        "title_file" -> actual.titleFile?.let { JsonPrimitive(it) } ?: JsonNull
                        else -> actual.titleText?.let { JsonPrimitive(it) } ?: JsonNull
                    }
                    JsonAssert.assertEqual(expect.getValue(key), actualValue, "$id.$key")
                }
                val argsContains = (expect["args_contains"] as? JsonArray)?.mapNotNull { MixPlanner.asText(it) } ?: emptyList()
                for (token in argsContains) {
                    if (token !in actual.args) throw AssertionError("$id: args missing '$token'")
                }
                val filterContains = (expect["filter_contains"] as? JsonArray)?.mapNotNull { MixPlanner.asText(it) } ?: emptyList()
                for (fragment in filterContains) {
                    if (fragment !in actual.filterComplex) throw AssertionError("$id: filter missing '$fragment'")
                }
                passed++
            } catch (e: Throwable) {
                val errSpec = case.jsonObject["expect_error"]?.jsonObject
                if (errSpec != null) {
                    try {
                        assertError(errSpec) { RenderSpecBuilder.build(config, item, probes, font = font) }
                        passed++
                    } catch (e2: Throwable) {
                        failures.add("$id: $e2")
                    }
                } else failures.add("$id: $e")
            }
        }
        return SuiteResult("render_spec.cases", passed, failures)
    }

    fun runTaskStateCases(): SuiteResult {
        val data = load("cases/task_state.cases.json")
        val failures = mutableListOf<String>()
        var passed = 0
        fun check(id: String, block: () -> Unit) {
            try { block(); passed++ } catch (e: Throwable) { failures.add("$id: $e") }
        }
        for ((kind, states) in data["vocabularies"]!!.jsonObject) {
            check("vocabulary.$kind") {
                val expected = states.jsonArray.map { it.jsonPrimitive.content }
                if (expected != TaskStateMachine.STATES_BY_KIND[kind]) throw AssertionError("$kind vocabulary mismatch")
            }
        }
        for (c in data["transition_cases"]!!.jsonArray) {
            val o = c.jsonObject
            check("transition.${o["kind"]}.${o["from"]}->${o["to"]}") {
                val actual = TaskStateMachine.canTransition(
                    o["kind"]!!.jsonPrimitive.content, o["from"]!!.jsonPrimitive.content, o["to"]!!.jsonPrimitive.content,
                )
                if (actual != o["allowed"]!!.jsonPrimitive.boolean) throw AssertionError("expected ${o["allowed"]}, got $actual")
            }
        }
        for (c in data["terminal_cases"]!!.jsonArray) {
            val o = c.jsonObject
            check("terminal.${o["kind"]}.${o["status"]}") {
                val actual = TaskStateMachine.isTerminal(o["kind"]!!.jsonPrimitive.content, o["status"]!!.jsonPrimitive.content)
                if (actual != o["terminal"]!!.jsonPrimitive.boolean) throw AssertionError("expected ${o["terminal"]}, got $actual")
            }
        }
        for (c in data["recovery_cases"]!!.jsonArray) {
            val o = c.jsonObject
            check("recovery.${o["kind"]}.${o["status"]}") {
                val actual = TaskStateMachine.recoveryRule(o["kind"]!!.jsonPrimitive.content, o["status"]!!.jsonPrimitive.content)
                JsonAssert.assertEqual(o["expect"]!!, ContractJson.default.encodeToJsonElement(actual), "recovery")
            }
        }
        for (c in data["step_policy_cases"]!!.jsonArray) {
            val o = c.jsonObject
            check("step.${o["step_type"]}") {
                val args = o["args"]!!.jsonArray
                val key = when (o["step_type"]!!.jsonPrimitive.content) {
                    "render" -> TaskStateMachine.renderStepKey(args[0].jsonPrimitive.content, args[1].jsonPrimitive.int)
                    else -> TaskStateMachine.publishStepKey(args[0].jsonPrimitive.content, args[1].jsonPrimitive.content)
                }
                if (key != o["expect_key"]!!.jsonPrimitive.content) throw AssertionError("step key $key")
                val crash = TaskStateMachine.crashStepOutcome(o["step_type"]!!.jsonPrimitive.content)
                if (crash != o["expect_crash_outcome"]!!.jsonPrimitive.content) throw AssertionError("crash outcome $crash")
            }
        }
        for (c in data["outcome_unknown_cases"]!!.jsonArray) {
            val o = c.jsonObject
            check("outcome_unknown.${o["status"]}.${o["message"]}") {
                val actual = TaskStateMachine.receiptOutcomeUnknown(
                    o["status"]!!.jsonPrimitive.content,
                    o["message"]?.jsonPrimitive?.content ?: "",
                    o["hint"]?.jsonPrimitive?.content ?: "",
                )
                if (actual != o["expect"]!!.jsonPrimitive.boolean) throw AssertionError("expected ${o["expect"]}, got $actual")
            }
        }
        return SuiteResult("task_state.cases", passed, failures)
    }

    fun runPublishCases(): SuiteResult {
        val data = load("cases/publish.cases.json")
        val failures = mutableListOf<String>()
        var passed = 0
        fun check(id: String, block: () -> Unit) {
            try { block(); passed++ } catch (e: Throwable) { failures.add("$id: $e") }
        }
        check("platforms") {
            val actual = ContractJson.default.encodeToJsonElement(PublishContract.platformsPublic())
            val expected = data["platforms"]!!
            // Compare only contract-exposed keys, ignoring internal defaults.
            for (i in 0 until expected.jsonArray.size) {
                val e = expected.jsonArray[i].jsonObject
                val a = actual.jsonArray[i].jsonObject
                for (key in e.keys) JsonAssert.assertEqual(e.getValue(key), a.getValue(key), "platforms[$i].$key")
            }
        }
        for (c in data["field_cases"]!!.jsonArray) {
            val o = c.jsonObject
            check("field.${o["id"]}") {
                val block = {
                    val spec = PublishContract.getPlatform(o["platform"]!!.jsonPrimitive.content)
                    val tags = PublishContract.parseTags(o["tags"])
                    val (title, desc, list) = PublishContract.validateFields(
                        spec, o["title"]?.jsonPrimitive?.content ?: "", o["desc"]?.jsonPrimitive?.content ?: "", tags,
                    )
                    val expect = o["expect"]!!.jsonObject
                    if (title != expect["title"]?.jsonPrimitive?.content) throw AssertionError("title=$title")
                    if (desc != expect["desc"]?.jsonPrimitive?.content) throw AssertionError("desc=$desc")
                    JsonAssert.assertEqual(expect["tags"]!!, ContractJson.default.encodeToJsonElement(list), "tags")
                }
                val errSpec = o["expect_error"]?.jsonObject
                if (errSpec != null) assertError(errSpec, block) else block()
            }
        }
        for (c in data["schedule_cases"]!!.jsonArray) {
            val o = c.jsonObject
            check("schedule.${o["id"]}") {
                val block = {
                    val spec = PublishContract.getPlatform(o["platform"]!!.jsonPrimitive.content)
                    val actual = PublishContract.validateSchedule(
                        spec, o["value"]?.jsonPrimitive?.content ?: "", o["now"]!!.jsonPrimitive.content,
                    )
                    if (actual != (o["expect"]?.jsonPrimitive?.content ?: "")) throw AssertionError("schedule=$actual")
                }
                val errSpec = o["expect_error"]?.jsonObject
                if (errSpec != null) assertError(errSpec, block) else block()
            }
        }
        for (c in data["alias_cases"]!!.jsonArray) {
            val o = c.jsonObject
            check("alias.${o["id"]}") {
                val block = {
                    val actual = PublishContract.validateAlias(
                        o["platform"]!!.jsonPrimitive.content, o["alias"]?.jsonPrimitive?.content ?: "",
                    )
                    if (o["expect"] != null && actual != o["expect"]!!.jsonPrimitive.content) throw AssertionError("alias=$actual")
                }
                val errSpec = o["expect_error"]?.jsonObject
                if (errSpec != null) assertError(errSpec, block) else block()
            }
        }
        for (c in data["hint_cases"]!!.jsonArray) {
            val o = c.jsonObject
            check("hint.${o["id"]}") {
                val (message, hint) = PublishContract.failureHint(o["output"]!!.jsonPrimitive.content)
                for (token in o["expect_contains"]!!.jsonArray.mapNotNull { MixPlanner.asText(it) }) {
                    if (token !in "$message $hint") throw AssertionError("missing '$token' in '$message $hint'")
                }
            }
        }
        return SuiteResult("publish.cases", passed, failures)
    }

    fun runSettingsCases(): SuiteResult {
        val data = load("cases/settings.cases.json")
        val failures = mutableListOf<String>()
        var passed = 0
        for (c in data["cases"]!!.jsonArray) {
            val o = c.jsonObject
            val id = o["id"]!!.jsonPrimitive.content
            try {
                var current = StorageSchema.defaultSettings()
                if (o["initial"] != null) {
                    current = StorageSchema.coerceSettings(o["initial"]!!.jsonObject)
                }
                for (patch in (o["updates"] as? JsonArray) ?: emptyList()) {
                    current = StorageSchema.mergeSettings(current, patch.jsonObject)
                }
                JsonAssert.assertEqual(o["expect"]!!, current, id)
                for (forbidden in (o["forbidden_raw_keys"] as? JsonArray) ?: emptyList()) {
                    if (forbidden.jsonPrimitive.content in current) throw AssertionError("forbidden key leaked")
                }
                passed++
            } catch (e: Throwable) {
                failures.add("$id: $e")
            }
        }
        return SuiteResult("settings.cases", passed, failures)
    }

    fun runAll(): List<SuiteResult> = listOf(
        runPlanCases(), runRenderGolden(), runRenderSpecCases(),
        runTaskStateCases(), runPublishCases(), runSettingsCases(),
    )
}
