package io.github.rob901.homenet

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Checkbox
import androidx.compose.material3.CheckboxDefaults
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.launch
import kotlin.math.roundToInt

// ================================================================ Speed Check

@Composable
fun SpeedScreen(snap: Snapshot?, cfg: Config, onSaved: () -> Unit) {
    val p = LocalPalette.current
    val scope = rememberCoroutineScope()
    var name by remember { mutableStateOf("") }
    var withSpeed by remember { mutableStateOf(true) }
    var busy by remember { mutableStateOf(false) }
    var msg by remember { mutableStateOf<String?>(null) }
    var live by remember { mutableStateOf<Triple<Double?, Double?, Double?>?>(null) }

    Column(Modifier.fillMaxSize().padding(horizontal = 12.dp).verticalScrollable()) {
        Gap(12)
        HCard {
            var me: ApClient? = null
            var meAp: String? = null
            snap?.aps?.forEach { ap -> ap.clients.forEach { if (it.you) { me = it; meAp = ap.name } } }
            val m = me
            if (m == null) Muted(if (snap == null) "Waiting for data…" else "This phone isn't connected to any AP right now.")
            else Row(verticalAlignment = Alignment.CenterVertically) {
                ApDot(meAp, 12); HGap()
                Ink("${apLabel(meAp)} · ${band(m.band)}", Modifier.weight(1f))
                Ink("${m.signal ?: "–"} dBm", bold = true); HGap()
                SignalPill(m.signal)
            }
            Gap(12)
            OutlinedTextField(name, { name = it.take(60) }, Modifier.fillMaxWidth(), singleLine = true,
                placeholder = { Text("Spot, e.g. kitchen") }, enabled = !busy)
            Row(verticalAlignment = Alignment.CenterVertically, modifier = Modifier.padding(top = 4.dp)
                .clickable(enabled = !busy) { withSpeed = !withSpeed }) {
                Checkbox(withSpeed, { withSpeed = it }, enabled = !busy,
                    colors = CheckboxDefaults.colors(checkedColor = p.ink, checkmarkColor = p.page, uncheckedColor = p.ink2))
                Ink("Include a speed test (~12 s, phone ↔ E5)", size = 14.sp)
            }
            Button(
                onClick = {
                    busy = true
                    scope.launch {
                        try {
                            val speed = if (withSpeed) {
                                live = Triple(null, null, null)
                                SpeedRunner.run(cfg, { msg = it }) { a, b, c -> live = Triple(a, b, c) }
                            } else null
                            msg = "Saving…"
                            val r = WifiApi.saveSpot(cfg, name.trim().ifBlank { "unnamed" }, speed)
                            val s = r.spot
                            msg = if (r.ok && s != null) {
                                name = ""
                                onSaved()
                                "Saved “${s.spot}”: ${s.signalAvg} dBm on ${apLabel(s.ap)}" +
                                    (speed?.let { " · ↓ ${mbps(it.down)} ↑ ${mbps(it.up)} Mbit/s" } ?: "")
                            } else "Not saved: ${r.error ?: "unknown error"}"
                        } catch (e: Exception) {
                            if (e is kotlinx.coroutines.CancellationException) throw e
                            msg = "Not saved: ${e.message ?: "lost connection"}"
                        } finally {
                            busy = false
                        }
                    }
                },
                enabled = !busy,
                modifier = Modifier.fillMaxWidth().padding(top = 6.dp),
                colors = ButtonDefaults.buttonColors(containerColor = p.ink, contentColor = p.page),
            ) { Text(if (busy) "Working…" else "Save this spot", fontWeight = FontWeight.SemiBold) }
            live?.let { (ping, down, up) ->
                Row(Modifier.fillMaxWidth().padding(top = 14.dp)) {
                    LiveMeta("Ping ms", ping?.roundToInt()?.toString() ?: "–", Modifier.weight(1f))
                    LiveMeta("Down Mbit/s", down?.let { mbps(it) } ?: "–", Modifier.weight(1f))
                    LiveMeta("Up Mbit/s", up?.let { mbps(it) } ?: "–", Modifier.weight(1f))
                }
            }
            Muted(msg ?: "Stand still while it runs. Signal is averaged over the last 10 s; the speed test measures " +
                "your Wi-Fi + mesh to the E5, not the internet.", Modifier.padding(top = 10.dp), size = 12.sp)
        }
        val spots = snap?.spots.orEmpty()
        if (spots.isNotEmpty()) {
            Gap(16)
            SectionTitle("Saved spots")
            HCard {
                spots.asReversed().forEachIndexed { i, s -> SpotRow(s, i == 0) }
            }
        }
        Gap(24)
    }
}

@Composable
private fun LiveMeta(label: String, value: String, modifier: Modifier) {
    Column(modifier) {
        Muted(label, size = 12.sp)
        Ink(value, size = 22.sp, bold = true)
    }
}

@Composable
private fun SpotRow(s: Spot, first: Boolean) {
    val p = LocalPalette.current
    val sig = s.signalAvg.toDoubleOrNull()?.roundToInt()
    val speed = s.downMbps.toDoubleOrNull()?.let { d ->
        "↓ ${mbps(d)} · ↑ ${mbps(s.upMbps.toDoubleOrNull())} Mbit/s" +
            (s.pingMs.toDoubleOrNull()?.let { " · ${it.roundToInt()} ms" } ?: "")
    }
    HRow(first = first, sub = "${apLabel(s.ap)} · ${band(s.band)} · ${s.time.drop(11).take(5)} · " +
        "range ${s.signalMin} to ${s.signalMax}") {
        ApDot(s.ap)
        Column(Modifier.weight(1f)) {
            Ink(s.spot, bold = true)
            speed?.let { Ink(it, size = 13.sp) }
        }
        Column(horizontalAlignment = Alignment.End) {
            Ink("${sig ?: "–"} dBm")
            SignalPill(sig)
        }
    }
    val frac = (((sig ?: -90) + 90) / 60f).coerceIn(0f, 1f)
    val color = levelColor(rate(sig).second)
    Canvas(Modifier.fillMaxWidth().padding(bottom = 8.dp).height(6.dp)) {
        drawRoundRect(p.grid, cornerRadius = CornerRadius(3.dp.toPx()))
        drawRoundRect(color, size = Size(size.width * frac, size.height), cornerRadius = CornerRadius(3.dp.toPx()))
    }
}
