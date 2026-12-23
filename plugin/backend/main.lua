local logger     = require("logger")
local millennium = require("millennium")
local fs         = require("fs")
-- Millennium's Lua backend registers lua-cjson under the name "json"; "cjson" is not
-- provided (requiring it aborts plugin startup). Accept "cjson" only as a fallback,
-- and if neither module loads, use the built-in codec below so the plugin still starts.
local json
do
    local ok, mod = pcall(require, "json")
    if not ok or type(mod) ~= "table" then
        ok, mod = pcall(require, "cjson")
    end
    if ok and type(mod) == "table" and type(mod.encode) == "function" and type(mod.decode) == "function" then
        json = mod
    end
end

-- Minimal JSON codec for the crash-backup file, used only when no JSON module is available.
local fallback_json = {}

local function json_escape(str)
    return (str:gsub('[%c"\\]', function(c)
        if c == '"' then return '\\"' end
        if c == '\\' then return '\\\\' end
        if c == '\n' then return '\\n' end
        if c == '\r' then return '\\r' end
        if c == '\t' then return '\\t' end
        if c == '\b' then return '\\b' end
        if c == '\f' then return '\\f' end
        return string.format('\\u%04x', string.byte(c))
    end))
end

local function encode_value(value)
    local t = type(value)
    if t == "string" then
        return '"' .. json_escape(value) .. '"'
    elseif t == "number" then
        if value ~= value or value == math.huge or value == -math.huge then
            error("cannot encode non-finite number")
        end
        if math.type and math.type(value) == "integer" then
            return string.format("%d", value)
        end
        return string.format("%.17g", value)
    elseif t == "boolean" then
        return tostring(value)
    elseif t == "nil" then
        return "null"
    elseif t == "table" then
        local n = #value
        local count = 0
        for _ in pairs(value) do count = count + 1 end
        local parts = {}
        if n > 0 and n == count then
            for i = 1, n do parts[i] = encode_value(value[i]) end
            return "[" .. table.concat(parts, ",") .. "]"
        end
        for k, v in pairs(value) do
            parts[#parts + 1] = '"' .. json_escape(tostring(k)) .. '":' .. encode_value(v)
        end
        table.sort(parts)
        return "{" .. table.concat(parts, ",") .. "}"
    end
    error("cannot encode value of type " .. t)
end

function fallback_json.encode(value)
    return encode_value(value)
end

local escapes = { ['"'] = '"', ['\\'] = '\\', ['/'] = '/', b = '\b', f = '\f', n = '\n', r = '\r', t = '\t' }

local function utf8_char(cp)
    if cp < 0x80 then
        return string.char(cp)
    elseif cp < 0x800 then
        return string.char(0xC0 + math.floor(cp / 64), 0x80 + cp % 64)
    elseif cp < 0x10000 then
        return string.char(0xE0 + math.floor(cp / 4096), 0x80 + math.floor(cp / 64) % 64, 0x80 + cp % 64)
    end
    return string.char(0xF0 + math.floor(cp / 262144), 0x80 + math.floor(cp / 4096) % 64, 0x80 + math.floor(cp / 64) % 64, 0x80 + cp % 64)
end

local function decode_string(s, i)
    -- s:sub(i, i) is the opening quote
    local out, j = {}, i + 1
    while true do
        local c = s:sub(j, j)
        if c == "" then error("unterminated string") end
        if c == '"' then return table.concat(out), j + 1 end
        if c == "\\" then
            local e = s:sub(j + 1, j + 1)
            if e == "u" then
                local hex = s:sub(j + 2, j + 5)
                if not hex:match("^%x%x%x%x$") then error("bad \\u escape") end
                local cp = tonumber(hex, 16)
                j = j + 6
                if cp >= 0xD800 and cp <= 0xDBFF and s:sub(j, j + 1) == "\\u" then
                    local hex2 = s:sub(j + 2, j + 5)
                    local lo = hex2:match("^%x%x%x%x$") and tonumber(hex2, 16) or nil
                    if lo and lo >= 0xDC00 and lo <= 0xDFFF then
                        cp = 0x10000 + (cp - 0xD800) * 1024 + (lo - 0xDC00)
                        j = j + 6
                    end
                end
                out[#out + 1] = utf8_char(cp)
            elseif escapes[e] then
                out[#out + 1] = escapes[e]
                j = j + 2
            else
                error("bad escape")
            end
        else
            out[#out + 1] = c
            j = j + 1
        end
    end
end

local decode_value

local function skip_ws(s, i)
    local _, j = s:find("^[ \t\r\n]*", i)
    return (j or i - 1) + 1
end

local function decode_table(s, i, is_array)
    local result = {}
    i = skip_ws(s, i + 1)
    local close = is_array and "]" or "}"
    if s:sub(i, i) == close then return result, i + 1 end
    local index = 1
    while true do
        local key
        if is_array then
            key = index
            index = index + 1
        else
            if s:sub(i, i) ~= '"' then error("expected object key") end
            key, i = decode_string(s, i)
            i = skip_ws(s, i)
            if s:sub(i, i) ~= ":" then error("expected ':'") end
            i = skip_ws(s, i + 1)
        end
        result[key], i = decode_value(s, i)
        i = skip_ws(s, i)
        local c = s:sub(i, i)
        if c == close then return result, i + 1 end
        if c ~= "," then error("expected ',' or closing bracket") end
        i = skip_ws(s, i + 1)
    end
end

decode_value = function(s, i)
    local c = s:sub(i, i)
    if c == '"' then return decode_string(s, i) end
    if c == "{" then return decode_table(s, i, false) end
    if c == "[" then return decode_table(s, i, true) end
    if s:sub(i, i + 3) == "true" then return true, i + 4 end
    if s:sub(i, i + 4) == "false" then return false, i + 5 end
    if s:sub(i, i + 3) == "null" then return nil, i + 4 end
    local num = s:match("^%-?%d+%.?%d*[eE]?[%+%-]?%d*", i)
    if num and num ~= "" and num ~= "-" then
        local n = tonumber(num)
        if n then
            if math.tointeger then n = math.tointeger(n) or n end
            return n, i + #num
        end
    end
    error("unexpected character at position " .. i)
end

function fallback_json.decode(str)
    if type(str) ~= "string" then error("expected string") end
    local i = skip_ws(str, 1)
    local value, j = decode_value(str, i)
    j = skip_ws(str, j)
    if j <= #str then error("trailing data") end
    return value
end

if not json then
    json = fallback_json
end

local function resolve_wrapper()
    local candidates = {}
    local env_bin = os.getenv("SLC_BIN")
    if env_bin and env_bin ~= "" then
        table.insert(candidates, env_bin)
    end
    local home = os.getenv("HOME")
    if home and home ~= "" then
        table.insert(candidates, home .. "/.local/bin/steam-launch-commander")
    end
    table.insert(candidates, "/usr/local/bin/steam-launch-commander")
    table.insert(candidates, "/usr/bin/steam-launch-commander")

    for _, path in ipairs(candidates) do
        if fs.exists(path) then
            return path, true
        end
    end

    local fallback = (home and home ~= "")
        and (home .. "/.local/bin/steam-launch-commander")
        or "/usr/local/bin/steam-launch-commander"
    return fallback, false
end

local function hook_state_path()
    local state_home = os.getenv("XDG_STATE_HOME")
    if not state_home or state_home == "" then
        local home = os.getenv("HOME") or "/tmp"
        state_home = home .. "/.local/state"
    end
    return state_home .. "/steam-launch-commander/active-hooks.json"
end

local function read_backups()
    local path = hook_state_path()
    if not fs.exists(path) then
        return {}
    end
    local fh = io.open(path, "r")
    if not fh then
        return {}
    end
    local raw = fh:read("*a")
    fh:close()
    if not raw or raw == "" then
        return {}
    end
    local ok, decoded = pcall(json.decode, raw)
    if not ok or type(decoded) ~= "table" then
        return {}
    end
    return decoded
end

local function write_backups(backups)
    local path = hook_state_path()
    local has_entries = next(backups) ~= nil
    if not has_entries then
        if fs.exists(path) then
            pcall(fs.remove, path)
        end
        return true
    end
    local parent = fs.parent_path(path)
    if parent and parent ~= "" and not fs.exists(parent) then
        pcall(fs.create_directories, parent)
    end
    local tmp = path .. ".tmp"
    local fh = io.open(tmp, "w")
    if not fh then
        logger:warn("Failed to open hook backup state file: " .. tmp)
        return false
    end
    local ok, encoded = pcall(json.encode, backups)
    if not ok then
        fh:close()
        pcall(fs.remove, tmp)
        return false
    end
    fh:write(encoded)
    fh:close()
    pcall(fs.rename, tmp, path, false)
    return true
end

---@ffi
--- Return the absolute path to steam-launch-commander and whether it exists.
---@return { path: string, exists: boolean }
function get_wrapper_info()
    local path, exists = resolve_wrapper()
    return { path = path, exists = exists }
end

---@ffi
--- Persist an app's original launch options before wrapping for a launch.
---@param app_id integer
---@param original_options string
---@param is_shortcut boolean
---@return boolean
function save_hook_backup(app_id, original_options, is_shortcut)
    local key = tostring(app_id)
    local backups = read_backups()
    if backups[key] == nil then
        backups[key] = {
            app_id = app_id,
            original_options = original_options or "",
            is_shortcut = is_shortcut == true,
        }
        return write_backups(backups)
    end
    return true
end

---@ffi
--- Remove an app's crash-recovery backup after its launch options are restored.
---@param app_id integer
---@return boolean
function clear_hook_backup(app_id)
    local key = tostring(app_id)
    local backups = read_backups()
    if backups[key] ~= nil then
        backups[key] = nil
        return write_backups(backups)
    end
    return true
end

---@ffi
--- Return any persisted backups left over from a prior interrupted Steam session.
---@return table
function list_hook_backups()
    local backups = read_backups()
    local list = {}
    for _, entry in pairs(backups) do
        if type(entry) == "table" and entry.app_id ~= nil then
            table.insert(list, {
                app_id = entry.app_id,
                original_options = entry.original_options or "",
                is_shortcut = entry.is_shortcut == true,
            })
        end
    end
    return list
end

local function on_load()
    local path, exists = resolve_wrapper()
    if exists then
        logger:info("Steam Launch Commander wrapper: " .. path)
    else
        logger:warn("Steam Launch Commander wrapper not found at " .. path .. "; launch options will not be modified until installed.")
    end
    millennium.ready()
end

local function on_unload()
    logger:info("Steam Launch Commander plugin unloaded")
end

return {
    on_load = on_load,
    on_unload = on_unload,
}
