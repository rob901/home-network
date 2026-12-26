-- Managed by Ansible (roles/openwrt_router).
-- Admin VPN devices for prometheus-node-exporter-lua (alerts on the Mac mini):
--   homenet_vpn_peer_online{peer,from}             1 if it made contact in the last 3 min
--   homenet_vpn_peer_last_handshake_seconds{peer}  when it last made contact (0 = never)
--   homenet_vpn_peer_received_bytes_total{peer}    from the device
--   homenet_vpn_peer_sent_bytes_total{peer}        to the device
-- from = home (inside the house) / outside / none. Built only from wg's key-free
-- views; peers are named by their description in /etc/config/network, and
-- outside addresses are never exported.

local ONLINE_S = 180

local function lines(cmd)
  local out, p = {}, io.popen(cmd .. " 2>/dev/null")
  if p then
    for l in p:lines() do
      out[#out + 1] = l
    end
    p:close()
  end
  return out
end

local function scrape()
  if #lines("wg show vpn listen-port") == 0 then
    return
  end
  local wan = (lines("ifstatus wan | jsonfilter -e '@[\"ipv4-address\"][0].address'")[1] or "")
  local name, hs, ep, rx, tx = {}, {}, {}, {}, {}
  local i = 0
  while true do
    local k = lines("uci -q get network.@wireguard_vpn[" .. i .. "].public_key")[1]
    if not k or k == "" then break end
    local d = lines("uci -q get network.@wireguard_vpn[" .. i .. "].description")[1]
    name[k] = (d and d ~= "") and d or ("peer" .. i)
    i = i + 1
  end
  for _, l in ipairs(lines("wg show vpn latest-handshakes")) do
    local k, t = l:match("^(%S+)%s+(%d+)")
    if k then hs[k] = tonumber(t) end
  end
  for _, l in ipairs(lines("wg show vpn endpoints")) do
    local k, e = l:match("^(%S+)%s+(%S+)")
    if k then ep[k] = e end
  end
  for _, l in ipairs(lines("wg show vpn transfer")) do
    local k, r, s = l:match("^(%S+)%s+(%d+)%s+(%d+)")
    if k then rx[k], tx[k] = tonumber(r), tonumber(s) end
  end

  local online = metric("homenet_vpn_peer_online", "gauge")
  local last = metric("homenet_vpn_peer_last_handshake_seconds", "gauge")
  local recv = metric("homenet_vpn_peer_received_bytes_total", "counter")
  local sent = metric("homenet_vpn_peer_sent_bytes_total", "counter")
  local now = os.time()
  for k, n in pairs(name) do
    local e = ep[k] or "(none)"
    local host = e:gsub(":%d+$", "")
    local from = "outside"
    if e == "(none)" then
      from = "none"
    elseif host == wan or host:match("^10%.") or host:match("^192%.168%.")
        or host:match("^172%.1[6-9]%.") or host:match("^172%.2%d%.") or host:match("^172%.3[01]%.") then
      from = "home"
    end
    local t = hs[k] or 0
    online({ peer = n, from = from }, (t > 0 and now - t < ONLINE_S) and 1 or 0)
    last({ peer = n }, t)
    recv({ peer = n }, rx[k] or 0)
    sent({ peer = n }, tx[k] or 0)
  end
end

return { scrape = scrape }
