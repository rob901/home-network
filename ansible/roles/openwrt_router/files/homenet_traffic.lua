-- Managed by Ansible (roles/openwrt_router) - local changes are overwritten.
-- Internet traffic counters for prometheus-node-exporter-lua, from the
-- nftables table homenet_traffic (see traffic.nft).
--   homenet_security_wan_refused_packets_total            attempts from the internet, refused
--   homenet_security_wan_refused_port_packets_total{proto, port}   the busiest ports
--   homenet_security_wan_refused_source_packets_total{addr}        the busiest senders
--   homenet_security_wan_refused_sources                  different senders in the last hour
--   homenet_security_wan_let_in_packets_total{target}     got past the firewall (0 in normal use)
--   homenet_security_wan_let_in_port_packets_total{target, proto, port}
--   homenet_security_out_bytes_total{network, addr, name, dest, proto, port, dir}
--       what a device sent to (dir=up) and got from (dir=down) an internet address
--   homenet_security_out_entries{network, dir}            table fill (it has a limit)
--   homenet_security_out_ipv6_packets_total               IPv6 out: not recorded per address
-- Networks: /etc/homenet/record-networks ("<name> <label>").
local TOP_PORTS, TOP_SOURCES = 40, 20

local function clean(n)
  return (n:gsub("[^%w%-%_%.]", "")):sub(1, 40)
end

-- IPv4 -> name: the device's own reservation first (an address can have
-- several service names: grafana, ntfy, ...), then fixed DNS names (longest
-- wins), then leases.
local function names()
  local by_idx, by_host, byaddr = {}, {}, {}
  local p = io.popen("uci -q show dhcp")
  if p then
    for l in p:lines() do
      local idx, key, val = l:match("^dhcp%.@domain%[(%d+)%]%.(%w+)='(.*)'$")
      if idx then
        by_idx[idx] = by_idx[idx] or {}
        by_idx[idx][key] = val
      end
      idx, key, val = l:match("^dhcp%.@host%[(%d+)%]%.(%w+)='(.*)'$")
      if idx then
        by_host[idx] = by_host[idx] or {}
        by_host[idx][key] = val
      end
    end
    p:close()
  end
  for _, d in pairs(by_idx) do
    if d.ip and d.name then
      local n, cur = clean(d.name), byaddr[d.ip]
      if not cur or #n > #cur or (#n == #cur and n < cur) then
        byaddr[d.ip] = n
      end
    end
  end
  for _, h in pairs(by_host) do
    if h.ip and h.name then
      byaddr[h.ip] = clean(h.name)
    end
  end
  local f = io.open("/tmp/dhcp.leases", "r")
  if f then
    for l in f:lines() do
      local ip, host = l:match("^%d+ %S+ (%S+) (%S+)")
      if ip and host ~= "*" then
        byaddr[ip] = byaddr[ip] or clean(host)
      end
    end
    f:close()
  end
  return byaddr
end

local function top(list, n)
  table.sort(list, function(a, b) return a.packets > b.packets end)
  local out = {}
  for i = 1, math.min(n, #list) do
    out[i] = list[i]
  end
  return out
end

local function scrape()
  local p = io.popen("nft list table inet homenet_traffic 2>/dev/null")
  if not p then
    return
  end
  local txt = p:read("*a")
  p:close()
  if not txt:find("refused_total", 1, true) then
    return
  end

  local function total(name)
    return txt:match("counter " .. name .. " {%s*packets (%d+)") or 0
  end
  local sets = {}
  for name, body in txt:gmatch("set ([%w_]+) {(.-)\n\t}") do
    sets[name] = body
  end
  local PORT = "(%a+) %. (%d+) counter packets (%d+)"

  metric("homenet_security_wan_refused_packets_total", "counter", {}, total("refused_total"))
  local ports = {}
  for proto, port, n in (sets.refused_port or ""):gmatch(PORT) do
    ports[#ports + 1] = { proto = proto, port = port, packets = tonumber(n) }
  end
  local m = metric("homenet_security_wan_refused_port_packets_total", "counter")
  for _, e in ipairs(top(ports, TOP_PORTS)) do
    m({ proto = e.proto, port = e.port }, e.packets)
  end
  local srcs = {}
  for addr, n in (sets.refused_src or ""):gmatch("(%d+%.%d+%.%d+%.%d+) counter packets (%d+)") do
    srcs[#srcs + 1] = { addr = addr, packets = tonumber(n) }
  end
  metric("homenet_security_wan_refused_sources", "gauge", {}, #srcs)
  m = metric("homenet_security_wan_refused_source_packets_total", "counter")
  for _, e in ipairs(top(srcs, TOP_SOURCES)) do
    m({ addr = e.addr }, e.packets)
  end

  m = metric("homenet_security_wan_let_in_packets_total", "counter")
  for _, t in ipairs({ "router", "network" }) do
    m({ target = t }, total("let_in_" .. t))
  end
  m = metric("homenet_security_wan_let_in_port_packets_total", "counter")
  for _, t in ipairs({ "router", "network" }) do
    for proto, port, n in (sets["let_in_port_" .. t] or ""):gmatch(PORT) do
      m({ target = t, proto = proto, port = port }, n)
    end
  end

  metric("homenet_security_out_ipv6_packets_total", "counter", {}, total("out_ipv6"))
  local byaddr, fill = names(), {}
  m = metric("homenet_security_out_bytes_total", "counter")
  local f = io.open("/etc/homenet/record-networks", "r")
  if f then
    for l in f:lines() do
      local net, label = l:match("^([%w_]+)%s+(%S+)")
      if net then
        for _, dir in ipairs({ "up", "down" }) do
          local count = 0
          for addr, dest, proto, port, bytes in (sets[dir .. "_" .. net] or ""):gmatch(
            "([%d%.]+) %. ([%d%.]+) %. (%a+) %. (%d+) counter packets %d+ bytes (%d+)") do
            count = count + 1
            m({ network = label, addr = addr, name = byaddr[addr] or addr, dest = dest, proto = proto, port = port, dir = dir }, bytes)
          end
          fill[#fill + 1] = { { network = label, dir = dir }, count }
        end
      end
    end
    f:close()
  end
  m = metric("homenet_security_out_entries", "gauge")
  for _, e in ipairs(fill) do
    m(e[1], e[2])
  end
end

return { scrape = scrape }
