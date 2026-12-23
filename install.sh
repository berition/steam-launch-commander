#!/usr/bin/env bash
set -euo pipefail

# Steam Launch Commander installer
# Checks for Millennium first; if missing, stops with a warning and makes no changes.

plugin_id="dev.berition.steam-launch-commander"
dry_run=0
uninstall=0
plugin_file=""

usage() {
  cat <<'EOF'
Usage: ./install.sh [OPTIONS]

Options:
  -n, --dry-run         Show what would be changed without touching any files
  --plugin <path.star>  Path to the packaged Millennium .star plugin file
  --uninstall           Remove the wrapper, panel, and plugin, and strip any leftover
                        wrapper entries from Steam's localconfig.vdf files
  -h, --help            Show this help message
EOF
}

while (( $# )); do
  case "$1" in
    -n|--dry-run) dry_run=1; shift ;;
    --uninstall) uninstall=1; shift ;;
    --plugin)
      (( $# >= 2 )) || { printf 'error: --plugin requires a path\n' >&2; exit 1; }
      plugin_file="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) printf 'error: unknown option: %s\n' "$1" >&2; usage >&2; exit 1 ;;
  esac
done

script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
bin_src="$script_dir/bin/steam-launch-commander"
panel_src="$script_dir/panel/slc_panel.py"
if [[ -z $plugin_file ]]; then
  plugin_file="$script_dir/plugin/artifacts/${plugin_id}.star"
fi

xdg_config="${XDG_CONFIG_HOME:-$HOME/.config}"
xdg_data="${XDG_DATA_HOME:-$HOME/.local/share}"
xdg_state="${XDG_STATE_HOME:-$HOME/.local/state}"
bin_dir="${SLC_BIN_DIR:-$HOME/.local/bin}"
data_dir="${SLC_DATA_DIR:-$xdg_data/steam-launch-commander}"
millennium_config="${SLC_MILLENNIUM_CONFIG:-$xdg_config/millennium/config.json}"

detect_millennium_plugins_dir() {
  if [[ -n ${SLC_MILLENNIUM_PLUGINS_DIR:-} ]]; then
    printf '%s' "$SLC_MILLENNIUM_PLUGINS_DIR"
    return 0
  fi
  local d
  for d in "$xdg_data/millennium/plugins" "$HOME/.steam/steam/plugins" "$HOME/.local/share/Steam/plugins"; do
    if [[ -d $d ]]; then
      printf '%s' "$d"
      return 0
    fi
  done
  printf '%s' "$xdg_data/millennium/plugins"
}

detect_steam_roots() {
  if [[ -n ${SLC_STEAM_ROOT:-} ]]; then
    printf '%s\n' "$SLC_STEAM_ROOT"
    return 0
  fi
  local d
  for d in "$HOME/.local/share/Steam" "$HOME/.steam/steam"; do
    [[ -d $d ]] && printf '%s\n' "$d"
  done
}

millennium_plugins_dir="$(detect_millennium_plugins_dir)"
bin_dest="$bin_dir/steam-launch-commander"
panel_dest="$data_dir/slc_panel.py"
plugin_dest="$millennium_plugins_dir/${plugin_id}.star"
hook_state_file="$xdg_state/steam-launch-commander/active-hooks.json"

run_uninstall() {
  command -v python3 > /dev/null || { printf 'error: python3 is required for --uninstall\n' >&2; exit 1; }

  local vdf_files=()
  local root vdf
  while IFS= read -r root; do
    [[ -n $root && -d "$root/userdata" ]] || continue
    for vdf in "$root"/userdata/*/config/localconfig.vdf; do
      [[ -f $vdf ]] && vdf_files+=("$vdf")
    done
  done < <(detect_steam_roots)

  if (( dry_run )); then
    [[ -f $bin_dest ]] && printf '[dry-run] remove wrapper: %s\n' "$bin_dest"
    [[ -f $panel_dest ]] && printf '[dry-run] remove panel:   %s\n' "$panel_dest"
    [[ -f $plugin_dest ]] && printf '[dry-run] remove plugin:  %s\n' "$plugin_dest"
    [[ -f $millennium_config ]] && printf '[dry-run] disable plugin: %s in %s\n' "$plugin_id" "$millennium_config"
    [[ -f $hook_state_file ]] && printf '[dry-run] remove state:   %s\n' "$hook_state_file"
    for vdf in "${vdf_files[@]}"; do
      printf '[dry-run] strip leftover wrapper entries from: %s\n' "$vdf"
    done
    exit 0
  fi

  rm -f "$bin_dest" "$panel_dest" "$plugin_dest" "$hook_state_file"

  if [[ -f $millennium_config ]]; then
    python3 - "$millennium_config" "$plugin_id" <<'PY'
import json, os, sys

cfg_path = sys.argv[1]
remove_ids = set(sys.argv[2:])
with open(cfg_path, "r", encoding="utf-8") as fh:
    raw = fh.read().strip()
if not raw:
    raise SystemExit(0)
data = json.loads(raw)
plugins = data.get("plugins")
if isinstance(plugins, dict) and isinstance(plugins.get("enabledPlugins"), list):
    before = plugins["enabledPlugins"]
    after = [p for p in before if p not in remove_ids]
    if after != before:
        plugins["enabledPlugins"] = after
        tmp_path = f"{cfg_path}.tmp.{os.getpid()}"
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=2)
            fh.write("\n")
        os.replace(tmp_path, cfg_path)
PY
  fi

  local cleaned_total=0
  if (( ${#vdf_files[@]} > 0 )); then
    cleaned_total="$(python3 - "${vdf_files[@]}" <<'PY'
import os, re, sys

LINE_RE = re.compile(r'^(\s*"LaunchOptions"\s*")((?:\\.|[^"\\])*)("\s*)$')
WRAP_WITH_CMD = re.compile(
    r"""(?:\\"[^"]*steam-launch-commander\\"|'[^']*steam-launch-commander'|\S*steam-launch-commander)\s+(?=%command%)"""
)
WRAP_BARE = re.compile(
    r"""(?:^|\s)(?:\\"[^"]*steam-launch-commander\\"|'[^']*steam-launch-commander'|\S*steam-launch-commander)(?=\s|$)"""
)

def strip_wrapper(val: str) -> str:
    if "steam-launch-commander" not in val:
        return val
    s = WRAP_WITH_CMD.sub(" ", val)
    s = WRAP_BARE.sub(" ", s)
    s = re.sub(r'\s+', ' ', s).strip()
    if s == "%command%":
        return ""
    if s.startswith("%command% "):
        return s[len("%command% "):].strip()
    return s

total = 0
for vdf_path in sys.argv[1:]:
    with open(vdf_path, "r", encoding="utf-8", errors="surrogateescape") as fh:
        lines = fh.readlines()
    changed = 0
    out = []
    for line in lines:
        nl = "\n" if line.endswith("\n") else ""
        body = line[:-1] if nl else line
        m = LINE_RE.match(body)
        if m and "steam-launch-commander" in m.group(2):
            cleaned = strip_wrapper(m.group(2))
            if cleaned != m.group(2):
                body = f"{m.group(1)}{cleaned}{m.group(3)}"
                changed += 1
        out.append(body + nl)
    if changed:
        tmp_path = f"{vdf_path}.tmp.{os.getpid()}"
        with open(tmp_path, "w", encoding="utf-8", errors="surrogateescape") as fh:
            fh.writelines(out)
        os.replace(tmp_path, vdf_path)
        total += changed

print(total)
PY
)"
  fi

  printf 'uninstalled Steam Launch Commander (plugin %s disabled and removed)\n' "$plugin_id"
  printf 'stripped leftover wrapper from %s Steam LaunchOptions entry/entries\n' "$cleaned_total"
  printf 'note: Per-game settings in %s/steam-commander were left intact.\n' "$xdg_config"
  exit 0
}

if (( uninstall )); then
  run_uninstall
fi

millennium_installed() {
  [[ -f $millennium_config ]] && return 0
  [[ -d $millennium_plugins_dir ]] && return 0
  return 1
}

# 1. Check for Millennium first — never leave a half-installed setup.
if ! millennium_installed; then
  cat >&2 <<EOF
warning: Millennium is required to install Steam Launch Commander.
Looked for:
  - config:  $millennium_config
  - plugins: $millennium_plugins_dir
Install Millennium first, then re-run this installer. No files were changed.
EOF
  exit 1
fi

# 2. Verify all source files and Millennium config JSON before touching disk.
[[ -f $bin_src ]] || { printf 'error: missing wrapper binary: %s\n' "$bin_src" >&2; exit 1; }
[[ -f $panel_src ]] || { printf 'error: missing settings panel: %s\n' "$panel_src" >&2; exit 1; }
[[ -f $plugin_file ]] || { printf 'error: missing plugin package: %s\n' "$plugin_file" >&2; exit 1; }
command -v python3 > /dev/null || { printf 'error: python3 is required to update Millennium config.json\n' >&2; exit 1; }

if [[ -f $millennium_config ]]; then
  if ! python3 - "$millennium_config" <<'PY'
import json, sys
with open(sys.argv[1], "r", encoding="utf-8") as fh:
    raw = fh.read().strip()
    if raw:
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise SystemExit(1)
        plugins = data.get("plugins")
        if plugins is not None and not isinstance(plugins, dict):
            raise SystemExit(1)
        if isinstance(plugins, dict):
            enabled = plugins.get("enabledPlugins")
            if enabled is not None and not isinstance(enabled, list):
                raise SystemExit(1)
PY
  then
    printf 'error: invalid Millennium config JSON in %s; no files were changed\n' "$millennium_config" >&2
    exit 1
  fi
fi

if (( dry_run )); then
  printf '[dry-run] install wrapper: %s -> %s\n' "$bin_src" "$bin_dest"
  printf '[dry-run] install panel:   %s -> %s\n' "$panel_src" "$panel_dest"
  printf '[dry-run] install plugin:  %s -> %s\n' "$plugin_file" "$plugin_dest"
  printf '[dry-run] enable plugin:   %s in %s (plugins.enabledPlugins)\n' "$plugin_id" "$millennium_config"
  exit 0
fi

mkdir -p "$bin_dir" "$data_dir" "$millennium_plugins_dir" "$(dirname "$millennium_config")"

install -m 755 "$bin_src" "$bin_dest"
install -m 644 "$panel_src" "$panel_dest"
install -m 644 "$plugin_file" "$plugin_dest"

python3 - "$millennium_config" "$plugin_id" <<'PY'
import json, os, sys

cfg_path, plugin_id = sys.argv[1], sys.argv[2]
data = {}
if os.path.isfile(cfg_path):
    with open(cfg_path, "r", encoding="utf-8") as fh:
        raw = fh.read().strip()
        if raw:
            data = json.loads(raw)

plugins = data.setdefault("plugins", {})
enabled = plugins.setdefault("enabledPlugins", [])
if plugin_id not in enabled:
    enabled.append(plugin_id)

tmp_path = f"{cfg_path}.tmp.{os.getpid()}"
with open(tmp_path, "w", encoding="utf-8") as fh:
    json.dump(data, fh, indent=2)
    fh.write("\n")
os.replace(tmp_path, cfg_path)
PY

printf 'installed wrapper: %s\n' "$bin_dest"
printf 'installed panel:   %s\n' "$panel_dest"
printf 'installed plugin:  %s\n' "$plugin_dest"
printf 'enabled plugin:    %s in %s\n' "$plugin_id" "$millennium_config"
printf '\nnote: Enable only one of this plugin or Global Launch Options, not both.\n'
