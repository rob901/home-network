package io.github.rob901.homenet

import android.Manifest
import android.annotation.SuppressLint
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.PowerManager
import android.provider.Settings
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.text.input.TextFieldState
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.DrawerValue
import androidx.compose.material3.FilterChip
import androidx.compose.material3.ModalDrawerSheet
import androidx.compose.material3.ModalNavigationDrawer
import androidx.compose.material3.NavigationDrawerItem
import androidx.compose.material3.NavigationDrawerItemDefaults
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedSecureTextField
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.rememberDrawerState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.draw.clip
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.foundation.rememberScrollState
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.foundation.layout.width
import androidx.compose.ui.unit.sp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch

class MainActivity : ComponentActivity() {
    companion object {
        const val EXTRA_ALERT = "alert"   // open this message on the Notifications page
    }

    /** Set when a notification is tapped; App() opens the Notifications page. */
    private val openAlert = mutableStateOf<String?>(null)

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        intent.getStringExtra(EXTRA_ALERT)?.let { openAlert.value = it }
    }

    private val askNotifications =
        registerForActivityResult(ActivityResultContracts.RequestPermission()) { }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        Notifier.createChannels(this)
        if (Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED
        ) askNotifications.launch(Manifest.permission.POST_NOTIFICATIONS)
        intent?.getStringExtra(EXTRA_ALERT)?.let { openAlert.value = it }
        setContent { HomenetTheme { App(openAlert.value) { openAlert.value = null } } }
    }

    override fun onResume() {
        super.onResume()
        // (Re)start the alert connection if it is set up and switched on.
        lifecycleScope.launch {
            val cfg = ConfigStore.load(this@MainActivity)
            if (cfg.alertsReady && cfg.alertsOn) AlertService.start(this@MainActivity)
        }
    }
}

/** Pages in the side menu (as on the Wi-Fi dashboard), plus a device's own page. */
sealed class Page(val title: String) {
    data object Home : Page("Home")
    data class Alerts(val openId: String? = null) : Page("Notifications")
    data object Me : Page("This Device")
    data object Speed : Page("Speed Check")
    data object Connections : Page("Connections")
    data class DevicePage(val mac: String) : Page("Device")
    data object Blocked : Page("Blocked Devices")
    data object Problems : Page("Problems now")
    data object Guest : Page("Join Guest")
    data object Settings : Page("Settings")
}

private val MENU = listOf(Page.Home, Page.Alerts(), Page.Me, Page.Speed, Page.Connections, Page.Blocked, Page.Guest, Page.Settings)

