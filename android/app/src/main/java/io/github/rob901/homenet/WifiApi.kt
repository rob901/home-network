package io.github.rob901.homenet

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.doubleOrNull
import kotlinx.serialization.json.put
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import java.io.IOException
import java.util.concurrent.TimeUnit

// ---- What the Wi-Fi dashboard server (tools/wifi-web/server.py) returns ----

@Serializable
data class Snapshot(
    val updated: Double = 0.0,
    val you: String? = null,
    @SerialName("client_ip") val clientIp: String = "",
    val aps: List<ApState> = emptyList(),
    val links: List<MeshLink> = emptyList(),
    val spots: List<Spot> = emptyList(),
    val networks: List<NetworkGroup> = emptyList(),
    val vpn: List<VpnDevice> = emptyList(),               // admin VPN devices (router)
    val blocked: List<BlockedDevice> = emptyList(),
    val airtime: List<Airtime> = emptyList(),
    val health: Health = Health(),
    val grafana: String = "",
    val wan: List<List<Double>> = emptyList(),            // [time, down Mbit/s, up Mbit/s]
    val history: List<JsonArray> = emptyList(),           // [time, signal dBm, ap] for this phone
    @SerialName("detail_history") val detailHistory: List<JsonArray> = emptyList(),
) {
    fun device(mac: String) = networks.flatMap { it.devices }.firstOrNull { it.mac.equals(mac, true) }
}

@Serializable
data class ApState(
    val name: String = "",
    val ok: Boolean = false,
    val error: String? = null,
    val clients: List<ApClient> = emptyList(),
    val uplink: String? = null,
)

@Serializable
data class ApClient(
    val mac: String = "", val ssid: String = "", val band: String = "",
    val signal: Int? = null, val tx: Double? = null, val rx: Double? = null,
    val ip: String = "", val name: String = "", val you: Boolean = false,
)

@Serializable
data class MeshLink(val from: String = "", val to: String = "", val signal: Int? = null, val tx: Double? = null)

@Serializable
data class Spot(
    val time: String = "", val spot: String = "", val ap: String = "", val band: String = "",
    @SerialName("signal_avg") val signalAvg: String = "", @SerialName("signal_min") val signalMin: String = "",
    @SerialName("signal_max") val signalMax: String = "",
    @SerialName("down_mbps") val downMbps: String = "", @SerialName("up_mbps") val upMbps: String = "",
    @SerialName("ping_ms") val pingMs: String = "",
)

/** An admin VPN device (one WireGuard key). "from": home / outside / none. */
@Serializable
data class VpnDevice(
    val name: String = "", val ip: String = "", val online: Boolean = false,
    @SerialName("last_seen_s") val lastSeenS: Double? = null,
    val from: String = "none", val rx: Double = 0.0, val tx: Double = 0.0,
)

@Serializable
data class NetworkGroup(
    val name: String = "", val label: String = "", val cidr: String = "", val vlan: String = "",
    val ssids: List<String> = emptyList(), val devices: List<Device> = emptyList(),
)

@Serializable
data class Device(
    val mac: String = "", val ip: String? = null, val name: String = "",
    @SerialName("name_source") val nameSource: String = "", val hostname: String? = null,
    val vendor: String? = null, val randomised: Boolean = false, val reserved: Boolean = false,
    @SerialName("lease_expires") val leaseExpires: Double? = null, val network: String = "",
    val conn: Conn = Conn(), val status: String = "", @SerialName("idle_s") val idleS: Double? = null,
    val you: Boolean = false, @SerialName("blocked_until") val blockedUntil: Double? = null,
    val blockable: Boolean = false,
)

@Serializable
data class Conn(
    val type: String = "", val ap: String? = null, val port: String? = null,
    @SerialName("via_mesh") val viaMesh: Boolean = false, @SerialName("port_seen_s") val portSeenS: Double? = null,
    val band: String? = null, val signal: Int? = null, val ssid: String? = null, val channel: Int? = null,
    val tx: Double? = null, val rx: Double? = null,
    @SerialName("tx_info") val txInfo: String? = null, @SerialName("rx_info") val rxInfo: String? = null,
    @SerialName("connected_s") val connectedS: Double? = null,
    @SerialName("tx_bytes") val txBytes: Double? = null, @SerialName("rx_bytes") val rxBytes: Double? = null,
    @SerialName("tx_packets") val txPackets: Double? = null, @SerialName("tx_retries") val txRetries: Double? = null,
    @SerialName("inactive_ms") val inactiveMs: Double? = null,
)

@Serializable
data class BlockedDevice(val mac: String = "", val until: Double? = null, val name: String = "", val network: String? = null)

@Serializable
data class Airtime(val ap: String = "", val band: String = "", val channel: Int? = null, val now: AirNow? = null)

@Serializable
data class AirNow(val busy: Double? = null)

@Serializable
data class Check(val ok: Boolean? = null, val ms: Double? = null, val checked: Boolean = true)

