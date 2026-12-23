#!/usr/bin/env bash
set -euo pipefail

# Steam Launch Commander installer
# Checks for Millennium first; if missing, stops with a warning and makes no changes.

plugin_id="dev.psyberition.steam-launch-commander"
dry_run=0
plugin_file=""

usage() {
  cat <<'EOF'
Usage: ./install.sh [OPTIONS]

Options:
  -n, --dry-run         Show what would be installed without changing any files
  --plugin <path.star>  Path to the packaged Millennium .star plugin file
  -h, --help            Show this help message
EOF
}

while (( $# )); do
  case "$1" in
    -n|--dry-run) dry_run=1; shift ;;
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

millennium_plugins_dir="$(detect_millennium_plugins_dir)"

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

bin_dest="$bin_dir/steam-launch-commander"
panel_dest="$data_dir/slc_panel.py"
plugin_dest="$millennium_plugins_dir/${plugin_id}.star"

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