@Composable
fun App(openAlert: String? = null, onOpened: () -> Unit = {}) {
    val ctx = LocalContext.current
    val p = LocalPalette.current
    val cfgOrNull by ConfigStore.flow(ctx).collectAsState(initial = null)
    val cfg = cfgOrNull ?: run { Box(Modifier.fillMaxSize().background(p.page)); return }

    var page by remember { mutableStateOf<Page>(Page.Home) }
    LaunchedEffect(openAlert) {
        if (openAlert != null) { page = Page.Alerts(openAlert); onOpened() }
    }
    LaunchedEffect(Unit) { AlertLog.load(ctx) }
    val alertItems by AlertLog.items.collectAsState()
    val alertSeen by AlertLog.seen.collectAsState()
    val unread = alertItems.count { it.time > alertSeen }
    val drawer = rememberDrawerState(DrawerValue.Closed)
    val scope = rememberCoroutineScope()
    val lifecycle = LocalLifecycleOwner.current
    val where by Home.where(ctx).collectAsState()
    val away = where != Where.HOME

    // Wi-Fi dashboard data: every 3 s while the app is on screen.
    var snap by remember { mutableStateOf<Snapshot?>(null) }
    var snapError by remember { mutableStateOf<String?>(null) }
    var poke by remember { mutableIntStateOf(0) }
    val detailMac = (page as? Page.DevicePage)?.mac
    LaunchedEffect(cfg.wifiUrl, cfg.wifiToken, detailMac, poke, away) {
        if (away) { snapError = awayText(where); return@LaunchedEffect }
        lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            while (true) {
                try {
                    snap = WifiApi.snapshot(cfg, detailMac)
                    snapError = null
                } catch (e: Exception) {
                    snapError = when (e) {
                        is WifiApiException -> e.message
                        else -> "Can't reach the dashboard server. Not on the admin Wi-Fi (or the VPN)?"
                    }
                }
                delay(3000)
            }
        }
    }
    // Grafana tiles: every minute while on screen.
    var tiles by remember { mutableStateOf<List<Tile>>(emptyList()) }
    var tilesError by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(cfg.grafanaUrl, cfg.grafanaToken, away) {
        if (!cfg.statusReady) {
            tilesError = "No Grafana token yet: run make android-setup with the phone plugged in."
            return@LaunchedEffect
        }
        if (away) { tilesError = awayText(where); return@LaunchedEffect }
        lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
            while (true) {
                try {
                    tiles = Grafana.tiles(cfg)
                    tilesError = null
                } catch (e: Exception) {
                    tilesError = (e as? GrafanaException)?.message ?: "Can't reach Grafana."
                }
                delay(60_000)
            }
        }
    }

    fun go(to: Page) {
        page = to
        scope.launch { drawer.close() }
    }
    BackHandler(enabled = drawer.isOpen || page != Page.Home) {
        when {
            drawer.isOpen -> scope.launch { drawer.close() }
            page is Page.DevicePage -> page = Page.Connections
            else -> page = Page.Home
        }
    }

    ModalNavigationDrawer(
        drawerState = drawer,
        drawerContent = {
            ModalDrawerSheet(modifier = Modifier.width(300.dp), drawerContainerColor = p.page, drawerContentColor = p.ink) {
                Text("Network Management", color = p.ink, fontWeight = FontWeight.Bold, fontSize = 18.sp,
                    modifier = Modifier.padding(start = 24.dp, top = 24.dp, bottom = 12.dp))
                MENU.forEach { item ->
                    NavigationDrawerItem(
                        label = { Text(item.title, fontSize = 16.sp) },
                        badge = if (item is Page.Alerts && unread > 0) {
                            { Text(if (unread > 99) "99+" else "$unread", color = p.ink, fontWeight = FontWeight.Bold) }
                        } else null,
                        selected = page == item || (item == Page.Connections && page is Page.DevicePage) ||
                            (item is Page.Alerts && page is Page.Alerts),
                        onClick = { go(item) },
                        modifier = Modifier.padding(horizontal = 12.dp),
                        colors = NavigationDrawerItemDefaults.colors(
                            selectedContainerColor = p.grid, unselectedContainerColor = p.page,
                            selectedTextColor = p.ink, unselectedTextColor = p.ink,
                        ),
                    )
                }
            }
        },
    ) {
        Column(Modifier.fillMaxSize().background(p.page).safeDrawingPadding()) {
            var showGuest by remember { mutableStateOf(false) }
            TopBar(page, where, onMenu = { scope.launch { drawer.open() } }, onBack = { page = Page.Connections },
                onQr = { showGuest = true })
            if (showGuest) androidx.compose.ui.window.Dialog(onDismissRequest = { showGuest = false }) {
                Column(Modifier.clip(RoundedCornerShape(16.dp)).background(p.page).padding(12.dp)
                    .verticalScroll(rememberScrollState())) {
                    GuestCard(cfg)
                    androidx.compose.material3.TextButton(onClick = { showGuest = false },
                        modifier = Modifier.align(Alignment.End)) { Text("Close", color = p.ink) }
                }
            }
            Box(Modifier.weight(1f)) {
                when (val pg = page) {
                    Page.Home -> HomeScreen(snap, snapError, tiles, tilesError) { go(it) }
                    is Page.Alerts -> AlertsScreen(cfg, pg.openId)
                    Page.Me -> ThisDeviceScreen(snap)
                    Page.Speed -> SpeedScreen(snap, cfg) { poke++ }
                    Page.Connections -> ConnectionsScreen(snap) { page = Page.DevicePage(it) }
                    is Page.DevicePage -> DeviceScreen(snap, pg.mac, cfg) { poke++ }
                    Page.Problems -> ProblemsScreen(cfg)
                    Page.Blocked -> BlockedScreen(snap, cfg, { page = Page.DevicePage(it) }) { poke++ }
                    Page.Guest -> GuestScreen(cfg)
                    Page.Settings -> SettingsScreen(cfg)
                }
            }
        }
    }
}

