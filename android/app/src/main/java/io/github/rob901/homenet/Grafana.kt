package io.github.rob901.homenet

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.doubleOrNull
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.put
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import java.io.IOException
import java.util.Locale
import java.util.concurrent.TimeUnit

/** One status tile, as Grafana's stat panel would show it. */
data class Tile(
    val title: String,
    val text: String,
    val color: Long?,      // ARGB, null = no colour (no data)
    val link: String?,     // dashboard to open on tap
    val y: Int,
    val x: Int,
)

class GrafanaException(msg: String) : IOException(msg)

/** One firing Prometheus alert (what the "Problems now" tile counts). */
data class Problem(
    val name: String,
    val summary: String,
    val host: String?,
    val priority: Int,
    val since: Long?,      // unix s, when it started (pending + firing)
)

/**
 * Reads the Home dashboard and evaluates its stat panels, so the app shows the
 * same tiles (values, colours, links) as Grafana without its own copy of the
 * queries. Uses a Viewer service-account token: read-only.
 */
object Grafana {
    private val client = OkHttpClient.Builder()
        .connectTimeout(10, TimeUnit.SECONDS)
        .readTimeout(20, TimeUnit.SECONDS)
        .build()
    private val json = Json { ignoreUnknownKeys = true }
    private val JSON_TYPE = "application/json".toMediaType()

    suspend fun tiles(cfg: Config): List<Tile> = withContext(Dispatchers.IO) {
        val base = cfg.grafanaUrl.trimEnd('/')
        val dash = call(cfg, "$base/api/dashboards/uid/${cfg.dashboardUid}", null)
            .obj("dashboard") ?: throw GrafanaException("Dashboard ${cfg.dashboardUid} not found")
        val panels = (dash["panels"] as? JsonArray).orEmpty()
            .mapNotNull { it as? JsonObject }
            .filter { it.str("type") == "stat" }
            .filter { (it["targets"] as? JsonArray)?.isNotEmpty() == true }

        val queries = buildJsonArray {
            panels.forEachIndexed { i, p ->
                val t = p["targets"]!!.jsonArray[0].jsonObject
                add(buildJsonObject {
                    put("refId", "p$i")
                    put("datasource", t["datasource"] ?: p["datasource"] ?: JsonNull)
                    put("expr", t.str("expr") ?: "")
                    put("instant", true)
                    put("range", false)
                    put("maxDataPoints", 1)
                    put("intervalMs", 15000)
                })
            }
        }
        val body = buildJsonObject {
            put("queries", queries)
            put("from", "now-5m")
            put("to", "now")
        }
        val results = call(cfg, "$base/api/ds/query", body.toString()).obj("results") ?: JsonObject(emptyMap())

        panels.mapIndexed { i, p ->
            val v = value(results["p$i"] as? JsonObject)
            val defaults = p.obj("fieldConfig")?.obj("defaults") ?: JsonObject(emptyMap())
            val mapped = mapping(defaults, v)
            val pos = p.obj("gridPos")
            Tile(
                title = p.str("title") ?: "",
                text = mapped?.first ?: format(defaults, v),
                color = mapped?.second ?: color(defaults, v),
                link = link(p, defaults, base),
                y = pos?.int("y") ?: 0,
                x = pos?.int("x") ?: 0,
            )
        }.sortedWith(compareBy({ it.y }, { it.x }))
    }

    /** The alerts behind "Problems now": Prometheus' firing alerts, read through Grafana. */
    suspend fun problems(cfg: Config): List<Problem> = withContext(Dispatchers.IO) {
        val base = cfg.grafanaUrl.trimEnd('/')
        val res = callGet(cfg, "$base/api/datasources/proxy/uid/$PROM_UID/api/v1/alerts")
        val alerts = (res.obj("data")?.get("alerts") as? JsonArray).orEmpty().mapNotNull { it as? JsonObject }
        alerts.filter { it.str("state") == "firing" }.map { a ->
            val labels = a.obj("labels") ?: JsonObject(emptyMap())
            val ann = a.obj("annotations") ?: JsonObject(emptyMap())
            Problem(
                name = labels.str("alertname") ?: "Alert",
                summary = ann.str("summary") ?: ann.str("description") ?: labels.str("alertname") ?: "",
                host = labels.str("host"),
                priority = labels.str("priority")?.toIntOrNull() ?: 4,
                since = a.str("activeAt")?.let { runCatching { java.time.Instant.parse(it).epochSecond }.getOrNull() },
            )
        }.sortedWith(compareByDescending<Problem> { it.priority }.thenBy { it.since ?: Long.MAX_VALUE })
    }

    private const val PROM_UID = "prometheus"

    private fun callGet(cfg: Config, url: String): JsonObject = call(cfg, url, null)

