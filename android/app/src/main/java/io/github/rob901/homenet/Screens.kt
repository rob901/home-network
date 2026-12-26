package io.github.rob901.homenet

import android.content.Intent
import android.graphics.Bitmap
import android.net.Uri
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.FilterQuality
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.google.zxing.BarcodeFormat
import com.google.zxing.EncodeHintType
import com.google.zxing.qrcode.QRCodeWriter
import kotlinx.coroutines.launch
import kotlin.math.roundToInt

// ================================================================ Home

private data class Issue(val text: String, val section: String, val warn: Boolean)

/** Home: the whole network on one scrolling page (status, internet, Grafana tiles, APs, DNS, devices). */
@Composable
fun HomeScreen(
    snap: Snapshot?, snapError: String?, tiles: List<Tile>, tilesError: String?,
    open: (Page) -> Unit,
) {
    val p = LocalPalette.current
    val ctx = LocalContext.current
    val list = rememberLazyListState()
    val scope = rememberCoroutineScope()
    // section key -> item index, for the status line's jump links
    val sectionIndex = mutableMapOf<String, Int>()

    LazyColumn(state = list, modifier = Modifier.fillMaxSize().padding(horizontal = 12.dp)) {
        var index = 0
        fun LazyListScope.section(key: String, content: @Composable () -> Unit) {
            sectionIndex[key] = index++
            item(key = key) { content() }
        }
        if (snap == null) {
            section("wait") { Gap(12); HCard { Muted(snapError ?: "Connecting to the dashboard server…") } }
            if (tiles.isNotEmpty()) section("tiles") { TilesBlock(tiles, tilesError, ctx, open) }
            return@LazyColumn
        }
        val h = snap.health
        val issues = issuesOf(snap)

        section("status") {
            Gap(12)
            HCard {
                if (h.time == null) Muted("Checking…")
                else if (issues.isEmpty()) Row(verticalAlignment = Alignment.CenterVertically) {
                    Pill(Level.GOOD, "All OK"); HGap(); Muted("APs, DNS, blocking and internet")
                } else FlowRow(horizontalArrangement = Arrangement.spacedBy(10.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    issues.forEach { i ->
                        Row(verticalAlignment = Alignment.CenterVertically,
                            modifier = Modifier.clickable {
                                sectionIndex[i.section]?.let { scope.launch { list.animateScrollToItem(it) } }
                            }) {
                            Text(if (i.warn) "▲" else "✕", color = if (i.warn) p.warning else p.critical,
                                fontWeight = FontWeight.Bold, fontSize = 14.sp)
                            HGap(4)
                            Ink(i.text, size = 14.sp)
                        }
                    }
                }
                snapError?.let { Muted(it, Modifier.padding(top = 6.dp), size = 12.sp) }
            }
        }
        section("wan") {
            Gap(10)
            HCard {
                val last = snap.wan.lastOrNull()
                Row(verticalAlignment = Alignment.Bottom) {
                    Ink("Internet use", bold = true); HGap(4); Muted("· whole house", Modifier.weight(1f))
                    if (last != null && last.size >= 3)
                        Ink("↓ ${mbps(last[1])}  ↑ ${mbps(last[2])} Mbit/s", size = 13.sp)
                }
                Gap(8)
                Muted("Download, Mbit/s", size = 12.sp)
                WanChart(snap.wan, 1, p.down, "Download")
                Gap(6)
                Muted("Upload, Mbit/s", size = 12.sp)
                WanChart(snap.wan, 2, p.up, "Upload")
                h.speedtest?.let { st ->
                    Muted("Last speed test ↓ ${mbps(st.down)} ↑ ${mbps(st.up)} Mbit/s" +
                        (st.time?.let { ", " + ago(System.currentTimeMillis() / 1000.0 - it) } ?: ""),
                        Modifier.padding(top = 8.dp), size = 12.sp)
                }
            }
        }
        section("tiles") { TilesBlock(tiles, tilesError, ctx, open) }
        section("aps") {
            SectionTitle("Access points")
            HCard {
                snap.aps.forEachIndexed { i, ap ->
                    val mesh = snap.links.filter { it.from == ap.name && it.signal != null }.maxByOrNull { it.signal!! }
                    val up = when {
                        !ap.uplink.isNullOrBlank() -> "Wired uplink (${ap.uplink} port)"
                        mesh != null -> "Mesh to ${apLabel(mesh.to)} · ${mesh.signal} dBm"
                        else -> "Mesh"
                    }
                    val ch = snap.airtime.filter { it.ap == ap.name }.sortedBy { it.band }.joinToString(" · ") { r ->
                        "${band(r.band)} ch ${r.channel}" + (r.now?.busy?.let { " · ${it.roundToInt()}% busy" } ?: "")
                    }
                    HRow(first = i == 0, sub = if (ap.ok) up + if (ch.isNotBlank()) " · $ch" else "" else ap.error ?: "") {
                        ApDot(ap.name)
                        Ink(apLabel(ap.name), bold = true)
                        Muted(if (ap.ok) "${ap.clients.size} device${if (ap.clients.size == 1) "" else "s"}" else "",
                            Modifier.weight(1f))
                        OkPill(ap.ok, "Online", "Not answering")
                    }
                }
            }
        }
        section("dns") {
            SectionTitle("DNS and ad blocking")
            HCard {
                if (h.time == null) Muted("Checking…") else {
                    HRow(first = true, sub = "What every device uses" + ms(h.dns)) {
                        Ink("Devices' DNS", Modifier.weight(1f)); OkPill(h.dns?.ok, "Answering", "Not answering")
                    }
                    HRow(sub = if (h.blocking?.ok == true) "A blocked test name comes back blocked through the router"
                    else "A blocked test name came back as a real address: devices are getting unfiltered DNS") {
                        Ink("Ad and tracker blocking", Modifier.weight(1f)); OkPill(h.blocking?.ok, "On", "Off", warnOnly = true)
                    }
                    h.pihole?.let { ph ->
                        HRow(sub = "Asked directly" + ms(ph)) {
                            Ink("Pi-hole", Modifier.weight(1f)); OkPill(ph.ok, "Answering", "Not answering")
                        }
                    }
                }
            }
        }
        section("net") {
            SectionTitle("Internet")
            HCard {
                if (h.time == null) Muted("Checking…")
                else HRow(first = true, sub = if (h.internet?.ok == true) "Connects to Cloudflare in ${h.internet.ms?.roundToInt()} ms"
                else "Could not connect to Cloudflare") {
                    Ink("Internet", Modifier.weight(1f)); OkPill(h.internet?.ok, "Reachable", "Unreachable")
                }
            }
        }
        section("devs") {
            SectionTitle("Devices online")
            HCard {
                snap.networks.filter { it.name.isNotBlank() }.forEachIndexed { i, g ->
                    val on = g.devices.count { it.status == "online" }
                    HRow(first = i == 0) {
                        Ink(g.label, Modifier.weight(1f).clickable { open(Page.Connections) })
                        Ink("$on", bold = true); Muted("of ${g.devices.size}")
                    }
                }
                Row(Modifier.padding(top = 6.dp), horizontalArrangement = Arrangement.spacedBy(16.dp)) {
                    LinkText("All devices") { open(Page.Connections) }
                    if (snap.blocked.isNotEmpty()) LinkText("${snap.blocked.size} blocked") { open(Page.Blocked) }
                }
            }
        }
        section("foot") {
            Muted("Updated ${ago(System.currentTimeMillis() / 1000.0 - snap.updated)}",
                Modifier.padding(vertical = 16.dp, horizontal = 4.dp), size = 12.sp)
        }
    }
}

private fun ms(c: Check?) = c?.ms?.let { " · ${it.roundToInt()} ms" } ?: ""

private fun issuesOf(s: Snapshot): List<Issue> {
    val out = mutableListOf<Issue>()
    val h = s.health
    for (ap in s.aps) {
        if (!ap.ok) out += Issue("${apLabel(ap.name)} isn't answering", "aps", false)
        val m = s.links.filter { it.from == ap.name && it.signal != null }.maxByOrNull { it.signal!! }
        if (ap.uplink.isNullOrBlank() && m != null && m.signal!! < -80)
            out += Issue("${apLabel(ap.name)} mesh link weak (${m.signal} dBm)", "aps", true)
    }
    if (h.time != null) {
        if (h.dns?.ok == false) out += Issue("Devices' DNS not answering", "dns", false)
        if (h.blocking?.checked == true && h.blocking.ok == false) out += Issue("Ad blocking off", "dns", true)
        if (h.pihole?.ok == false) out += Issue("Pi-hole not answering", "dns", false)
        if (h.internet?.ok == false) out += Issue("Internet unreachable", "net", false)
    }
    return out.sortedBy { it.warn }
}

@Composable
private fun TilesBlock(tiles: List<Tile>, error: String?, ctx: android.content.Context, open: (Page) -> Unit) {
    SectionTitle("Monitoring", trailing = "from Grafana")
    if (error != null) HCard { Muted(error) }
    tiles.chunked(2).forEach { row ->
        Row(Modifier.fillMaxWidth().padding(bottom = 8.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            row.forEach { t ->
                Box(Modifier.weight(1f)) {
                    TileCard(t) {
                        // "Problems now" opens the app's own list; the others open their Grafana dashboard
                        if (t.title == PROBLEMS_TILE) open(Page.Problems)
                        else t.link?.let { ctx.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(it))) }
                    }
                }
            }
            if (row.size == 1) Box(Modifier.weight(1f))
        }
    }
}