@Composable
private fun TopBar(page: Page, where: Where, onMenu: () -> Unit, onBack: () -> Unit, onQr: () -> Unit) {
    val p = LocalPalette.current
    Column {
        Row(Modifier.fillMaxWidth().height(52.dp).padding(horizontal = 6.dp), verticalAlignment = Alignment.CenterVertically) {
            if (page is Page.DevicePage) {
                Text("‹ Connections", color = p.ink, fontSize = 16.sp, fontWeight = FontWeight.SemiBold,
                    modifier = Modifier.clickable(onClick = onBack).padding(10.dp))
            } else {
                // Hamburger, drawn (no icon library needed).
                Canvas(Modifier.size(44.dp).clickable(onClick = onMenu).padding(11.dp)
                    .semantics { contentDescription = "Open menu" }) {
                    val w = 2.dp.toPx()
                    listOf(0.2f, 0.5f, 0.8f).forEach { f ->
                        drawLine(p.ink, Offset(0f, size.height * f), Offset(size.width, size.height * f), w)
                    }
                }
                Text("Network Management", color = p.ink, fontWeight = FontWeight.Bold, fontSize = 17.sp)
                Text("  ·  ${page.title}", color = p.ink2, fontSize = 15.sp, maxLines = 1)
            }
            Box(Modifier.weight(1f))   // the only weighted item: pushes the QR button to the right edge
            if (where != Where.HOME) {
                Text(if (where == Where.AWAY) "Away" else "Offline", color = p.ink, fontSize = 13.sp,
                    fontWeight = FontWeight.SemiBold,
                    modifier = Modifier.clip(RoundedCornerShape(50)).background(p.grid)
                        .padding(horizontal = 10.dp, vertical = 4.dp)
                        .semantics { contentDescription = "Away from home: the app isn't connecting" })
            }
            // Guest Wi-Fi QR code from any page (as on the old web dashboard): a drawn QR glyph.
            Canvas(Modifier.size(44.dp).clickable(onClick = onQr).padding(11.dp)
                .semantics { contentDescription = "Guest Wi-Fi QR code" }) {
                val u = size.width / 7f
                val w = 1.6.dp.toPx()
                fun finder(x: Float, y: Float) {
                    drawRect(p.ink, Offset(x * u + w / 2, y * u + w / 2), Size(3 * u - w, 3 * u - w),
                        style = androidx.compose.ui.graphics.drawscope.Stroke(w))
                    drawRect(p.ink, Offset((x + 1) * u, (y + 1) * u), Size(u, u))
                }
                finder(0f, 0f); finder(4f, 0f); finder(0f, 4f)
                listOf(4f to 4f, 6f to 4f, 5f to 5f, 4f to 6f, 6f to 6f).forEach { (x, y) ->
                    drawRect(p.ink, Offset(x * u, y * u), Size(u, u))
                }
            }
        }
        Box(Modifier.fillMaxWidth().height(1.dp).background(p.grid))
    }
}

// ---------------------------------------------------------------- Settings

@SuppressLint("BatteryLife")
@Composable
fun SettingsScreen(cfg: Config) {
    val ctx = LocalContext.current
    val p = LocalPalette.current
    val scope = rememberCoroutineScope()
    val alertState by AlertService.state.collectAsState()

    var ntfyUrl by remember(cfg) { mutableStateOf(cfg.ntfyUrl) }
    var ntfyUser by remember(cfg) { mutableStateOf(cfg.ntfyUser) }
    val ntfyPassword = remember(cfg) { TextFieldState() }         // blank = keep
    var topics by remember(cfg) { mutableStateOf(cfg.topics) }
    var wifiUrl by remember(cfg) { mutableStateOf(cfg.wifiUrl) }
    val wifiToken = remember(cfg) { TextFieldState() }            // blank = keep
    var grafanaUrl by remember(cfg) { mutableStateOf(cfg.grafanaUrl) }
    val grafanaToken = remember(cfg) { TextFieldState() }         // blank = keep
    var quietOn by remember(cfg) { mutableStateOf(cfg.quietEnabled) }
    var quietStart by remember(cfg) { mutableStateOf(hhmm(cfg.quietStart)) }
    var quietEnd by remember(cfg) { mutableStateOf(hhmm(cfg.quietEnd)) }
    var nightMin by remember(cfg) { mutableIntStateOf(cfg.nightMinPriority) }
    var saved by remember { mutableStateOf<String?>(null) }

    Column(
        Modifier.fillMaxSize().verticalScrollable().padding(horizontal = 16.dp),
        verticalArrangement = Arrangement.spacedBy(10.dp),
    ) {
        SectionTitle("Alerts")
        Row(verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Ink("Alerts on this phone")
                Muted(alertState, size = 12.sp)
            }
            Switch(checked = cfg.alertsOn, onCheckedChange = { on ->
                scope.launch {
                    ConfigStore.save(ctx, cfg.copy(alertsOn = on))
                    if (on && cfg.alertsReady) AlertService.start(ctx) else AlertService.stop(ctx)
                }
            })
        }
        Field("ntfy server", ntfyUrl) { ntfyUrl = it }
        Field("ntfy user", ntfyUser) { ntfyUser = it }
        SecretField(if (cfg.ntfyPassword.isEmpty()) "ntfy password" else "ntfy password (saved; type to replace)", ntfyPassword)
        Field("Topics (comma-separated)", topics) { topics = it }

        SectionTitle("Quiet hours")
        Row(verticalAlignment = Alignment.CenterVertically) {
            Ink("Quiet hours", Modifier.weight(1f))
            Switch(checked = quietOn, onCheckedChange = { quietOn = it })
        }
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Field("From (HH:MM)", quietStart, Modifier.weight(1f)) { quietStart = it }
            Field("To (HH:MM)", quietEnd, Modifier.weight(1f)) { quietEnd = it }
        }
        Ink("At night, ring only for priority:", size = 14.sp)
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            listOf(5 to "5 only", 4 to "4 and 5", 3 to "3 to 5").forEach { (pr, label) ->
                FilterChip(selected = nightMin == pr, onClick = { nightMin = pr }, label = { Text(label) })
            }
        }
        Muted("Others still arrive at night, silently.", size = 12.sp)

        SectionTitle("Wi-Fi dashboard server")
        Field("Address", wifiUrl) { wifiUrl = it }
        SecretField(if (cfg.wifiToken.isEmpty()) "API token" else "API token (saved; type to replace)", wifiToken)

        SectionTitle("Grafana")
        Field("Address", grafanaUrl) { grafanaUrl = it }
        SecretField(if (cfg.grafanaToken.isEmpty()) "Grafana token" else "Grafana token (saved; type to replace)", grafanaToken)

        Button(
            colors = ButtonDefaults.buttonColors(containerColor = p.ink, contentColor = p.page),
            onClick = {
                val start = parseHhmm(quietStart)
                val end = parseHhmm(quietEnd)
                if (start == null || end == null) {
                    saved = "Quiet hours: use HH:MM, e.g. 22:00"
                    return@Button
                }
                scope.launch {
                    val next = cfg.copy(
                        ntfyUrl = ntfyUrl.trim(), ntfyUser = ntfyUser.trim(),
                        ntfyPassword = ntfyPassword.text.toString().ifEmpty { cfg.ntfyPassword },
                        topics = topics.replace(" ", ""),
                        wifiUrl = wifiUrl.trim(),
                        wifiToken = wifiToken.text.toString().trim().ifEmpty { cfg.wifiToken },
                        grafanaUrl = grafanaUrl.trim(),
                        grafanaToken = grafanaToken.text.toString().trim().ifEmpty { cfg.grafanaToken },
                        quietEnabled = quietOn, quietStart = start, quietEnd = end, nightMinPriority = nightMin,
                    )
                    ConfigStore.save(ctx, next)
                    if (next.alertsReady && next.alertsOn) {
                        AlertService.stop(ctx)
                        AlertService.start(ctx)   // reconnect with the new settings
                    }
                    saved = "Saved"
                }
            },
        ) { Text("Save") }
        saved?.let { Muted(it, size = 12.sp) }

        SectionTitle("Phone settings")
        PhoneSettings(ctx)
        Gap(24)
    }
}

