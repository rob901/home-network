package io.github.rob901.homenet

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.TextUnit
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import java.text.SimpleDateFormat
import java.util.Calendar
import java.util.Date
import java.util.Locale
import kotlin.math.roundToInt

// ---------------------------------------------------------------- layout pieces

/** Section heading, like the dashboard's h2: small, uppercase, secondary ink. */
@Composable
fun SectionTitle(text: String, modifier: Modifier = Modifier, trailing: String? = null) {
    val p = LocalPalette.current
    Row(modifier.fillMaxWidth().padding(start = 4.dp, end = 4.dp, top = 18.dp, bottom = 6.dp),
        verticalAlignment = Alignment.Bottom) {
        Text(text.uppercase(), color = p.ink2, fontSize = 13.sp, fontWeight = FontWeight.SemiBold,
            letterSpacing = 0.6.sp, modifier = Modifier.weight(1f))
        if (trailing != null) Text(trailing, color = p.ink2, fontSize = 12.sp)
    }
}

/** The dashboard's card: surface colour, rounded, a faint shadow. */
@Composable
fun HCard(modifier: Modifier = Modifier, content: @Composable ColumnScope.() -> Unit) {
    val p = LocalPalette.current
    Surface(modifier.fillMaxWidth(), shape = RoundedCornerShape(14.dp), color = p.surface,
        shadowElevation = if (p.dark) 0.dp else 1.dp) {
        Column(Modifier.padding(14.dp), content = content)
    }
}

@Composable
fun Muted(text: String, modifier: Modifier = Modifier, size: TextUnit = 13.sp, maxLines: Int = Int.MAX_VALUE) {
    Text(text, modifier, color = LocalPalette.current.ink2, fontSize = size, maxLines = maxLines,
        overflow = TextOverflow.Ellipsis)
}

@Composable
fun Ink(text: String, modifier: Modifier = Modifier, size: TextUnit = 15.sp, bold: Boolean = false, maxLines: Int = Int.MAX_VALUE) {
    Text(text, modifier, color = LocalPalette.current.ink, fontSize = size, maxLines = maxLines,
        fontWeight = if (bold) FontWeight.SemiBold else FontWeight.Normal, overflow = TextOverflow.Ellipsis)
}

/** A row: title (and optional pill) on top, smaller explanation below. Divider above unless first. */
@Composable
fun HRow(first: Boolean = false, sub: String? = null, title: @Composable RowScope.() -> Unit) {
    val p = LocalPalette.current
    Column(Modifier.fillMaxWidth()) {
        if (!first) Box(Modifier.fillMaxWidth().height(1.dp).background(p.grid))
        Column(Modifier.padding(vertical = 9.dp)) {
            Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp), content = title)
            if (sub != null) Muted(sub, Modifier.padding(top = 3.dp), size = 12.sp)
        }
    }
}

/** Key/value list (device details). */
@Composable
fun KvList(rows: List<Pair<String, String>>) {
    rows.forEachIndexed { i, (k, v) ->
        HRow(first = i == 0) {
            Muted(k, Modifier.weight(0.45f))
            Ink(v, Modifier.weight(0.55f), size = 14.sp)
        }
    }
}

// ---------------------------------------------------------------- status

enum class Level { GOOD, WARNING, SERIOUS, CRITICAL, UNKNOWN }

/** Status pill: colour + icon + words, never colour alone. */
@Composable
fun Pill(level: Level, label: String) {
    val p = LocalPalette.current
    val (bg, fg, icon) = when (level) {
        Level.GOOD -> Triple(p.good, p.onDark, "●")
        Level.WARNING -> Triple(p.warning, LightPalette.ink, "▲")
        Level.SERIOUS -> Triple(p.serious, LightPalette.ink, "▲")
        Level.CRITICAL -> Triple(p.critical, p.onDark, "✕")
        Level.UNKNOWN -> Triple(p.axis, p.ink, "?")
    }
    Text("$icon $label", color = fg, fontSize = 12.sp, fontWeight = FontWeight.SemiBold, maxLines = 1,
        modifier = Modifier.clip(RoundedCornerShape(50)).background(bg).padding(horizontal = 9.dp, vertical = 3.dp))
}