@Composable
fun TileCard(t: Tile, onClick: () -> Unit) {
    val p = LocalPalette.current
    androidx.compose.material3.Surface(
        Modifier.fillMaxWidth().height(76.dp).clickable(onClick = onClick),
        shape = RoundedCornerShape(14.dp), color = p.surface, shadowElevation = if (p.dark) 0.dp else 1.dp,
    ) {
        Row {
            Box(Modifier.width(5.dp).fillMaxHeight().background(t.color?.let { statusTone(it, p) } ?: p.axis))
            Column(Modifier.padding(horizontal = 10.dp, vertical = 9.dp), verticalArrangement = Arrangement.SpaceBetween) {
                Muted(t.title, size = 12.sp, maxLines = 1)
                Gap(4)
                Ink(t.text, size = 16.sp, bold = true, maxLines = 2)
            }
        }
    }
}

@Composable
fun LinkText(text: String, onClick: () -> Unit) {
    Text(text, color = LocalPalette.current.ink, fontSize = 13.sp, fontWeight = FontWeight.SemiBold,
        modifier = Modifier.clickable(onClick = onClick).padding(vertical = 4.dp),
        textDecoration = androidx.compose.ui.text.style.TextDecoration.Underline)
}

// ================================================================ This Device

@Composable
fun ThisDeviceScreen(snap: Snapshot?) {
    Column(Modifier.fillMaxSize().padding(horizontal = 12.dp).verticalScrollable()) {
        Gap(12)
        if (snap == null) { HCard { Muted("Waiting for data…") }; return@Column }
        var me: ApClient? = null
        var meAp: String? = null
        for (ap in snap.aps) for (c in ap.clients) if (c.you) { me = c; meAp = ap.name }
        HCard {
            when {
                snap.you == null -> {
                    Ink("Can't identify this device.", bold = true)
                    Muted("Viewing from ${snap.clientIp}. This phone isn't in the router's DHCP list yet - make sure it got its address automatically.",
                        Modifier.padding(top = 6.dp))
                }
                me == null -> Ink("This phone isn't connected to any AP right now.", bold = true)
                else -> {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        ApDot(meAp, 12); HGap()
                        Ink("Connected to ${apLabel(meAp)}", Modifier.weight(1f), size = 18.sp, bold = true)
                        SignalPill(me.signal)
                    }
                    Hero("${me.signal ?: "–"}", "dBm")
                    SignalMeter(me.signal)
                    Row(Modifier.fillMaxWidth().padding(top = 14.dp)) {
                        Meta("Band", band(me.band), Modifier.weight(1f))
                        Meta("Link rate ↓", mbps(me.tx), Modifier.weight(1f))
                        Meta("Link rate ↑", mbps(me.rx), Modifier.weight(1f))
                    }
                }
            }
        }
        SectionTitle("Your signal over time")
        HCard { SignalChart(snap.history.signalPoints(), "This phone's") }
        Gap(24)
    }
}

