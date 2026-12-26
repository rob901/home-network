package io.github.rob901.homenet

import android.content.Intent
import android.net.Uri
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.pulltorefresh.PullToRefreshBox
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
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.launch
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import java.time.format.DateTimeFormatter

private enum class AlertFilter(val label: String) { ALL("All"), NEEDS("Needs you"), ALERTS("Alerts"), FYI("FYI") }

/** Has command buttons, none pressed yet, and the question isn't over (its "until" time,
 *  or a day without one): pressing any button (Accept, Postpone, ...) answers it. */
private fun NtfyMessage.needsYou(pressed: Map<String, String>): Boolean {
    val commands = actions.filter { it.action == "http" }
    return commands.isNotEmpty() && !expired() && commands.none { pressed[AlertLog.key(id, it.label)] == "sent" }
}

/** Same split as the senders use: priority 1-2 without buttons is FYI, the rest are alerts. */
private fun NtfyMessage.isFyi() = priority <= 2 && actions.isEmpty()

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun AlertsScreen(cfg: Config, openId: String?) {
    val ctx = LocalContext.current
    val p = LocalPalette.current
    val items by AlertLog.items.collectAsState()
    val pressed by AlertLog.pressed.collectAsState()
    val waiting = items.count { it.needsYou(pressed) }
    var filter by remember { mutableStateOf(AlertFilter.ALL) }
    var expanded by remember(openId) { mutableStateOf(setOfNotNull(openId)) }
    var note by remember { mutableStateOf<String?>(null) }
    var confirmClear by remember { mutableStateOf(false) }
    // what was unread when the page opened stays marked while you look at it
    val seenAtOpen = remember { AlertLog.seen.value }

    val where by Home.where(ctx).collectAsState()
    var refreshing by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()

    // Everything home's ntfy still keeps (72 h): only reachable at home or on the VPN.
    suspend fun reload() {
        note = if (where != Where.HOME) {
            "Away: connect the VPN to load the full messages."
        } else try {
            AlertLog.backfill(ctx, cfg); null
        } catch (e: Exception) {
            if (e is kotlinx.coroutines.CancellationException) throw e
            "Couldn't fetch older messages from ntfy; showing what this phone received."
        }
    }

    LaunchedEffect(cfg.ntfyUrl, cfg.ntfyPassword, cfg.topics, where) {
        AlertLog.load(ctx)
        reload()
    }
    LaunchedEffect(items) { AlertLog.markSeen(ctx) }

    val shown = items.filter {
        when (filter) {
            AlertFilter.ALL -> true
            AlertFilter.NEEDS -> it.needsYou(pressed)
            AlertFilter.ALERTS -> !it.isFyi()
            AlertFilter.FYI -> it.isFyi()
        }
    }
    val zone = ZoneId.systemDefault()
    val days = shown.groupBy { Instant.ofEpochSecond(it.time).atZone(zone).toLocalDate() }
    val listState = rememberLazyListState()
    LaunchedEffect(openId, items.isNotEmpty()) {
        if (openId == null) return@LaunchedEffect
        // header row + one row per day header before it
        var idx = 1
        for ((_, msgs) in days) {
            idx++
            val i = msgs.indexOfFirst { it.id == openId }
            if (i >= 0) { listState.scrollToItem(idx + i); break }
            idx += msgs.size
        }
    }

    PullToRefreshBox(
        isRefreshing = refreshing,
        onRefresh = { scope.launch { refreshing = true; try { reload() } finally { refreshing = false } } },
        modifier = Modifier.fillMaxSize(),
    ) {
        LazyColumn(Modifier.fillMaxSize().padding(horizontal = 12.dp), state = listState) {
            item {
                Column(Modifier.padding(top = 12.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        FlowRow(Modifier.weight(1f), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                            AlertFilter.entries.forEach { f ->
                                if (f == AlertFilter.NEEDS && waiting == 0 && filter != f) return@forEach
                                Chip(if (f == AlertFilter.NEEDS) "${f.label} ($waiting)" else f.label, filter == f) { filter = f }
                            }
                        }
                        if (items.isNotEmpty()) TextButton(onClick = { confirmClear = true }) { Text("Clear all", color = p.ink) }
                    }
                    note?.let { Muted(it, Modifier.padding(top = 6.dp), size = 12.sp) }
                    if (!cfg.alertsReady) Muted("Alerts aren't set up yet: run make android-setup with the phone plugged in.",
                        Modifier.padding(top = 6.dp))
                    else if (shown.isEmpty()) HCard(Modifier.padding(top = 10.dp)) {
                        Muted(if (items.isEmpty()) "No notifications yet." else "Nothing in this view.")
                    }
                }
            }
            days.forEach { (day, msgs) ->
                item(key = "day-$day") { SectionTitle(dayLabel(day), Modifier.padding(top = 16.dp)) }
                items(msgs, key = { it.id }) { m ->
                    AlertCard(m, unread = m.time > seenAtOpen, open = m.id in expanded, needsYou = m.needsYou(pressed)) {
                        expanded = if (m.id in expanded) expanded - m.id else expanded + m.id
                    }
                }
            }
            item { Box(Modifier.padding(bottom = 24.dp)) }
        }
    }

    if (confirmClear) AlertDialog(
        onDismissRequest = { confirmClear = false },
        title = { Text("Clear all notifications?") },
        text = { Text("This only clears the list on this phone. ntfy keeps its own copy for a while, so recent ones may come back the next time this page opens.") },
        confirmButton = { TextButton(onClick = { AlertLog.clear(ctx); confirmClear = false }) { Text("Clear", color = p.critical) } },
        dismissButton = { TextButton(onClick = { confirmClear = false }) { Text("Cancel", color = p.ink) } },
        containerColor = p.surface, titleContentColor = p.ink, textContentColor = p.ink,
    )
}

