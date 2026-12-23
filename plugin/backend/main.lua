local logger     = require("logger")
local millennium = require("millennium")
local fs         = require("fs")
local cjson      = require("cjson")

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
    local ok, decoded = pcall(cjson.decode, raw)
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
    local ok, encoded = pcall(cjson.encode, backups)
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
