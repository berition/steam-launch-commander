# Steam Launch Commander

**Fix a game's launch settings without digging through Steam.**

Every game's launch options live in a plain file, and every launch is logged, including exactly what ran and how it ended. When a game won't start, you, a friend helping out, or any helper tool on your PC can see what went wrong with one short command and fix it with another. You don't need to click through Steam's properties windows, guess at launch strings, or reinstall anything.

- See what's set: `steam-launch-commander status "My Game"`
- See what happened last time: `steam-launch-commander log`
- Preview a fix before launching: `steam-launch-commander dry-run "My Game"`
- Change or undo a setting: `steam-launch-commander set "My Game" prefix --clear`

Because the commands are short and the output is predictable, troubleshooting is quick whether it's done by hand or handed off to a script or assistant.

## Under the hood

Standalone Steam launch wrapper, CLI, optional local settings panel, and an unlisted Millennium plugin for managing per-game launch environments on Linux.

## What's included

- **Launch wrapper & CLI** (`bin/steam-launch-commander`): wraps Steam game launches, reads plain per-game config files under `~/.config/steam-commander/`, logs the last launch, and provides short, scriptable commands to inspect or update settings.
- **Unlisted Millennium plugin** (`plugin/`, packaged as a `.star` release file): applies `/full/path/to/steam-launch-commander %command%` when a game launches without requiring Steam to be closed, and restores the game's original Steam launch options afterward. It invokes the wrapper by full path because Steam's `PATH` may not include `~/.local/bin`.
- **Optional settings panel** (`panel/slc_panel.py`): local web UI (`steam-launch-commander panel`) that lists installed Steam games by name, exposes the global default and per-title toggles, edits per-game options, and handles single-file import/export.

## Requirements