@Composable
fun Hero(num: String, unit: String) {
    val p = LocalPalette.current
    Row(Modifier.padding(top = 10.dp), verticalAlignment = Alignment.Bottom) {
        Text(num, color = p.ink, fontSize = 48.sp, fontWeight = FontWeight.Bold)
        HGap(6)
        Text(unit, color = p.ink2, fontSize = 20.sp, modifier = Modifier.padding(bottom = 8.dp))
    }
}

@Composable
fun Meta(label: String, value: String, modifier: Modifier = Modifier) {
    Column(modifier) {
        Muted(label, size = 12.sp)
        Ink(value, size = 17.sp, bold = true)
    }
}

// ================================================================ Connections

@Composable
fun ConnectionsScreen(snap: Snapshot?, openDevice: (String) -> Unit) {
    LazyColumn(Modifier.fillMaxSize().padding(horizontal = 12.dp)) {
        if (snap == null) { item { Gap(12); HCard { Muted("Waiting for the router…") } }; return@LazyColumn }
        snap.networks.filter { it.name != "vpn" }.forEach { g ->
            item(key = "h-" + g.name) {
                val meta = listOfNotNull(g.cidr.ifBlank { null }, g.vlan.ifBlank { null }?.let { "VLAN $it" })
                    .plus(g.ssids).joinToString(" · ")
                SectionTitle("${g.label} (${g.devices.size})", trailing = meta)
            }
            item(key = "c-" + g.name) {
                HCard {
                    if (g.devices.isEmpty()) Muted("No devices connected.")
                    g.devices.forEachIndexed { i, d -> DeviceRow(d, i == 0) { openDevice(d.mac) } }
                }
            }
        }
        if (snap.vpn.isNotEmpty()) {
            item(key = "h-vpn") { SectionTitle("VPN (${snap.vpn.count { it.online }} online)", trailing = "one key per device") }
            item(key = "c-vpn") { HCard { snap.vpn.forEachIndexed { i, v -> VpnRow(v, i == 0) } } }
        }
        item { Gap(24) }
    }
}