@SuppressLint("BatteryLife")
@Composable
fun PhoneSettings(ctx: Context) {
    val p = LocalPalette.current
    val pm = ctx.getSystemService(PowerManager::class.java)
    val unrestricted = pm.isIgnoringBatteryOptimizations(ctx.packageName)
    if (unrestricted) Row(verticalAlignment = Alignment.CenterVertically) {
        Pill(Level.GOOD, "Not put to sleep"); HGap(); Muted("Battery", size = 13.sp)
    } else {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Pill(Level.WARNING, "May be put to sleep"); HGap()
            Muted("Android (and Samsung) can delay alerts", size = 13.sp)
        }
        OutlinedButton(onClick = {
            ctx.startActivity(
                Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:${ctx.packageName}"))
            )
        }) { Text("Don't put to sleep", color = p.ink) }
    }
    OutlinedButton(onClick = {
        ctx.startActivity(
            Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, ctx.packageName)
        )
    }) { Text("Notification sounds per priority", color = p.ink) }
}

@Composable
fun Field(label: String, value: String, modifier: Modifier = Modifier.fillMaxWidth(), onChange: (String) -> Unit) {
    OutlinedTextField(value = value, onValueChange = onChange, label = { Text(label) }, singleLine = true, modifier = modifier)
}

@Composable
fun SecretField(label: String, state: TextFieldState) {
    OutlinedSecureTextField(state = state, label = { Text(label) }, modifier = Modifier.fillMaxWidth())
}

private fun hhmm(min: Int) = "%02d:%02d".format(min / 60, min % 60)

private fun parseHhmm(s: String): Int? {
    val parts = s.trim().split(":")
    if (parts.size != 2) return null
    val h = parts[0].toIntOrNull() ?: return null
    val m = parts[1].toIntOrNull() ?: return null
    return if (h in 0..23 && m in 0..59) h * 60 + m else null
}

/** What the pages say instead of an error when the phone isn't at home. */
fun awayText(where: Where): String = when (where) {
    Where.OFFLINE -> "No network."
    else -> "Away from home. This works on the home Wi-Fi (later also over the VPN). " +
        "Alerts sent meanwhile arrive when you're back."
}
