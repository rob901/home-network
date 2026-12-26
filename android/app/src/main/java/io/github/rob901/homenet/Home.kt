package io.github.rob901.homenet

import android.content.Context
import android.net.ConnectivityManager
import android.net.LinkProperties
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.stateIn
import java.net.Inet4Address
import java.net.InetAddress

/** Where the phone is, as far as reaching home goes. */
enum class Where { HOME, AWAY, OFFLINE }

/**
 * Works out whether the phone is on a home network, without trying to reach
 * home (on the guest Wi-Fi every try would be a blocked connection and set off
 * the BlockedConnections alert).
 *
 * Home = the phone's current network is Wi-Fi or a VPN, and one of its own
 * addresses is inside a subnet in Config.homeNets. make android-setup fills
 * homeNets from private.yml (the admin Wi-Fi subnet), so the subnet is only on
 * the phone, encrypted, and never in the repo. Add the VPN's subnet there later
 * and the app treats "connected over the VPN" as home too.
 *
 * Mobile data never counts, even if the carrier hands out a 10.x address.
 * If homeNets is empty (not set up yet), every network counts as home: the app
 * behaves as it did before Away mode.
 */
object Home {
    private data class Net(val wifiOrVpn: Boolean, val addrs: List<InetAddress>)

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
    private val net = MutableStateFlow<Net?>(null)
    private var started = false

    // For the dashboard server: over the VPN it sees the phone's VPN address,
    // not its Wi-Fi one, so it can't tell which AP the phone is on. While the
    // VPN carries the phone's traffic, the app tells it the Wi-Fi address.
    @Volatile private var vpnDefault = false
    @Volatile private var wifiV4: String? = null

    /** The phone's Wi-Fi address, only while its traffic goes through a VPN; otherwise null. */
    fun wifiHint(): String? = if (vpnDefault) wifiV4 else null
    private lateinit var whereFlow: StateFlow<Where>

    /** Starts watching (once per process) and returns the current answer as a flow. */
    @Synchronized
    fun where(ctx: Context): StateFlow<Where> {
        if (!started) {
            val app = ctx.applicationContext
            val cm = app.getSystemService(ConnectivityManager::class.java)
            var caps: NetworkCapabilities? = null
            var link: LinkProperties? = null
            fun update() {
                val c = caps
                val l = link
                vpnDefault = c?.hasTransport(NetworkCapabilities.TRANSPORT_VPN) == true
                net.value = if (c == null || l == null) null else Net(
                    c.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) ||
                        c.hasTransport(NetworkCapabilities.TRANSPORT_VPN),
                    l.linkAddresses.map { it.address },
                )
            }
            cm.registerDefaultNetworkCallback(object : ConnectivityManager.NetworkCallback() {
                override fun onCapabilitiesChanged(network: Network, nc: NetworkCapabilities) {
                    caps = nc; update()
                }
                override fun onLinkPropertiesChanged(network: Network, lp: LinkProperties) {
                    link = lp; update()
                }
                override fun onLost(network: Network) {
                    caps = null; link = null; update()
                }
            })
            // The Wi-Fi network underneath (requests match non-VPN networks by default).
            cm.registerNetworkCallback(
                NetworkRequest.Builder().addTransportType(NetworkCapabilities.TRANSPORT_WIFI).build(),
                object : ConnectivityManager.NetworkCallback() {
                    override fun onLinkPropertiesChanged(network: Network, lp: LinkProperties) {
                        wifiV4 = lp.linkAddresses.map { it.address }.firstOrNull { it is Inet4Address }?.hostAddress
                    }
                    override fun onLost(network: Network) {
                        wifiV4 = null
                    }
                },
            )
            whereFlow = combine(net, ConfigStore.flow(app)) { n, cfg -> decide(n, cfg.homeNets) }
                .stateIn(scope, SharingStarted.Eagerly, Where.HOME)
            started = true
        }
        return whereFlow
    }

    /** The answer right now, read directly (for a receiver in a freshly started process). */
    fun now(ctx: Context, cfg: Config): Where {
        val cm = ctx.applicationContext.getSystemService(ConnectivityManager::class.java)
        val n = cm.activeNetwork
        val c = n?.let { cm.getNetworkCapabilities(it) }
        val l = n?.let { cm.getLinkProperties(it) }
        val net = if (c == null || l == null) null else Net(
            c.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) || c.hasTransport(NetworkCapabilities.TRANSPORT_VPN),
            l.linkAddresses.map { it.address },
        )
        return decide(net, cfg.homeNets)
    }

    private fun decide(n: Net?, homeNets: String): Where {
        if (n == null) return Where.OFFLINE
        val subnets = homeNets.split(',').mapNotNull { Subnet.parse(it.trim()) }
        if (subnets.isEmpty()) return Where.HOME
        if (!n.wifiOrVpn) return Where.AWAY
        return if (n.addrs.any { a -> subnets.any { it.contains(a) } }) Where.HOME else Where.AWAY
    }

    /** An IPv4 or IPv6 prefix such as 10.1.2.0/24. */
    private class Subnet(private val base: ByteArray, private val bits: Int) {
        fun contains(a: InetAddress): Boolean {
            val b = a.address
            if (b.size != base.size) return false
            for (i in 0 until bits) {
                val mask = 0x80 ushr (i % 8)
                if ((b[i / 8].toInt() and mask) != (base[i / 8].toInt() and mask)) return false
            }
            return true
        }

        companion object {
            fun parse(s: String): Subnet? {
                val (ip, len) = s.split('/').let { if (it.size == 2) it[0] to it[1] else return null }
                // Only literal addresses: never look a name up here.
                if (!ip.all { it.isDigit() || it == '.' || it == ':' || it.lowercaseChar() in 'a'..'f' }) return null
                val base = runCatching { InetAddress.getByName(ip).address }.getOrNull() ?: return null
                val bits = len.toIntOrNull()?.takeIf { it in 0..base.size * 8 } ?: return null
                return Subnet(base, bits)
            }
        }
    }
}