/** A VPN device: no Block (that works by Wi-Fi MAC); revoke a key with make instead. */
@Composable
private fun VpnRow(v: VpnDevice, first: Boolean) {
    val p = LocalPalette.current
    Column(Modifier.fillMaxWidth()) {
        if (!first) Box(Modifier.fillMaxWidth().height(1.dp).background(p.grid))
        Row(Modifier.padding(vertical = 9.dp), verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.Center) {
                    Ink(v.name, bold = true, maxLines = 1)
                    if (v.online && v.from == "outside") Tag("OUTSIDE")
                }
                val where = when (v.from) { "home" -> "from home"; "outside" -> "from outside"; else -> "never connected" }
                val seen = v.lastSeenS?.let { " · last contact ${ago(it)}" } ?: ""
                Muted("${v.ip} · $where$seen", size = 12.sp, maxLines = 1)
                Muted("↓ ${bytes(v.tx)}  ↑ ${bytes(v.rx)}", size = 12.sp, maxLines = 1)
            }
            Muted(if (v.online) "Online" else "Offline")
        }
    }
}

@Composable
private fun DeviceRow(d: Device, first: Boolean, onClick: () -> Unit) {
    val p = LocalPalette.current
    Column(Modifier.fillMaxWidth().clickable(onClick = onClick)) {
        if (!first) Box(Modifier.fillMaxWidth().height(1.dp).background(p.grid))
        Row(Modifier.padding(vertical = 9.dp), verticalAlignment = Alignment.CenterVertically) {
            ApDot(d.conn.ap)
            HGap()
            Column(Modifier.weight(1f)) {
                FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.Center) {
                    Ink(d.name, bold = true, maxLines = 1)
                    if (d.you) YouTag()
                    if (d.status == "idle") Tag("IDLE")
                    if (d.blockedUntil != null) Tag("BLOCKED", warn = true)
                }
                Muted("${d.ip ?: "no address yet"} · ${connText(d)}", size = 12.sp, maxLines = 1)
            }
            if (d.conn.type == "wifi") Column(horizontalAlignment = Alignment.End) {
                Ink("${d.conn.signal ?: "–"} dBm", size = 13.sp)
                SignalPill(d.conn.signal)
            } else Muted(if (d.status == "online") "Online" else "Idle")
            HGap(6)
            Muted("›", size = 18.sp)
        }
    }
}