@Composable
fun OkPill(ok: Boolean?, yes: String, no: String, warnOnly: Boolean = false) = when (ok) {
    null -> Pill(Level.UNKNOWN, "Unknown")
    true -> Pill(Level.GOOD, yes)
    false -> Pill(if (warnOnly) Level.WARNING else Level.CRITICAL, no)
}

/** Signal rating, same steps as the dashboard. */
fun rate(dbm: Int?): Pair<String, Level> = when {
    dbm == null -> "No signal" to Level.CRITICAL
    dbm >= -60 -> "Excellent" to Level.GOOD
    dbm >= -67 -> "Good" to Level.GOOD
    dbm >= -72 -> "Fair" to Level.WARNING
    dbm >= -78 -> "Weak" to Level.SERIOUS
    else -> "Poor" to Level.CRITICAL
}

@Composable
fun SignalPill(dbm: Int?) {
    val (label, level) = rate(dbm)
    Pill(level, label)
}

@Composable
fun levelColor(level: Level): Color {
    val p = LocalPalette.current
    return when (level) {
        Level.GOOD -> p.good; Level.WARNING -> p.warning; Level.SERIOUS -> p.serious
        Level.CRITICAL -> p.critical; Level.UNKNOWN -> p.axis
    }
}

/** Signal meter from -90 to -30 dBm, with the dashboard's tick labels. */
@Composable
fun SignalMeter(dbm: Int?) {
    val p = LocalPalette.current
    val frac = (((dbm ?: -90) + 90) / 60f).coerceIn(0f, 1f)
    val color = levelColor(rate(dbm).second)
    Canvas(Modifier.fillMaxWidth().padding(top = 14.dp).height(10.dp)) {
        drawRoundRect(p.grid, cornerRadius = CornerRadius(5.dp.toPx()))
        drawRoundRect(color, size = Size(size.width * frac, size.height), cornerRadius = CornerRadius(5.dp.toPx()))
    }
    Row(Modifier.fillMaxWidth().padding(top = 4.dp), horizontalArrangement = Arrangement.SpaceBetween) {
        listOf("−90 poor", "−72", "−60", "−30 strong").forEach { Muted(it, size = 11.sp) }
    }
}

// ---------------------------------------------------------------- APs

/** AP dot: the AP's colour; APs past the fourth get an outlined neutral dot (and are always named). */
@Composable
fun ApDot(ap: String?, size: Int = 10) {
    val p = LocalPalette.current
    val c = p.apColor(ap)
    val m = Modifier.size(size.dp).clip(CircleShape)
    if (c != null) Box(m.background(c))
    else if (ap.isNullOrBlank()) Box(m.background(p.axis))
    else Box(m.border(2.dp, p.ink2, CircleShape))
}

@Composable
fun YouTag() {
    val p = LocalPalette.current
    Text("YOU", color = p.page, fontSize = 11.sp, fontWeight = FontWeight.Bold,
        modifier = Modifier.clip(RoundedCornerShape(4.dp)).background(p.ink).padding(horizontal = 5.dp, vertical = 1.dp))
}

@Composable
fun Tag(text: String, warn: Boolean = false) {
    val p = LocalPalette.current
    Text(text, color = if (warn) p.onDark else p.ink2, fontSize = 11.sp, fontWeight = FontWeight.Bold,
        modifier = Modifier.clip(RoundedCornerShape(4.dp))
            .background(if (warn) p.critical else p.grid).padding(horizontal = 5.dp, vertical = 1.dp))
}

@Composable
fun Mono(text: String) = Text(text, fontFamily = FontFamily.Monospace, fontSize = 13.sp, color = LocalPalette.current.ink)

