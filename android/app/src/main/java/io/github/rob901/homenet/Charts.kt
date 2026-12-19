package io.github.rob901.homenet

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.gestures.detectHorizontalDragGestures
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.drawText
import androidx.compose.ui.text.rememberTextMeasurer
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.delay
import kotlin.math.abs
import kotlin.math.floor
import kotlin.math.log10
import kotlin.math.pow

/** One drawn line: points (time, value) in one colour; dashed for APs without a colour of their own. */
data class ChartSeg(val points: List<Pair<Double, Double>>, val color: Color, val dashed: Boolean = false)

/** Rounds a maximum up to 1, 2 or 5 × 10^n (at least `floor`). */
fun niceMax(v: Double, floor: Double): Double {
    val x = maxOf(v, floor)
    val mag = 10.0.pow(floor(log10(x)))
    return listOf(1.0, 2.0, 5.0, 10.0).map { it * mag }.first { it >= x }
}

/**
 * A time chart with one value axis (never two). Tap or drag across it for a
 * crosshair and the reading at that time; it hides after a few seconds.
 */
@Composable
fun TimeChart(
    segments: List<ChartSeg>,
    t0: Double, t1: Double,
    yMin: Double, yMax: Double,
    yTicks: List<Double>, yLabel: (Double) -> String,
    xLabels: List<Pair<Double, String>>,
    description: String,
    tip: (Double) -> String?,
    height: Dp = 130.dp,
) {
    val p = LocalPalette.current
    val measurer = rememberTextMeasurer()
    val small = TextStyle(color = p.ink2, fontSize = 11.sp)
    val tipStyle = TextStyle(color = p.ink, fontSize = 12.sp)
    var selT by remember { mutableStateOf<Double?>(null) }
    LaunchedEffect(selT) { if (selT != null) { delay(4000); selT = null } }

    val left = 38.dp
    val right = 8.dp
    val top = 8.dp
    val bottom = 18.dp

    Canvas(
        Modifier.fillMaxWidth().height(height)
            .semantics { contentDescription = description }
            .pointerInput(t0, t1) {
                val l = left.toPx(); val r = right.toPx()
                fun tAt(x: Float) = t0 + ((x - l) / (size.width - l - r)).coerceIn(0f, 1f) * (t1 - t0)
                detectTapGestures { selT = tAt(it.x) }
            }
            .pointerInput(t0, t1) {
                val l = left.toPx(); val r = right.toPx()
                fun tAt(x: Float) = t0 + ((x - l) / (size.width - l - r)).coerceIn(0f, 1f) * (t1 - t0)
                detectHorizontalDragGestures { change, _ -> selT = tAt(change.position.x) }
            }
    ) {
        val l = left.toPx(); val r = right.toPx(); val tp = top.toPx(); val b = bottom.toPx()
        val w = size.width - l - r
        val h = size.height - tp - b
        fun x(t: Double) = l + ((t - t0) / (t1 - t0)).toFloat() * w
        fun y(v: Double) = tp + (1f - ((v - yMin) / (yMax - yMin)).toFloat().coerceIn(0f, 1f)) * h

        // recessive grid + value labels
        for (v in yTicks) {
            val yy = y(v)
            drawLine(p.grid, Offset(l, yy), Offset(l + w, yy), strokeWidth = 1.dp.toPx())
            val m = measurer.measure(yLabel(v), small)
            drawText(m, topLeft = Offset(l - 4.dp.toPx() - m.size.width, yy - m.size.height / 2f))
        }
        for ((t, label) in xLabels) {
            val m = measurer.measure(label, small)
            val xx = (x(t) - m.size.width / 2f).coerceIn(l, l + w - m.size.width)
            drawText(m, topLeft = Offset(xx, size.height - m.size.height))
        }
        // lines, 2 dp
        for (s in segments) {
            val pts = s.points.filter { it.first >= t0 }
            if (pts.isEmpty()) continue
            if (pts.size == 1) {
                drawCircle(s.color, 2.dp.toPx(), Offset(x(pts[0].first), y(pts[0].second)))
                continue
            }
            val path = Path().apply {
                pts.forEachIndexed { i, (t, v) -> if (i == 0) moveTo(x(t), y(v)) else lineTo(x(t), y(v)) }
            }
            drawPath(path, s.color, style = Stroke(
                width = 2.dp.toPx(), join = StrokeJoin.Round, cap = StrokeCap.Round,
                pathEffect = if (s.dashed) PathEffect.dashPathEffect(floatArrayOf(10f, 6f)) else null,
            ))
        }
        // crosshair + tooltip
        val st = selT
        if (st != null) {
            val text = tip(st)
            if (text != null) {
                val cx = x(st)
                drawLine(p.axis, Offset(cx, tp), Offset(cx, tp + h), strokeWidth = 1.dp.toPx())
                val m = measurer.measure(text, tipStyle)
                val pad = 6.dp.toPx()
                val bw = m.size.width + pad * 2
                val bx = (cx - bw / 2).coerceIn(l, l + w - bw)
                drawRoundRect(p.tipBg, Offset(bx, tp), Size(bw, m.size.height + pad * 2), CornerRadius(6.dp.toPx()))
                drawRoundRect(p.axis, Offset(bx, tp), Size(bw, m.size.height + pad * 2), CornerRadius(6.dp.toPx()),
                    style = Stroke(1.dp.toPx()))
                drawText(m, topLeft = Offset(bx + pad, tp + pad))
            }
        }
    }
}