// ================================================================ Device

@Composable
fun DeviceScreen(snap: Snapshot?, mac: String, cfg: Config, refresh: () -> Unit) {
    val d = snap?.device(mac)
    Column(Modifier.fillMaxSize().padding(horizontal = 12.dp).verticalScrollable()) {
        Gap(12)
        if (snap == null) { HCard { Muted("Waiting for data…") }; return@Column }
        if (d == null) {
            HCard {
                Ink("This device isn't connected right now.", bold = true)
                Muted("It may have left the network or gone to sleep.", Modifier.padding(top = 6.dp))
            }
            return@Column
        }
        val c = d.conn
        val net = snap.networks.firstOrNull { it.name == d.network }
        HCard {
            Row(verticalAlignment = Alignment.CenterVertically) {
                ApDot(c.ap, 12); HGap()
                Ink(d.name, Modifier.weight(1f), size = 18.sp, bold = true, maxLines = 2)
                if (d.you) { YouTag(); HGap(4) }
                if (d.blockedUntil != null) { Tag("BLOCKED", warn = true); HGap(4) }
                Tag(if (d.status == "online") "ONLINE" else "IDLE")
            }
            Muted(connText(d) + (net?.let { " · ${it.label} network" } ?: ""), Modifier.padding(top = 4.dp))
        }
        if (c.type == "wifi") {
            SectionTitle("Wi-Fi connection")
            HCard {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Box(Modifier.weight(1f)) { Hero("${c.signal ?: "–"}", "dBm") }
                    SignalPill(c.signal)
                }
                SignalMeter(c.signal)
                Gap(10)
                val retry = if ((c.txPackets ?: 0.0) > 0) 100 * (c.txRetries ?: 0.0) / c.txPackets!! else null
                KvList(listOf(
                    "Access point" to apLabel(c.ap) + if (c.viaMesh) " (reaches the router over the mesh)" else "",
                    "Network (SSID)" to (c.ssid ?: "–"),
                    "Band · channel" to "${band(c.band)} · ${c.channel ?: "–"}",
                    "Link rate ↓ (to device)" to "${mbps(c.tx)} Mbit/s",
                    "Link rate ↑ (from device)" to "${mbps(c.rx)} Mbit/s",
                    "Wi-Fi standard" to (wifiGen(c.txInfo).ifBlank { wifiGen(c.rxInfo) }.ifBlank { "–" }),
                    "Connected for" to dur(c.connectedS),
                    "Data to device" to bytes(c.txBytes),
                    "Data from device" to bytes(c.rxBytes),
                    "Resent packets" to (retry?.let { String.format("%.1f %%", it) } ?: "–"),
                    "Last activity" to ago((c.inactiveMs ?: 0.0) / 1000),
                ))
            }
            SectionTitle("Signal over time")
            HCard { SignalChart(snap.detailHistory.signalPoints(), "This device's") }
        } else {
            SectionTitle("Connection")
            HCard {
                KvList(listOfNotNull(
                    "Type" to connText(d),
                    if (c.ap != null && c.type == "wired") "Access point port" to
                        "${apLabel(c.ap)} ${c.port}" + if (c.viaMesh) " (AP reaches the router over the mesh)" else "" else null,
                    if ((c.portSeenS ?: 0.0) > 300) "Port last confirmed" to ago(c.portSeenS) else null,
                    if (c.type == "wired" && c.ap == null) "Where" to "Not on an AP port: plugged into the E5 or another switch" else null,
                    "Last activity" to ago(d.idleS).ifBlank { "–" },
                ))
            }
        }
        val now = System.currentTimeMillis() / 1000.0
        val lease = d.leaseExpires?.let { if (it > now) "expires in ${dur(it - now)}" else "expired" } ?: ""
        SectionTitle("Address")
        HCard {
            KvList(listOfNotNull(
                "IP address" to (d.ip ?: "none yet"),
                "Address type" to when {
                    d.reserved -> "Fixed (DHCP reservation)"
                    d.leaseExpires != null -> "Automatic (DHCP), $lease"
                    d.ip != null -> "Static (set on the device)"
                    else -> "–"
                },
                "MAC address" to d.mac,
                "MAC type" to if (d.randomised) "Private (randomised by the device)" else "Hardware address",
                "Manufacturer" to (d.vendor?.ifBlank { null } ?: if (d.randomised) "Hidden by private address" else "Unknown"),
                "Name sent by device" to (d.hostname?.ifBlank { null } ?: "none"),
                "Name shown from" to d.nameSource,
                net?.let { "Network" to listOfNotNull(it.label, it.cidr.ifBlank { null }, it.vlan.ifBlank { null }?.let { v -> "VLAN $v" }).joinToString(" · ") },
            ))
        }
        BlockSection(d, cfg, refresh)
        Gap(24)
    }
}