    private fun call(cfg: Config, url: String, body: String?): JsonObject {
        val req = Request.Builder().url(url)
            .header("Authorization", "Bearer ${cfg.grafanaToken}")
            .apply { if (body != null) post(body.toRequestBody(JSON_TYPE)) }
            .build()
        client.newCall(req).execute().use { r ->
            when {
                r.code == 401 || r.code == 403 -> throw GrafanaException("Grafana refused the token")
                !r.isSuccessful -> throw GrafanaException("Grafana answered ${r.code}")
            }
            return json.parseToJsonElement(r.body.string()).jsonObject
        }
    }

    /** Last value of the first series; null when there is no data. */
    private fun value(result: JsonObject?): Double? {
        val frame = (result?.get("frames") as? JsonArray)?.firstOrNull() as? JsonObject ?: return null
        val values = frame.obj("data")?.get("values") as? JsonArray ?: return null
        val series = values.lastOrNull() as? JsonArray ?: return null
        return (series.lastOrNull() as? JsonPrimitive)?.doubleOrNull
    }

    /** Grafana value mappings: (text, colour) when one matches. */
    private fun mapping(defaults: JsonObject, v: Double?): Pair<String, Long?>? {
        for (m in (defaults["mappings"] as? JsonArray).orEmpty().mapNotNull { it as? JsonObject }) {
            val opts = m.obj("options") ?: continue
            val result: JsonObject? = when (m.str("type")) {
                "value" -> if (v == null) null else opts.entries
                    .firstOrNull { it.key.toDoubleOrNull() == v }?.value as? JsonObject
                "range" -> {
                    val from = opts.dbl("from") ?: Double.NEGATIVE_INFINITY
                    val to = opts.dbl("to") ?: Double.POSITIVE_INFINITY
                    if (v != null && v >= from && v <= to) opts.obj("result") else null
                }
                "special" -> {
                    val match = opts.str("match")
                    if ((v == null && (match == "null" || match == "null+nan")) ||
                        (v != null && v.isNaN() && (match == "nan" || match == "null+nan"))
                    ) opts.obj("result") else null
                }
                else -> null
            }
            if (result != null) {
                val text = result.str("text") ?: continue
                return text to (result.str("color")?.let(::parseColor) ?: color(defaults, v))
            }
        }
        return null
    }

    private fun format(defaults: JsonObject, v: Double?): String {
        if (v == null || v.isNaN()) return "No data"
        val decimals = defaults.int("decimals") ?: if (kotlin.math.abs(v) >= 10 || v == Math.floor(v)) 0 else 1
        val n = String.format(Locale.getDefault(), "%.${decimals}f", v)
        val unit = defaults.str("unit") ?: "none"
        return when {
            unit == "none" || unit == "short" -> n
            unit == "percent" -> "$n%"
            unit == "Mbits" -> "$n Mb/s"
            unit.startsWith("suffix:") -> "$n ${unit.removePrefix("suffix:").trim()}"
            else -> "$n $unit"
        }
    }

    private fun color(defaults: JsonObject, v: Double?): Long? {
        val c = defaults.obj("color")
        if (c?.str("mode") == "fixed") return c.str("fixedColor")?.let(::parseColor)
        if (v == null || v.isNaN()) return null
        val steps = (defaults.obj("thresholds")?.get("steps") as? JsonArray).orEmpty().mapNotNull { it as? JsonObject }
        var pick: String? = null
        for (s in steps) {
            val at = s.dbl("value")
            if (at == null || v >= at) pick = s.str("color")
        }
        return pick?.let(::parseColor)
    }

    private fun link(p: JsonObject, defaults: JsonObject, base: String): String {
        val url = ((p["links"] as? JsonArray)?.firstOrNull() as? JsonObject)?.str("url")
            ?: ((defaults["links"] as? JsonArray)?.firstOrNull() as? JsonObject)?.str("url")
            ?: "/"
        val clean = url.replace("\${__url_time_range}", "").trimEnd('?', '&')
        return if (clean.startsWith("http")) clean else base + clean
    }

    private val named = mapOf(
        "green" to 0xFF56A64BL, "red" to 0xFFE02F44L, "orange" to 0xFFFF9830L,
        "yellow" to 0xFFFADE2AL, "blue" to 0xFF3274D9L, "purple" to 0xFFA352CCL,
    )

    private fun parseColor(s: String): Long? {
        named[s]?.let { return it }
        val hex = s.removePrefix("#")
        return if (hex.length == 6) hex.toLongOrNull(16)?.let { 0xFF000000L or it } else null
    }

    // Small helpers for reading Grafana's JSON.
    private fun JsonObject.obj(k: String) = this[k] as? JsonObject
    private fun JsonObject.str(k: String) = (this[k] as? JsonPrimitive)?.takeIf { it.isString }?.content
    private fun JsonObject.int(k: String) = (this[k] as? JsonPrimitive)?.intOrNull
    private fun JsonObject.dbl(k: String) = (this[k] as? JsonPrimitive)?.doubleOrNull
}
