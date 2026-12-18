-- Managed by Ansible (roles/openwrt_ap) - local changes are overwritten.
-- Channel use (airtime) per radio, for prometheus-node-exporter-lua: how much
-- of the time the channel in use was busy, and why. Counters in seconds, from
-- hostapd's survey over ubus (iwinfo survey, the entry for the frequency in
-- use), one radio = its phyN-ap0 interface:
--   active    time the radio listened on this channel
--   busy      time the channel was busy (anything: Wi-Fi or other noise)
--   receive   time spent receiving Wi-Fi frames (own devices, the mesh and
--             neighbours' networks)
--   transmit  time this AP spent sending
-- busy - receive - transmit = other: non-Wi-Fi noise, or Wi-Fi too weak to decode.
-- ubus, not `iw ... | read`: reading a pipe here fails now and then
-- ("Interrupted system call"). The counters restart when the channel
-- changes; rate() copes with that.
local ubus = require "ubus"

local FIELDS = {
  active_time = "homenet_wifi_channel_active_seconds_total",
  busy_time = "homenet_wifi_channel_busy_seconds_total",
  rx_time = "homenet_wifi_channel_receive_seconds_total",
  tx_time = "homenet_wifi_channel_transmit_seconds_total",
}

local function scrape()
  local m = {}
  for key, name in pairs(FIELDS) do
    m[key] = metric(name, "counter")
  end
  local u = ubus.connect()
  if not u then
    return
  end
  local devs = u:call("iwinfo", "devices", {})
  for _, ifname in ipairs(devs and devs.devices or {}) do
    local phy = ifname:match("^(phy%d+)%-ap0$")
    if phy then
      local info = u:call("iwinfo", "info", { device = ifname })
      local sv = u:call("iwinfo", "survey", { device = ifname })
      local mhz = info and info.frequency
      for _, r in ipairs(mhz and sv and sv.results or {}) do
        if r.mhz == mhz and (r.active_time or 0) > 0 then
          local labels = { phy = phy, band = mhz < 3000 and "2.4 GHz" or "5 GHz", frequency = tostring(mhz) }
          for key, fn in pairs(m) do
            if r[key] then
              fn(labels, r[key] / 1000)
            end
          end
        end
      end
    end
  end
  u:close()
end

return { scrape = scrape }