@Composable
private fun BlockSection(d: Device, cfg: Config, refresh: () -> Unit) {
    val p = LocalPalette.current
    val scope = rememberCoroutineScope()
    var msg by remember(d.mac) { mutableStateOf<String?>(null) }
    var confirm by remember { mutableStateOf(false) }
    fun send(minutes: Int?) {
        msg = "Working…"
        scope.launch {
            msg = try {
                val r = if (minutes == null) WifiApi.unblock(cfg, d.mac) else WifiApi.block(cfg, d.mac, minutes)
                if (r.ok) null else r.error ?: "That didn't work."
            } catch (e: Exception) {
                e.message ?: "Lost connection to the dashboard server…"
            }
            refresh()
        }
    }
    SectionTitle("Block device")
    HCard {
        when {
            d.blockedUntil != null -> {
                Ink("Blocked ${untilText(d.blockedUntil)}.", bold = true)
                Muted("It can't use the internet or reach other networks, but stays connected.", Modifier.padding(top = 4.dp))
                Gap(10)
                Button(onClick = { send(null) }, colors = ButtonDefaults.buttonColors(containerColor = p.ink, contentColor = p.page)) {
                    Text("Unblock")
                }
            }
            !d.blockable -> Muted(
                if (d.you) "This is the device you're using, so it can't be blocked from here."
                else "Network equipment (access points, the E5 and its VMs, management) can't be blocked here."
            )
            else -> {
                Muted("Stops this device using the internet and reaching other networks. It stays connected, so unblocking works straight away.")
                Gap(10)
                FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    listOf(30 to "Pause 30 min", 60 to "Pause 1 hour", 120 to "Pause 2 hours").forEach { (m, label) ->
                        OutlinedButton(onClick = { send(m) }) { Text(label, color = p.ink) }
                    }
                }
                Gap(4)
                Button(onClick = { confirm = true }, colors = ButtonDefaults.buttonColors(containerColor = p.critical, contentColor = p.onDark)) {
                    Text("Block device connection")
                }
            }
        }
        msg?.let { Muted(it, Modifier.padding(top = 8.dp)) }
    }
    if (confirm) AlertDialog(
        onDismissRequest = { confirm = false },
        title = { Text("Block ${d.name}?") },
        text = { Text("Until you unblock it. It stays connected, so unblocking works straight away.") },
        confirmButton = { TextButton(onClick = { confirm = false; send(0) }) { Text("Block", color = p.critical) } },
        dismissButton = { TextButton(onClick = { confirm = false }) { Text("Cancel", color = p.ink) } },
    )
}

// ================================================================ Blocked

