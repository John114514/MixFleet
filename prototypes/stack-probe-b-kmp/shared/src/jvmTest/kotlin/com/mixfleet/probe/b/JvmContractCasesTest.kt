package com.mixfleet.probe.b

import kotlin.test.Test
import kotlin.test.assertTrue

class JvmContractCasesTest {
    private val fixtures = object : ContractFixtures {
        override fun readJson(relative: String): String = JvmContractRoot.readJson(relative)
    }

    @Test
    fun allSharedContractCasesPassOnKmpJvmTarget() {
        val results = SharedContractCases(fixtures).runAll()
        val total = results.sumOf { it.passed }
        println("KMP shared contract cases: $total passed across ${results.size} suites")
        results.forEach {
            println("  ${it.name}: ${it.passed} passed, ${it.failed.size} failed")
            it.failed.forEach { f -> println("    FAIL $f") }
        }
        for (r in results) {
            assertTrue(r.failed.isEmpty(), "${r.name}: ${r.passed} passed, failures=${r.failed}")
        }
    }
}