@Serializable
data class SpeedTest(val down: Double? = null, val up: Double? = null, val time: Double? = null)

@Serializable
data class Health(
    val time: Double? = null, val dns: Check? = null, val blocking: Check? = null,
    val pihole: Check? = null, val internet: Check? = null, val speedtest: SpeedTest? = null,
)

@Serializable
data class Guest(val ok: Boolean = false, val ssid: String = "", val password: String = "", val error: String? = null)

@Serializable
data class SpotResult(val ok: Boolean = false, val spot: Spot? = null, val error: String? = null)

@Serializable
data class Result(val ok: Boolean = false, val error: String? = null)

/** One point of a signal history: [time, dBm, ap]. */
data class SignalPoint(val t: Double, val dbm: Int, val ap: String)

fun List<JsonArray>.signalPoints(): List<SignalPoint> = mapNotNull { a ->
    val t = (a.getOrNull(0) as? JsonPrimitive)?.doubleOrNull ?: return@mapNotNull null
    val s = (a.getOrNull(1) as? JsonPrimitive)?.doubleOrNull ?: return@mapNotNull null
    val ap = (a.getOrNull(2) as? JsonPrimitive)?.content ?: ""
    SignalPoint(t, s.toInt(), ap)
}

class WifiApiException(msg: String) : IOException(msg)

/**
 * Client for the Wi-Fi dashboard server on admin-services. Sends the phone's
 * own API token (make android-setup) on every call.
 */
object WifiApi {
    private val client = OkHttpClient.Builder()
        .connectTimeout(8, TimeUnit.SECONDS)
        .readTimeout(20, TimeUnit.SECONDS)
        .build()
    // isLenient: saved spots come back as strings (read from CSV) or numbers (just saved)
    val json = Json { ignoreUnknownKeys = true; coerceInputValues = true; isLenient = true }
    private val JSON_TYPE = "application/json".toMediaType()

    private fun request(cfg: Config, path: String) = Request.Builder()
        .url(cfg.wifiUrl.trimEnd('/') + path)
        .apply { if (cfg.wifiToken.isNotBlank()) header("Authorization", "Bearer ${cfg.wifiToken}") }
        // Only while on the VPN: lets the server recognise this phone (a label, never a permission).
        .apply { Home.wifiHint()?.let { header("X-Homenet-Wifi-IP", it) } }

    private suspend fun get(cfg: Config, path: String): String = withContext(Dispatchers.IO) {
        client.newCall(request(cfg, path).build()).execute().use { r ->
            if (r.code == 401 || r.code == 403) throw WifiApiException("The dashboard server refused this phone's token")
            if (!r.isSuccessful) throw WifiApiException("The dashboard server answered ${r.code}")
            r.body.string()
        }
    }

    private suspend fun post(cfg: Config, path: String, body: String): Result = withContext(Dispatchers.IO) {
        client.newCall(request(cfg, path).post(body.toRequestBody(JSON_TYPE)).build()).execute().use { r ->
            if (r.code == 401 || r.code == 403) throw WifiApiException("The dashboard server refused this phone's token")
            runCatching { json.decodeFromString(Result.serializer(), r.body.string()) }
                .getOrDefault(Result(r.isSuccessful, if (r.isSuccessful) null else "Server answered ${r.code}"))
        }
    }

    suspend fun snapshot(cfg: Config, detailMac: String? = null): Snapshot =
        json.decodeFromString(Snapshot.serializer(), get(cfg, "/api" + (detailMac?.let { "?mac=" + java.net.URLEncoder.encode(it, "UTF-8") } ?: "")))

    /** Save this phone's signal of the last 10 s as a named spot, with an optional speed result. */
    suspend fun saveSpot(cfg: Config, name: String, speed: SpeedResult?): SpotResult = withContext(Dispatchers.IO) {
        val body = buildJsonObject {
            put("spot", name)
            if (speed != null) put("speed", buildJsonObject { put("ping", speed.ping); put("down", speed.down); put("up", speed.up) })
        }.toString()
        client.newCall(request(cfg, "/api/spot").post(body.toRequestBody(JSON_TYPE)).build()).execute().use { r ->
            if (r.code == 401 || r.code == 403) throw WifiApiException("The dashboard server refused this phone's token")
            runCatching { json.decodeFromString(SpotResult.serializer(), r.body.string()) }
                .getOrDefault(SpotResult(false, null, "Server answered ${r.code}"))
        }
    }

    internal fun speedRequest(cfg: Config, path: String) = request(cfg, path)

    suspend fun guest(cfg: Config): Guest = json.decodeFromString(Guest.serializer(), get(cfg, "/api/guest"))

    suspend fun block(cfg: Config, mac: String, minutes: Int): Result =
        post(cfg, "/api/block", buildJsonObject { put("mac", mac); put("minutes", minutes) }.toString())

    suspend fun unblock(cfg: Config, mac: String): Result =
        post(cfg, "/api/unblock", buildJsonObject { put("mac", mac) }.toString())
}