- Linux with Bash, `tar`, and Python 3
- [Millennium](https://steambrew.app/) installed for Steam (required by the installer for the global launch hook)

## Installation

```bash
# Preview every file and config change without touching disk
./install.sh --dry-run

# Install the wrapper, panel, and Millennium plugin, and enable the plugin
./install.sh
```

The installer checks for Millennium first. If Millennium is missing, it stops with a warning and makes no changes so you are never left with a half-installed setup.

To install a `.star` package downloaded from GitHub Releases:

```bash
./install.sh --plugin /path/to/dev.berition.steam-launch-commander.star
```

By default, the installer places:
- Wrapper & CLI at `~/.local/bin/steam-launch-commander`
- Settings panel at `~/.local/share/steam-launch-commander/slc_panel.py`
- Millennium plugin at `~/.local/share/millennium/plugins/dev.berition.steam-launch-commander.star` (or your detected Steam/Millennium plugins folder) and adds `dev.berition.steam-launch-commander` to `plugins.enabledPlugins` in `~/.config/millennium/config.json`

### Uninstalling and cleanup

```bash
# Preview what will be removed and cleaned
./install.sh --uninstall --dry-run

# Remove the wrapper, panel, and plugin, disable it in Millennium, and strip any
# leftover wrapper entries from Steam's localconfig.vdf files (run with Steam closed)
./install.sh --uninstall
```

Uninstalling leaves your per-game settings under `~/.config/steam-commander/` intact. You can also strip any leftover wrapper from installed games while Steam is running via the **Clean up launch options** button in the plugin's Millennium settings view.

## How a game launches

1. When Steam starts a game launch (`RegisterForGameActionStart` for `LaunchApp`), the Millennium plugin saves the game's original launch options and temporarily applies `/home/<user>/.local/bin/steam-launch-commander %command%` via `SetAppLaunchOptions` / `SetShortcutLaunchOptions`, preserving any existing Steam launch options and skipping games that already invoke `steam-launch-commander`.
2. As soon as the launch finishes, spawns the game process, fails, or is cancelled (`RegisterForGameActionEnd`, `RegisterForGameActionShowError`, `RegisterForGameActionTaskChange`, `RegisterForAppLifetimeNotifications`, or a 60-second safety timeout), the plugin restores the game's original Steam launch options.
3. If the plugin is disabled or unloaded mid-launch (`onDismount`), it immediately restores every active game's original launch options. Pre-launch originals are also backed up to `~/.local/state/steam-launch-commander/active-hooks.json` while a launch is in progress and restored automatically on the next Steam start if Steam crashed mid-launch.
4. During the launch, `steam-launch-commander` checks global settings (`~/.config/steam-commander/settings`) and the game's config file (`~/.config/steam-commander/<appid>`).
5. If the game is disabled, or if it has no config file, the wrapper runs Steam's original command untouched.
6. Otherwise, it applies `vars=(...)`, `prefix=(...)`, `custom`, and `args=(...)` and records the result in the last-launch log.

Existing per-game files under `~/.config/steam-commander/<appid>` continue to work with no conversion.

## Global default and per-title exceptions

Settings live in plain files under `~/.config/steam-commander/` (not in Millennium's plugin config):

- **`enable_all=true` (default):** Steam Launch Commander is enabled for every game. Toggling a game off adds its app ID to `exceptions=(...)`, making the list a **blacklist**.
- **`enable_all=false`:** Steam Launch Commander is disabled by default. Toggling a game on adds its app ID to `exceptions=(...)`, making the list a **whitelist**.

## File layout and config format

### Global settings: `~/.config/steam-commander/settings`

```bash
# Steam Launch Commander global settings
enable_all=true
exceptions=(526870 1091500)
```

### Per-game settings: `~/.config/steam-commander/<appid>`

Each per-game file is a plain bash file defining any combination of:

```bash
# Satisfactory
vars=(PROTON_ENABLE_WAYLAND=1 MANGOHUD=1)
prefix=(gamemoderun mangohud)
args=(--skip-launcher -dx12)
custom=('gamescope' '-W' '2560' '-H' '1440' '--' '%command%')
```

- `vars=(...)`: environment variables passed via `env`
- `prefix=(...)`: wrapper commands run in front of the game
- `args=(...)`: extra arguments appended after the game command
- `custom`: optional custom command template (string or array); `%command%` marks where the game command goes

### Logs

- **Last launch:** `~/.local/state/steam-launch-commander/last-launch.log` — timestamp, app ID, enabled state, config file path, applied settings, original Steam command, final command, and exit code.
- **Launch history:** `~/.local/state/steam-commander.log` — rolling 500-line log of launches.

## CLI reference

All `<game>` arguments accept either an installed game's name or its numeric Steam app ID.

```bash
# Global overview
steam-launch-commander status

# Inspect one game (app ID, enabled state, config file, and exact command)
steam-launch-commander status "Satisfactory"
steam-launch-commander status 526870 -- /path/to/reaper SteamLaunch AppId=526870 -- game.exe

# Preview the exact command without launching
steam-launch-commander dry-run "Satisfactory"

# Read the last launch log (settings applied, final command, exit status)
steam-launch-commander log

# List installed Steam games by name with on/off state
steam-launch-commander list

# Switch global default between blacklist (on) and whitelist (off)
steam-launch-commander set enable-all on
steam-launch-commander set enable-all off

# Flip a single game on or off
steam-launch-commander set "Satisfactory" enabled off
steam-launch-commander set "Satisfactory" enabled on

# Edit per-game settings without hand-editing files
steam-launch-commander set "Satisfactory" vars PROTON_ENABLE_WAYLAND=1
steam-launch-commander set "Satisfactory" prefix gamemoderun mangohud
steam-launch-commander set "Satisfactory" args -- --skip-launcher
steam-launch-commander set "Satisfactory" custom 'gamescope -f -- %command%'

# Clear a single key
steam-launch-commander set "Satisfactory" prefix --clear
steam-launch-commander set "Satisfactory" custom --clear

# Back up and restore all settings as one file
steam-launch-commander export my-settings.tar
steam-launch-commander import my-settings.tar

# Start the optional local settings panel (default port 8765)
steam-launch-commander panel
```

### JSON output

Add `--json` to `status`, `list`, `log`, or `dry-run` to print one JSON object, which is useful for scripts:

```bash
steam-launch-commander list --json
steam-launch-commander dry-run "Satisfactory" --json -- /path/to/game --fullscreen
```

Put `--json` before `-- <command>`. Everything after that separator is passed to the game command. Without `--json`, the commands keep their usual text output.

If a command fails with `--json`, it prints an error to standard output and exits with the same non-zero status as `code`:

```json
{"error": "unknown game: Missing Game", "code": 1}
```

App IDs are strings. Commands and settings are arrays of their individual arguments, without shell quoting. Times are local timestamps as recorded in the log.

**`status --json`**

- `enable_all` (boolean): the global default.
- `exceptions` (array of strings): app IDs that differ from the global default.
- `installed_games` (integer): number of installed games.
- `config_dir` (string): settings directory.
- `last_launch` (string or null): time of the last launch, or `null` if there is none.

```json
{"enable_all": true, "exceptions": ["1091500"], "installed_games": 2, "config_dir": "/home/user/.config/steam-commander", "last_launch": null}
```

**`status <game> --json`**

`appid` (string), `name` (string, or `null` if unknown), `enabled` (boolean), `config_path` (string), `config_present` (boolean), and `command` (array of strings).

```json
{"appid": "526870", "name": "Satisfactory", "enabled": true, "config_path": "/home/user/.config/steam-commander/526870", "config_present": true, "command": ["mangohud", "%command%"]}
```

**`list --json`**

`enable_all` (boolean) and `games` (array), sorted by name. Each game has `appid` (string), `name` (string), and `enabled` (boolean). The array is empty if no games are installed.

```json
{"enable_all": true, "games": [{"appid": "526870", "name": "Satisfactory", "enabled": true}]}
```

**`log --json`**

`last_launch` is `null` if no launch has been recorded. Otherwise it is an object containing:

- `time` (string): when the launch started.
- `appid` (string or null): the game, or `null` if no app ID was detected.
- `enabled` (boolean): whether the wrapper was enabled for that launch.
- `already_wrapped` (boolean): whether another instance of the wrapper was already active.
- `config_path` (string or null): the per-game settings file.
- `config_present` (boolean): whether that file existed.
- `applied` (boolean): whether the per-game settings were applied.
- `vars`, `prefix`, `args`, `custom`, `steam_command`, `command` (arrays of strings): saved settings, the original command, and the command that ran.
- `exit_code` (integer): the exit status of the command.

`last-launch --json` is an alias and returns the same object.

```json
{"last_launch": {"time": "2026-01-02 03:04:05", "appid": "526870", "enabled": true, "already_wrapped": false, "config_path": "/home/user/.config/steam-commander/526870", "config_present": true, "applied": true, "vars": [], "prefix": ["mangohud"], "args": [], "custom": [], "steam_command": ["game"], "command": ["mangohud", "game"], "exit_code": 0}}
```

**`dry-run <game> --json`**

`appid` (string), `enabled` (boolean), `applied` (boolean, whether per-game settings apply), and `command` (array of strings). Nothing is launched.

```json
{"appid": "526870", "enabled": true, "applied": true, "command": ["mangohud", "%command%"]}
```

## Fixing a broken game

If a game fails to start or behaves unexpectedly after changing launch options:

1. **Check the last launch log** to see what actually ran and its exit code:
   ```bash
   steam-launch-commander log
   ```
2. **Inspect the game's current config and resolved command:**
   ```bash
   steam-launch-commander status "My Game"
   ```
3. **Clear the setting that broke it** and preview the result with `dry-run`:
   ```bash
   steam-launch-commander set "My Game" prefix --clear
   steam-launch-commander set "My Game" custom --clear
   steam-launch-commander dry-run "My Game"
   ```
4. **Or bypass the wrapper for that title** while keeping your config file intact:
   ```bash
   steam-launch-commander set "My Game" enabled off
   ```

## Optional settings panel

Run `steam-launch-commander panel` (or `steam-launch-commander panel 9000`) and open `http://127.0.0.1:8765/` in a browser. The panel listens on localhost and validates the `Host` and `Origin` headers so external pages cannot mutate settings or import files. It:

- Shows the global **Enable for all** switch
- Lists installed Steam games by name (not app ID) with per-title toggles
- Opens a game's options when you click its title (enabled toggle and custom command, with live command preview)
- Exports and imports all settings as a single `.tar` file

## Planned

- Future game settings toggles

## Known incompatibilities

- **Other global launch wrappers:** if another plugin also adds a launch wrapper to every game, enable only one of them. If both apply, a game could receive the wrapper twice.

## License

MIT — see [LICENSE](LICENSE).
