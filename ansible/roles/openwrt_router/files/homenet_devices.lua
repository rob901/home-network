-- Managed by Ansible (roles/openwrt_router) - local changes are overwritten.
-- Device names for the Access points dashboard, for prometheus-node-exporter-lua:
-- one homenet_device_info{mac, name, ip} per device the router knows, from
-- the fixed names (DHCP reservations) and the DHCP leases. Joined to the APs'
-- per-device stats by MAC in Grafana.
-- Value: when the entry was last valid (lease expiry; now for fixed names), so
-- Prometheus can keep the newest name per MAC for a while after the router
-- forgets a lease (the lease list is in RAM and empties when the router restarts).
-- Names come from the devices themselves (any network, guest included), so
-- they are cut down to letters, digits, '-', '_' and '.', 40 characters at most.

local function clean(s)
  if not s or s == "*" then
    return ""
  end
  return (s:gsub("[^%w%-%_%.]", "")):sub(1, 40)
end

local function scrape()
  local info = metric("homenet_device_info", "gauge")
  local now = os.time()
  local seen = {}

  -- Fixed names: dhcp.@host[n].mac / .name / .ip
  local hosts = {}
  local p = io.popen("uci -q show dhcp")
  if p then
    for line in p:lines() do
      local idx, key, val = line:match("^dhcp%.@host%[(%d+)%]%.(%w+)='(.*)'$")
      if idx then
        hosts[idx] = hosts[idx] or {}
        hosts[idx][key] = val
      end
    end
    p:close()
  end
  for _, h in pairs(hosts) do
    if h.mac and h.name then
      for mac in h.mac:gmatch("%S+") do
        mac = mac:lower()
        if not seen[mac] then
          seen[mac] = true
          info({ mac = mac, name = clean(h.name), ip = h.ip or "" }, now)
        end
      end
    end
  end

  -- Leases: "<expiry> <mac> <ip> <name|*> <client id>"
  local f = io.open("/tmp/dhcp.leases", "r")
  if f then
    for line in f:lines() do
      local exp, mac, ip, name = line:match("^(%d+)%s+(%S+)%s+(%S+)%s+(%S+)")
      if mac then
        mac = mac:lower()
        local n = clean(name)
        if not seen[mac] and n ~= "" then
          seen[mac] = true
          local e = tonumber(exp)
          info({ mac = mac, name = n, ip = ip }, (e and e > 0) and e or now)
        end
      end
    end
    f:close()
  end
end

return { scrape = scrape }
