local logger     = require("logger")
local millennium = require("millennium")
local fs         = require("fs")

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

---@ffi
--- Return the absolute path to steam-launch-commander and whether it exists.
---@return { path: string, exists: boolean }
function get_wrapper_info()
    local path, exists = resolve_wrapper()
    return { path = path, exists = exists }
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