@Composable
fun BlockedScreen(snap: Snapshot?, cfg: Config, openDevice: (String) -> Unit, refresh: () -> Unit) {
    val p = LocalPalette.current
    val scope = rememberCoroutineScope()
    var msg by remember { mutableStateOf<String?>(null) }
    Column(Modifier.fillMaxSize().padding(horizontal = 12.dp).verticalScrollable()) {
        SectionTitle("Blocked devices")
        HCard {
            when {
                snap == null -> Muted("Waiting for data…")
                snap.blocked.isEmpty() -> Muted("No devices are blocked.")
                else -> snap.blocked.forEachIndexed { i, b ->
                    HRow(first = i == 0) {
                        Column(Modifier.weight(1f).clickable { openDevice(b.mac) }) {
                            Ink(b.name, bold = true)
                            Muted((b.network?.let { it.replaceFirstChar { c -> c.uppercase() } + " network" }
                                ?: "Not connected now · ${b.mac}") + " · " + untilText(b.until), size = 12.sp)
                        }
                        OutlinedButton(onClick = {
                            scope.launch {
                                msg = try {
                                    val r = WifiApi.unblock(cfg, b.mac); if (r.ok) null else r.error ?: "That didn't work."
                                } catch (e: Exception) { e.message }
                                refresh()
                            }
                        }) { Text("Unblock", color = p.ink) }
                    }
                }
            }
            msg?.let { Muted(it, Modifier.padding(top = 8.dp)) }
        }
        Muted("A blocked device can't use the internet or reach other networks. It stays connected (Wi-Fi or cable), so unblocking works straight away. Block a device from its page under Connections.",
            Modifier.padding(horizontal = 4.dp, vertical = 8.dp), size = 12.sp)
    }
}

// ================================================================ Join Guest

@Composable
fun GuestScreen(cfg: Config) {
    Column(Modifier.fillMaxSize().padding(horizontal = 12.dp).verticalScrollable()) {
        Gap(12)
        GuestCard(cfg)
    }
}