/** Nearest point in time, for tooltips. */
fun <T> nearest(items: List<T>, t: Double, time: (T) -> Double): T? = items.minByOrNull { abs(time(it) - t) }

/** Internet use for one direction (download or upload): one series, one axis. */
@Composable
fun WanChart(wan: List<List<Double>>, index: Int, color: Color, what: String) {
    val pts = wan.mapNotNull { r -> if (r.size > index) r[0] to r[index] else null }
    if (pts.size < 2) {
        Muted("Collecting… (a reading every few seconds)", Modifier.padding(vertical = 30.dp))
        return
    }
    val t1 = pts.last().first
    val t0 = t1 - 1800
    val shown = pts.filter { it.first >= t0 }
    val max = niceMax(shown.maxOf { it.second }, if (index == 1) 1.0 else 0.2)
    TimeChart(
        segments = listOf(ChartSeg(shown, color)),
        t0 = t0, t1 = t1, yMin = 0.0, yMax = max,
        yTicks = listOf(0.0, max / 2, max), yLabel = { mbps(it) },
        xLabels = listOf(t0 to "30 min ago", t1 - 900 to "15 min", t1 to "now"),
        description = "$what over the last 30 minutes, Mbit/s",
        tip = { t -> nearest(shown, t) { it.first }?.let { "${clock(it.first, true)} · $what ${mbps(it.second)} Mbit/s" } },
        height = 110.dp,
    )
}

/** Signal over time, coloured by the AP it was connected to; legend below. */
@Composable
fun SignalChart(points: List<SignalPoint>, what: String) {
    val p = LocalPalette.current
    if (points.size < 2 || points.last().t - points.first().t < 20) {
        Muted("Collecting… (a reading every few seconds)", Modifier.padding(vertical = 30.dp))
        return
    }
    val t0 = points.first().t
    val t1 = points.last().t
    // one segment per run on the same AP
    val segs = mutableListOf<ChartSeg>()
    var run = mutableListOf<Pair<Double, Double>>()
    var runAp = points.first().ap
    for (pt in points) {
        if (pt.ap != runAp) {
            if (run.isNotEmpty()) segs += seg(p, runAp, run)
            run = mutableListOf()
            runAp = pt.ap
        }
        run += pt.t to pt.dbm.toDouble()
    }
    if (run.isNotEmpty()) segs += seg(p, runAp, run)
    val mins = ((t1 - t0) / 60).toInt().coerceAtLeast(1)
    TimeChart(
        segments = segs, t0 = t0, t1 = t1, yMin = -90.0, yMax = -30.0,
        yTicks = listOf(-90.0, -72.0, -60.0, -30.0), yLabel = { it.toInt().toString() },
        xLabels = listOf(t0 to "$mins min ago", t1 to "now"),
        description = "$what signal strength over the last $mins minutes, by access point",
        tip = { t -> nearest(points, t) { it.t }?.let { "${clock(it.t, true)} · ${it.dbm} dBm · ${apLabel(it.ap)}" } },
        height = 150.dp,
    )
    // legend: every AP seen, dot + name (dashed sample for APs without a colour)
    val seen = points.map { it.ap }.distinct()
    if (seen.size >= 1) {
        Row(Modifier.fillMaxWidth().padding(top = 6.dp), horizontalArrangement = Arrangement.spacedBy(14.dp)) {
            seen.forEach { ap ->
                Row(verticalAlignment = Alignment.CenterVertically) {
                    ApDot(ap)
                    Box(Modifier.width(5.dp))
                    Muted(apLabel(ap), size = 12.sp)
                }
            }
        }
    }
}

private fun seg(p: Palette, ap: String, pts: List<Pair<Double, Double>>): ChartSeg {
    val c = p.apColor(ap)
    return ChartSeg(pts.toList(), c ?: p.ink2, dashed = c == null)
}
