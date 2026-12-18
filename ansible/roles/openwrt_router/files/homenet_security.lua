-- Managed by Ansible (roles/openwrt_router) - local changes are overwritten.
-- Security signals for prometheus-node-exporter-lua (alerts on the Mac mini).
-- Networks come from /etc/homenet/security-networks ("<kind> <name> <device> <label>"):
--   watch  homenet_security_device_info{mac, ip, network, net, name}  1 per device the
--          router hears on that network now (neighbour table; ip = IPv4 if
--          any). Prometheus alerts on a MAC it hasn't seen there for 30 days.
--   trip   homenet_security_blocked_packets_total{network, target, addr, name}
--          new connections the firewall refuses (nftables table
--          homenet_security): target = "router" (the router's own ports
--          beyond DHCP/DNS/NTP/ping) or "network" (another network inside).
-- `network` is the label from the config file (for people; it may be renamed),
-- `net` the network's own name (stable, what the 30-day memory is keyed on);
-- `name` is the router's name for
-- the device (fixed DNS names, then DHCP leases), "" if it has none.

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

local function networks()
  local nets = {}
  local f = io.open("/etc/homenet/security-networks", "r")
  if f then
    for l in f:lines() do
      local kind, name, dev, label = l:match("^(%a+)%s+([%w_]+)%s+([%w%._%-]+)%s+(%S+)")
      if kind then
        nets[#nets + 1] = { kind = kind, name = name, dev = dev, label = label }
      end
    end
    f:close()
  end
  return nets
end

-- Names: address or MAC -> name, from the router's fixed DNS names (longest
-- wins, so the Mac mini is "mac-mini", not "grafana") and the DHCP leases.
local function clean(n)
  return (n:gsub("[^%w%-%_%.]", "")):sub(1, 40)
end

local function names()
  local byaddr, bymac, by_idx = {}, {}, {}
  for _, l in ipairs(lines("uci -q show dhcp")) do
    local idx, key, val = l:match("^dhcp%.@domain%[(%d+)%]%.(%w+)='(.*)'$")
    if idx then
      by_idx[idx] = by_idx[idx] or {}
      by_idx[idx][key] = val
    end
  end
  for _, d in pairs(by_idx) do
    if d.ip and d.name then
      local n, cur = clean(d.name), byaddr[d.ip]
      if not cur or #n > #cur or (#n == #cur and n < cur) then
        byaddr[d.ip] = n
      end
    end
  end
  local f = io.open("/tmp/dhcp.leases", "r")
  if f then
    for l in f:lines() do
      local mac, ip, host = l:match("^%d+ (%S+) (%S+) (%S+)")
      if mac and host ~= "*" then
        bymac[mac:lower()] = bymac[mac:lower()] or clean(host)
        byaddr[ip] = byaddr[ip] or clean(host)
      end
    end
    f:close()
  end
  return byaddr, bymac
end

-- Counter sets of the tripwire table: name -> { addr -> packets }
local function counters()
  local sets = {}
  local p = io.popen("nft list table inet homenet_security 2>/dev/null")
  if not p then
    return sets
  end
  local txt = p:read("*a")
  p:close()
  for name, body in txt:gmatch("set ([%w_]+) {(.-)\n\t}") do
    local s = {}
    for addr, packets in body:gmatch("([%x%.:]+) counter packets (%d+)") do
      s[addr] = packets
    end
    sets[name] = s
  end
  return sets
end

local function scrape()
  local info = metric("homenet_security_device_info", "gauge")
  local blocked = metric("homenet_security_blocked_packets_total", "counter")
  local sets = counters()
  local byaddr, bymac = names()

  for _, n in ipairs(networks()) do
    if n.kind == "watch" then
      local v4of, seen = {}, {}
      for _, fam in ipairs({ "-4", "-6" }) do
        for _, l in ipairs(lines("ip " .. fam .. " neigh show dev " .. n.dev)) do
          local addr, mac = l:match("^(%S+) lladdr (%x%x:%x%x:%x%x:%x%x:%x%x:%x%x)")
          if addr then
            mac = mac:lower()
            seen[mac] = true
            if fam == "-4" and not v4of[mac] then
              v4of[mac] = addr
            end
          end
        end
      end
      for mac in pairs(seen) do
        local ip = v4of[mac] or ""
        info({ mac = mac, ip = ip, network = n.label, net = n.name, name = byaddr[ip] or bymac[mac] or "" }, 1)
      end
    elseif n.kind == "trip" then
      for _, t in ipairs({ { "in", "router" }, { "fwd", "network" } }) do
        for _, fam in ipairs({ "4", "6" }) do
          for addr, packets in pairs(sets[t[1] .. fam .. "_" .. n.name] or {}) do
            blocked({ network = n.label, target = t[2], addr = addr, name = byaddr[addr] or "" }, packets)
          end
        end
      end
    end
  end
end

return { scrape = scrape }