/** The guest Wi-Fi QR code card: the Join Guest page, and the top bar's QR button pop-up. */
@Composable
fun GuestCard(cfg: Config) {
    val p = LocalPalette.current
    var guest by remember { mutableStateOf<Guest?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    var showPw by remember { mutableStateOf(false) }
    val where by Home.where(LocalContext.current).collectAsState()
    LaunchedEffect(cfg.wifiUrl, cfg.wifiToken, where) {
        if (where != Where.HOME) { error = awayText(where); return@LaunchedEffect }
        error = null
        try {
            guest = WifiApi.guest(cfg)
        } catch (e: Exception) {
            error = e.message ?: "Lost connection to the dashboard server…"
        }
    }
    run {
        HCard {
            val g = guest
            when {
                error != null -> Muted(error!!)
                g == null -> Muted("Loading…")
                !g.ok -> { Ink("Can't show the guest QR code.", bold = true); Muted(g.error ?: "", Modifier.padding(top = 6.dp)) }
                else -> Column(Modifier.fillMaxWidth(), horizontalAlignment = Alignment.CenterHorizontally) {
                    Muted("Guest Wi-Fi · internet only")
                    Ink(g.ssid, size = 22.sp, bold = true)
                    Gap(10)
                    val qr = remember(g.ssid, g.password) { wifiQr(g.ssid, g.password) }
                    // Always dark on white, whatever the theme: cameras read that best.
                    Box(Modifier.clip(RoundedCornerShape(10.dp)).background(Color.White).padding(10.dp)) {
                        Image(qr.asImageBitmap(), contentDescription = "QR code to join the ${g.ssid} Wi-Fi network",
                            modifier = Modifier.size(240.dp), filterQuality = FilterQuality.None)
                    }
                    Gap(12)
                    Text("On the other phone, open the Camera and point it at the code, then tap Join.",
                        color = p.ink, fontSize = 14.sp, textAlign = TextAlign.Center)
                    Gap(12)
                    if (showPw) {
                        Muted("Password", size = 12.sp)
                        Mono(g.password)
                    } else OutlinedButton(onClick = { showPw = true }) { Text("Show password", color = p.ink) }
                    Gap(12)
                    Muted("Guests get internet only: they can't see your devices or each other.", size = 12.sp)
                }
            }
        }
    }
}

/** The standard "WIFI:" QR text (same escaping as the server), drawn as a bitmap. */
private fun wifiQr(ssid: String, password: String): Bitmap {
    fun esc(t: String) = t.replace(Regex("""([\\;,:"])"""), """\\$1""")
    val text = "WIFI:T:WPA;S:${esc(ssid)};P:${esc(password)};;"
    val m = QRCodeWriter().encode(text, BarcodeFormat.QR_CODE, 0, 0, mapOf(EncodeHintType.MARGIN to 0))
    val bmp = Bitmap.createBitmap(m.width, m.height, Bitmap.Config.ARGB_8888)
    for (x in 0 until m.width) for (y in 0 until m.height)
        bmp.setPixel(x, y, if (m[x, y]) android.graphics.Color.BLACK else android.graphics.Color.WHITE)
    return bmp
}

// ================================================================ helpers

@Composable
fun Modifier.verticalScrollable(): Modifier = this.then(Modifier.verticalScroll(rememberScrollState()))

/** Grafana's own greens/yellows/reds, mapped onto the app's status colours by hue. */
private fun statusTone(argb: Long, p: Palette): Color {
    val hsv = FloatArray(3)
    android.graphics.Color.colorToHSV(argb.toInt(), hsv)
    if (hsv[1] < 0.2f) return p.axis
    return when (hsv[0]) {
        in 70f..170f -> p.good
        in 40f..70f -> p.warning
        in 18f..40f -> p.serious
        in 0f..18f, in 330f..360f -> p.critical
        else -> Color(argb)
    }
}

// ================================================================ Problems now

const val PROBLEMS_TILE = "Problems now"

/** What the Home tile "Problems now" counts: the alerts firing right now. */
@Composable
fun ProblemsScreen(cfg: Config) {
    val p = LocalPalette.current
    var list by remember { mutableStateOf<List<Problem>?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    val where by Home.where(LocalContext.current).collectAsState()
    LaunchedEffect(cfg.grafanaUrl, cfg.grafanaToken, where) {
        if (!cfg.statusReady) { error = "No Grafana token yet: run make android-setup with the phone plugged in."; return@LaunchedEffect }
        if (where != Where.HOME) { error = awayText(where); list = null; return@LaunchedEffect }
        while (true) {
            try {
                list = Grafana.problems(cfg); error = null
            } catch (e: Exception) {
                if (e is kotlinx.coroutines.CancellationException) throw e
                error = (e as? GrafanaException)?.message ?: "Can't reach Grafana."
            }
            kotlinx.coroutines.delay(30_000)
        }
    }
    val zone = java.time.ZoneId.systemDefault()
    Column(Modifier.fillMaxSize().padding(horizontal = 12.dp).verticalScrollable()) {
        Gap(12)
        error?.let { HCard { Muted(it) }; Gap() }
        val items = list
        when {
            items == null && error == null -> HCard { Muted("Loading…") }
            items != null && items.isEmpty() -> HCard {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Pill(Level.GOOD, "All clear"); HGap()
                    Ink("Nothing is wrong right now.")
                }
            }
            items != null -> items.forEach { pr ->
                HCard(Modifier.padding(bottom = 8.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        when {
                            pr.priority >= 5 -> Pill(Level.CRITICAL, "Urgent")
                            pr.priority == 4 -> Pill(Level.SERIOUS, "Problem")
                            else -> Pill(Level.WARNING, "Degraded")
                        }
                        Box(Modifier.weight(1f))
                        pr.since?.let {
                            val t = java.time.Instant.ofEpochSecond(it).atZone(zone)
                            val fmt = if (t.toLocalDate() == java.time.LocalDate.now()) "HH:mm" else "EEE HH:mm"
                            Muted("since ${t.format(java.time.format.DateTimeFormatter.ofPattern(fmt))} · " +
                                ago(System.currentTimeMillis() / 1000.0 - it), size = 12.sp)
                        }
                    }
                    Ink(pr.summary, Modifier.padding(top = 6.dp), bold = true)
                    Muted(listOfNotNull(pr.name, pr.host).joinToString(" · "), Modifier.padding(top = 3.dp), size = 12.sp)
                }
            }
        }
        Muted("Refreshes every 30 s. Alerts also arrive as notifications.", Modifier.padding(vertical = 12.dp, horizontal = 4.dp), size = 12.sp)
    }
}
