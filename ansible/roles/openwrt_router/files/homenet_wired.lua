-- Managed by Ansible (roles/openwrt_router) - local changes are overwritten.
-- Wired devices for the Access points dashboard, for prometheus-node-exporter-lua.
-- Networks come from /etc/homenet/wired-networks ("<network> <device> <label>").
--   homenet_wired_device_info{mac, ip, network, dns}  1 per device the router
--     hears on that network now (neighbour table; ip = its IPv4 address;
--     dns = the router's DNS name for that address, if any - the longest one,
--     so the Mac mini is "mac-mini", not "grafana")
--   homenet_wired_receive_bytes_total{mac, addr, network}   sent by the device
--   homenet_wired_transmit_bytes_total{mac, addr, network}  sent to the device
--     per address (IPv4 and IPv6), from the nftables table homenet_wired.
--     Only traffic through the router: internet and other networks.
-- `network` is the label from the config file.

local ONLINE = { REACHABLE = true, STALE = true, DELAY = true, PROBE = true, PERMANENT = true }

local function lines(cmd)
  local out = {}
  local p = io.popen(cmd)
  if p then
    for l in p:lines() do
      out[#out + 1] = l
    end
    p:close()
  end
  return out
end

-- IPv4 -> DNS name, from the router's fixed DNS entries (dhcp.@domain).
local function dns_names()
  local by_idx, names = {}, {}
  for _, l in ipairs(lines("uci -q show dhcp")) do
    local idx, key, val = l:match("^dhcp%.@domain%[(%d+)%]%.(%w+)='(.*)'$")
    if idx then
      by_idx[idx] = by_idx[idx] or {}
      by_idx[idx][key] = val
    end
  end
  for _, d in pairs(by_idx) do
    if d.ip and d.name then
      local n = (d.name:gsub("[^%w%-%_%.]", "")):sub(1, 40)
      local cur = names[d.ip]
      if not cur or #n > #cur or (#n == #cur and n < cur) then
        names[d.ip] = n
      end
    end
  end
  return names
end

local function networks()
  local nets = {}
  local f = io.open("/etc/homenet/wired-networks", "r")
  if f then
    for l in f:lines() do
      local name, dev, label = l:match("^([%w_]+)%s+([%w%._%-]+)%s+(%S+)")
      if name then
        nets[#nets + 1] = { name = name, dev = dev, label = label }
      end
    end
    f:close()
  end
  return nets
end

-- Counter sets: name -> { addr -> bytes }
local function counters()
  local sets = {}
  local p = io.popen("nft list table inet homenet_wired 2>/dev/null")
  if not p then
    return sets
  end
  local txt = p:read("*a")
  p:close()
  for name, body in txt:gmatch("set ([%w_]+) {(.-)\n\t}") do
    local s = {}
    for addr, bytes in body:gmatch("([%x%.:]+) counter packets %d+ bytes (%d+)") do
      s[addr] = bytes
    end
    sets[name] = s
  end
  return sets
end

local function scrape()
  local info = metric("homenet_wired_device_info", "gauge")
  local rx = metric("homenet_wired_receive_bytes_total", "counter")
  local tx = metric("homenet_wired_transmit_bytes_total", "counter")
  local sets = counters()
  local dns = dns_names()

  for _, n in ipairs(networks()) do
    -- addr -> mac (every state that still has a MAC), mac -> IPv4 (online only)
    local macof, v4of = {}, {}
    for _, fam in ipairs({ "-4", "-6" }) do
      for _, l in ipairs(lines("ip " .. fam .. " neigh show dev " .. n.dev)) do
        local addr, mac, state = l:match("^(%S+) lladdr (%S+).-(%u+)%s*$")
        if addr then
          mac = mac:lower()
          macof[addr] = mac
          if fam == "-4" and ONLINE[state] and not v4of[mac] then
            v4of[mac] = addr
          end
        end
      end
    end
    for mac, ip in pairs(v4of) do
      info({ mac = mac, ip = ip, network = n.label, dns = dns[ip] or "" }, 1)
    end
    for _, dir in ipairs({ { "rx", rx }, { "tx", tx } }) do
      for _, fam in ipairs({ "4", "6" }) do
        for addr, bytes in pairs(sets[dir[1] .. fam .. "_" .. n.name] or {}) do
          local mac = macof[addr]
          if mac then
            dir[2]({ mac = mac, addr = addr, network = n.label }, bytes)
          end
        end
      end
    end
  end
end

return { scrape = scrape }
