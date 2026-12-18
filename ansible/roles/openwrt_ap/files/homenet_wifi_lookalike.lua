-- Managed by Ansible (roles/openwrt_ap) - local changes are overwritten.
-- Fake-network check for prometheus-node-exporter-lua (alerts on the Mac mini).
-- From the hourly scan (/usr/bin/homenet-airscan -> /tmp/homenet-airscan.txt):
--   homenet_wifi_lookalike_signal_dbm{network, bssid, band, match}
--       a network heard with one of our names (match="exact") or a name that
--       differs only in case, spaces or punctuation (match="similar").
--       network = which of ours it copies (admin, guest); the name itself is
--       not exported. Our own APs show up here too: Prometheus removes every
--       BSSID in homenet_wifi_own_bssid (from all APs) before alerting.
--   homenet_wifi_own_bssid{bssid}               this AP's own radios
--   homenet_wifi_airscan_timestamp_seconds      when the last scan finished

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

local function squash(s)
  return (s:lower():gsub("[^%w]", ""))
end

local function scrape()
  -- Our SSIDs (access-point interfaces) -> network name
  local ours, by_sec = {}, {}
  for _, l in ipairs(lines("uci -q show wireless")) do
    local sec, key, val = l:match("^wireless%.([%w_]+)%.(%w+)='(.*)'$")
    if sec then
      by_sec[sec] = by_sec[sec] or {}
      by_sec[sec][key] = val
    end
  end
  for _, w in pairs(by_sec) do
    if w.mode == "ap" and w.ssid and w.network then
      ours[w.ssid] = w.network
    end
  end

  local own = metric("homenet_wifi_own_bssid", "gauge")
  for _, l in ipairs(lines("iw dev")) do
    local mac = l:match("^%s+addr (%x%x:%x%x:%x%x:%x%x:%x%x:%x%x)")
    if mac then
      own({ bssid = mac:lower() }, 1)
    end
  end

  local f = io.open("/tmp/homenet-airscan.txt", "r")
  if not f then
    return
  end
  local seen = metric("homenet_wifi_lookalike_signal_dbm", "gauge")
  local found = {}
  local bss, freq, sig
  local function check(ssid)
    if not bss or not ssid or ssid == "" then
      return
    end
    for name, net in pairs(ours) do
      local match = (ssid == name) and "exact" or ((squash(ssid) == squash(name)) and "similar" or nil)
      if match then
        local band = (freq and freq < 3000) and "2.4" or "5"
        local key = bss .. match
        if not found[key] or (sig and sig > found[key].sig) then
          found[key] = { network = net, bssid = bss, band = band, match = match, sig = sig or -100 }
        end
      end
    end
  end
  for l in f:lines() do
    local b = l:match("^BSS (%x%x:%x%x:%x%x:%x%x:%x%x:%x%x)")
    if b then
      bss, freq, sig = b:lower(), nil, nil
    else
      local fq = l:match("^%s+freq: (%d+)")
      if fq then freq = tonumber(fq) end
      local s = l:match("^%s+signal: (%-?[%d%.]+) dBm")
      if s then sig = tonumber(s) end
      local ssid = l:match("^%s+SSID: (.*)$")
      if ssid then check(ssid) end
    end
  end
  f:close()
  for _, v in pairs(found) do
    seen({ network = v.network, bssid = v.bssid, band = v.band, match = v.match }, v.sig)
  end
  local p = io.popen("date -r /tmp/homenet-airscan.txt +%s 2>/dev/null")
  local ts = p and tonumber(p:read("*l") or "") or nil
  if p then p:close() end
  if ts then
    metric("homenet_wifi_airscan_timestamp_seconds", "gauge")({}, ts)
  end
end

return { scrape = scrape }
