-- Managed by Ansible (roles/openwrt_router, also installed on the APs).
-- Failed SSH logins for prometheus-node-exporter-lua (alerts on the Mac mini).
--   homenet_login_failures{service="ssh"}  failed attempts in the last 5 minutes
-- From dropbear's lines in the system log. Logins are key-only, so a normal
-- login never fails: any count is someone (or something) trying.
-- Counted: a wrong or missing key ("Exit before auth ... (user '...'"), an
-- unknown user, a password attempt.

local WINDOW = 300
local MONTHS = { Jan = 1, Feb = 2, Mar = 3, Apr = 4, May = 5, Jun = 6,
                 Jul = 7, Aug = 8, Sep = 9, Oct = 10, Nov = 11, Dec = 12 }

local function stamp(l)
  local mon, d, h, mi, s, y = l:match("^%a+ (%a+) +(%d+) (%d+):(%d+):(%d+) (%d+)")
  if not mon or not MONTHS[mon] then
    return nil
  end
  return os.time({ year = tonumber(y), month = MONTHS[mon], day = tonumber(d),
                   hour = tonumber(h), min = tonumber(mi), sec = tonumber(s) })
end

local function failed(l)
  return l:find("Exit before auth from <[^>]*>: %(user '") ~= nil
      or l:find("Login attempt for nonexistent user", 1, true) ~= nil
      or l:find("Bad password attempt", 1, true) ~= nil
end

local function scrape()
  local n, since = 0, os.time() - WINDOW
  local p = io.popen("logread -e dropbear 2>/dev/null")
  if p then
    for l in p:lines() do
      if failed(l) then
        local t = stamp(l)
        if t and t >= since then
          n = n + 1
        end
      end
    end
    p:close()
  end
  metric("homenet_login_failures", "gauge")({ service = "ssh" }, n)
end

return { scrape = scrape }
