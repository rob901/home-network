-- Managed by Ansible (roles/openwrt_ap) - local changes are overwritten.
-- Data sent to / received from each Wi-Fi device, for prometheus-node-exporter-lua.
-- Read from hostapd over ubus: iwinfo (the wifi_stations collector) has no byte
-- counts, and the hostapd_stations collector needs hostapd-utils, which would
-- pull a newer Wi-Fi daemon than the AP image's. Counters start when the device
-- connects. From the AP's side: transmit = the device's download, receive = upload.
local ubus = require "ubus"

local function scrape()
  local rx = metric("hostapd_station_receive_bytes_total", "counter")
  local tx = metric("hostapd_station_transmit_bytes_total", "counter")
  local u = ubus.connect()
  if not u then
    return
  end
  for _, obj in ipairs(u:objects()) do
    local ifname = obj:match("^hostapd%.(.+)$")
    if ifname then
      local res = u:call(obj, "get_clients", {})
      if res and res.clients then
        for mac, c in pairs(res.clients) do
          if c.bytes then
            local labels = { ifname = ifname, mac = mac }
            rx(labels, c.bytes.rx)
            tx(labels, c.bytes.tx)
          end
        end
      end
    end
  end
  u:close()
end

return { scrape = scrape }