private fun dayLabel(d: LocalDate): String {
    val today = LocalDate.now()
    return when (d) {
        today -> "Today"
        today.minusDays(1) -> "Yesterday"
        else -> d.format(DateTimeFormatter.ofPattern("EEE d MMM"))
    }
}

@Composable
private fun PriorityBadge(priority: Int) = when {
    priority >= 5 -> Pill(Level.CRITICAL, "Urgent")
    priority == 4 -> Pill(Level.SERIOUS, "Problem")
    priority == 3 -> Tag("WAITING")
    else -> Tag("FYI")
}

@Composable
private fun AlertCard(m: NtfyMessage, unread: Boolean, open: Boolean, needsYou: Boolean, onToggle: () -> Unit) {
    val ctx = LocalContext.current
    val p = LocalPalette.current
    val time = Instant.ofEpochSecond(m.time).atZone(ZoneId.systemDefault()).toLocalTime()
        .format(DateTimeFormatter.ofPattern("HH:mm"))
    HCard(Modifier.padding(top = 8.dp).clickable(onClick = onToggle)) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            if (unread) Box(Modifier.size(8.dp).clip(CircleShape).background(p.ink))
            PriorityBadge(m.priority)
            if (needsYou) Pill(Level.WARNING, "Action needed")
            Box(Modifier.weight(1f))
            Muted(time, size = 12.sp)
        }
        Ink(m.title?.takeIf { it.isNotBlank() } ?: m.topic, Modifier.padding(top = 6.dp), bold = true)
        val text = m.message.orEmpty()
        if (text.isNotBlank()) Muted(text, Modifier.padding(top = 3.dp), size = 13.sp, maxLines = if (open) Int.MAX_VALUE else 3)
        // command buttons always show (filled until pressed); links and details when opened
        val commands = m.actions.filter { it.action == "http" }
        val links = if (open) buildList {
            m.click?.takeIf { it.isNotBlank() }?.let { add(NtfyAction(action = "view", label = "Open link", url = it)) }
            addAll(m.actions.filter { it.action == "view" })
        } else emptyList()
        val over = commands.isNotEmpty() && m.expired()
        val buttons = (if (needsYou || (open && !over)) commands else emptyList()) + links
        if (buttons.isNotEmpty()) FlowRow(Modifier.padding(top = 10.dp), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            buttons.forEach { a -> ActionButton(m, a) }
        }
        if (open && over) Muted("Buttons no longer apply: this has already happened.", Modifier.padding(top = 8.dp), size = 12.sp)
        if (open) {
            Muted("${m.topic} · priority ${m.priority}" + (if (m.shownTags.isNotEmpty()) " · ${m.shownTags.joinToString(", ")}" else ""),
                Modifier.padding(top = 8.dp), size = 11.sp)
        } else if (!needsYou && ((m.actions.isNotEmpty() && !over) || !m.click.isNullOrBlank())) {
            Muted("Tap for buttons", Modifier.padding(top = 4.dp), size = 11.sp)
        }
    }
}

/** The same thing the notification's button does. */
private fun runAction(ctx: android.content.Context, m: NtfyMessage, a: NtfyAction) {
    when (a.action) {
        "view" -> runCatching {
            ctx.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(a.url)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        }
        "http" -> ctx.sendBroadcast(
            Intent(ctx, ActionReceiver::class.java)
                .putExtra(ActionReceiver.EXTRA_ACTION, ntfyJson.encodeToString(NtfyAction.serializer(), a))
                .putExtra(ActionReceiver.EXTRA_NOTIFICATION, m.id.hashCode())
                .putExtra(ActionReceiver.EXTRA_TITLE, m.title ?: "Home")
                .putExtra(ActionReceiver.EXTRA_MSG_ID, m.id)
        )
    }
}

@Composable
private fun Chip(text: String, on: Boolean, onClick: () -> Unit) {
    val p = LocalPalette.current
    Text(text, color = if (on) p.page else p.ink, fontSize = 13.sp,
        modifier = Modifier.clip(RoundedCornerShape(50)).background(if (on) p.ink else p.surface)
            .clickable(onClick = onClick).padding(horizontal = 14.dp, vertical = 8.dp))
}

/** Link buttons stay outlined; command buttons are filled until sent, then clear with a tick. */
@Composable
private fun ActionButton(m: NtfyMessage, a: NtfyAction) {
    val ctx = LocalContext.current
    val p = LocalPalette.current
    if (a.action != "http") {
        OutlinedButton(onClick = { runAction(ctx, m, a) }) { Text(a.label, color = p.ink) }
        return
    }
    val pressed by AlertLog.pressed.collectAsState()
    when (pressed[AlertLog.key(m.id, a.label)]) {
        "sending" -> OutlinedButton(onClick = {}, enabled = false) { Text("Sending…", color = p.ink2) }
        "sent" -> OutlinedButton(onClick = {}, enabled = false) { Text("✓ ${a.label} sent", color = p.ink2) }
        else -> Column {
            Button(onClick = { runAction(ctx, m, a) },
                colors = ButtonDefaults.buttonColors(containerColor = p.ink, contentColor = p.page)) {
                Text(a.label)
            }
            if (pressed[AlertLog.key(m.id, a.label)] == "failed") Muted("✕ didn't go through, try again", size = 11.sp)
        }
    }
}
