package com.mixfleet.stackprobe

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.chaquo.python.Python
import org.json.JSONObject
import java.io.File

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val autorun = intent.getStringExtra("autorun") ?: ""
        val recovered = SliceRunner.recoverIfNeeded(this, File(filesDir, "probe_task_state.json"))
        setContent {
            MaterialTheme {
                ProbeScreen(autorun = autorun, recovered = recovered ?: "")
            }
        }
    }
}

private fun readPythonVersion(): String =
    try {
        Python.getInstance().getModule("sys").get("version").toString().lineSequence().first()
    } catch (e: Throwable) {
        "unavailable: $e"
    }

@Composable
private fun ProbeScreen(autorun: String, recovered: String) {
    val context = LocalContext.current
    val controller = remember { ProbeController(context) }
    var busy by remember { mutableStateOf(false) }
    var status by remember { mutableStateOf("就绪") }
    var resultJson by remember { mutableStateOf("") }
    var recoveredText by remember { mutableStateOf(recovered) }
    val pythonVersion = remember { readPythonVersion() }

    val picker = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri != null) {
            try {
                val path = controller.importFromUri(uri, "saf_import.mp4")
                status = "已通过 SAF 导入到应用私有目录：$path"
            } catch (e: Throwable) {
                status = "SAF 导入失败：$e"
            }
        }
    }

    fun start(action: String) {
        if (busy) return
        busy = true
        status = "正在运行：$action …"
        resultJson = ""
        controller.run(action) { json ->
            busy = false
            resultJson = json
            val ok = try {
                JSONObject(json).optBoolean("ok")
            } catch (_: Exception) {
                false
            }
            status = if (ok) "完成：$action" else "失败：$action"
        }
    }

    LaunchedEffect(Unit) {
        if (autorun.isNotEmpty()) {
            start(autorun)
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .verticalScroll(rememberScrollState())
            .padding(16.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        Text("MixFleet 竖切探针 A · Python + Chaquopy", style = MaterialTheme.typography.titleMedium)
        Text("Python：$pythonVersion", fontSize = 12.sp)
        Text("状态：$status", fontSize = 13.sp)
        if (busy) {
            Row(verticalAlignment = androidx.compose.ui.Alignment.CenterVertically) {
                CircularProgressIndicator(modifier = Modifier.height(20.dp))
                Spacer(modifier = Modifier.height(4.dp))
                Text("  运行中…", fontSize = 13.sp)
            }
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Button(onClick = { start("slice") }, enabled = !busy) { Text("运行竖切（6s）") }
            Button(onClick = { start("bench60") }, enabled = !busy) { Text("60s 基准") }
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            OutlinedButton(onClick = { picker.launch(arrayOf("video/*")) }, enabled = !busy) { Text("导入素材（SAF）") }
        }
        if (recoveredText.isNotEmpty()) {
            Card(modifier = Modifier.fillMaxWidth()) {
                Text(recoveredText, fontSize = 11.sp, fontFamily = FontFamily.Monospace, modifier = Modifier.padding(8.dp))
            }
        }
        if (resultJson.isNotEmpty()) {
            Card(modifier = Modifier.fillMaxWidth()) {
                Text(
                    prettySummary(resultJson),
                    fontSize = 12.sp,
                    fontFamily = FontFamily.Monospace,
                    modifier = Modifier.padding(10.dp),
                )
            }
        }
        Text(
            "素材目录：${controller.inputDir.absolutePath}\n输出目录：${controller.workDir.absolutePath}",
            fontSize = 10.sp,
        )
    }
}

private fun prettySummary(resultJson: String): String {
    return try {
        val obj = JSONObject(resultJson)
        if (!obj.optBoolean("ok")) {
            return "ok=false\nerror=" + obj.optString("error") + "\n" + obj.optString("traceback")
        }
        val steps = obj.optJSONObject("steps")
        val timings = obj.optJSONObject("timings_ms")
        val receipt = steps?.optJSONObject("publish")?.optJSONObject("receipt")
        val render = steps?.optJSONObject("render")
        buildString {
            appendLine("ok=true")
            appendLine("import : " + steps?.optJSONObject("import"))
            appendLine("probe  : " + steps?.optJSONObject("probe"))
            appendLine("render : " + render)
            appendLine("receipt: status=" + receipt?.optString("status") + " outcome_unknown=" + receipt?.optBoolean("outcome_unknown") + " platform=" + receipt?.optString("platform_name"))
            appendLine("timings_ms: " + timings)
            append("boundary_calls: " + obj.optJSONArray("boundary_calls")?.length())
        }
    } catch (e: Exception) {
        resultJson.take(2000)
    }
}