@Composable
fun Gap(h: Int = 8) = Spacer(Modifier.height(h.dp))

@Composable
fun HGap(w: Int = 8) = Spacer(Modifier.width(w.dp))

// ---------------------------------------------------------------- text helpers (as on the dashboard)

fun apLabel(a: String?) = (a ?: "").uppercase()

fun band(b: String?) = when (b) {
    "5GHz" -> "5 GHz"; "2.4GHz" -> "2.4 GHz"; "6GHz" -> "6 GHz"; else -> b ?: ""
}

fun mbps(v: Double?) = when {
    v == null -> "–"
    v >= 100 -> v.roundToInt().toString()
    else -> String.format(Locale.getDefault(), "%.1f", v)
}

fun ago(sec: Double?): String = when {
    sec == null -> ""
    sec < 90 -> "${sec.roundToInt()} s ago"
    sec < 5400 -> "${(sec / 60).roundToInt()} min ago"
    else -> "${(sec / 3600).roundToInt()} h ago"
}

fun dur(sec: Double?): String {
    if (sec == null) return "–"
    val h = (sec / 3600).toInt()
    val m = ((sec % 3600) / 60).toInt()
    return when {
        h >= 48 -> "${h / 24} days"
        h > 0 -> "$h h $m min"
        else -> "$m min"
    }
}

fun bytes(b: Double?) = when {
    b == null -> "–"
    b >= 1e9 -> String.format(Locale.getDefault(), "%.1f GB", b / 1e9)
    b >= 1e6 -> "${(b / 1e6).roundToInt()} MB"
    else -> "${(b / 1e3).roundToInt()} kB"
}

fun connText(d: Device): String {
    val c = d.conn
    return when (c.type) {
        "wifi" -> "Wi-Fi · ${apLabel(c.ap)} · ${band(c.band)}"
        "ap" -> if (c.viaMesh) "Access point · mesh" else "Access point · wired uplink"
        "vm" -> "Virtual machine on the E5"
        else -> when {
            c.ap.isNullOrBlank() -> "Wired"
            c.port.isNullOrBlank() -> "Wired · ${apLabel(c.ap)}"
            else -> "Wired · ${apLabel(c.ap)} port ${c.port}"
        }
    }
}

fun wifiGen(info: String?): String {
    if (info.isNullOrBlank()) return ""
    val gen = when {
        "EHT" in info -> "Wi-Fi 7"; "HE-" in info -> "Wi-Fi 6"; "VHT" in info -> "Wi-Fi 5"; "MCS" in info -> "Wi-Fi 4"
        else -> ""
    }
    val width = Regex("(\\d+)MHz").find(info)?.groupValues?.get(1)
    val nss = Regex("NSS (\\d+)").find(info)?.groupValues?.get(1)
    return listOfNotNull(gen.ifBlank { null }, width?.let { "$it MHz" },
        nss?.let { "$it ${if (it == "1") "stream" else "streams"}" }).joinToString(" · ")
}

fun untilText(until: Double?): String {
    if (until == null || until == 0.0) return "until you unblock it"
    val t = Date((until * 1000).toLong())
    val now = Calendar.getInstance()
    val c = Calendar.getInstance().apply { time = t }
    val time = SimpleDateFormat("h:mm a", Locale.getDefault()).format(t)
    return if (c.get(Calendar.DAY_OF_YEAR) == now.get(Calendar.DAY_OF_YEAR) && c.get(Calendar.YEAR) == now.get(Calendar.YEAR))
        "until $time" else "until ${SimpleDateFormat("EEE", Locale.getDefault()).format(t)} $time"
}

fun clock(t: Double, seconds: Boolean = false): String =
    SimpleDateFormat(if (seconds) "HH:mm:ss" else "HH:mm", Locale.getDefault()).format(Date((t * 1000).toLong()))

