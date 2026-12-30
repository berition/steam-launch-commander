#!/usr/bin/env python3
"""Tests for Steam Launch Commander: wrapper/CLI, settings panel, installer, and plugin."""

from __future__ import annotations

import json
import os
import pathlib
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
CLI_BIN = REPO_ROOT / "bin" / "steam-launch-commander"
INSTALLER = REPO_ROOT / "install.sh"
PLUGIN_STAR = REPO_ROOT / "plugin" / "artifacts" / "dev.berition.steam-launch-commander.star"
STARLIGHT_BIN = pathlib.Path("/workspace/slc-tools/starlight/package/binaries/starlight-linux-x64")

sys.path.insert(0, str(REPO_ROOT / "panel"))
import slc_panel  # noqa: E402


def create_mock_steam_root(base: pathlib.Path) -> pathlib.Path:
    steamapps = base / "steam" / "steamapps"
    steamapps.mkdir(parents=True, exist_ok=True)
    games = [
        ("526870", "Satisfactory"),
        ("1091500", "Cyberpunk 2077"),
    ]
    for appid, name in games:
        (steamapps / f"appmanifest_{appid}.acf").write_text(
            f'"AppState"\n{{\n\t"appid"\t\t"{appid}"\n\t"name"\t\t"{name}"\n}}\n',
            encoding="utf-8",
        )
    return base / "steam"


class TestWrapperAndCLI(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="slc-test-cli-"))
        self.steam_root = create_mock_steam_root(self.tmp)
        self.conf_dir = self.tmp / "config" / "steam-commander"
        self.state_dir = self.tmp / "state"
        self.env = os.environ.copy()
        self.env.update(
            {
                "SLC_STEAM_ROOT": str(self.steam_root),
                "SLC_CONFIG_DIR": str(self.conf_dir),
                "XDG_STATE_HOME": str(self.state_dir),
            }
        )
        self.env.pop("STEAM_LAUNCH_COMMANDER_ACTIVE", None)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_cli(self, *args: str, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        env = self.env.copy()
        if extra_env:
            env.update(extra_env)
        return subprocess.run([str(CLI_BIN), *args], capture_output=True, text=True, env=env)

    def test_list_and_status_defaults(self) -> None:
        res = self.run_cli("list")
        self.assertEqual(res.returncode, 0, res.stderr)
        lines = res.stdout.strip().splitlines()
        self.assertEqual(lines[0], "enable_all: yes")
        self.assertEqual(lines[1], "on\t1091500\tCyberpunk 2077")
        self.assertEqual(lines[2], "on\t526870\tSatisfactory")

        st = self.run_cli("status", "Satisfactory")
        self.assertEqual(st.returncode, 0, st.stderr)
        self.assertIn("appid: 526870", st.stdout)
        self.assertIn("name: Satisfactory", st.stdout)
        self.assertIn("enabled: yes", st.stdout)
        self.assertIn("(missing)", st.stdout)

    def test_unknown_game_text_mode_exits_with_error(self) -> None:
        for command in ("status", "dry-run"):
            with self.subTest(command=command):
                res = self.run_cli(command, "Missing Game")
                self.assertEqual(res.returncode, 1)
                self.assertEqual(res.stderr, "unknown game: Missing Game\n")
                self.assertEqual(res.stdout, "")

    def test_existing_per_game_config_unchanged_and_launch_log(self) -> None:
        self.conf_dir.mkdir(parents=True, exist_ok=True)
        (self.conf_dir / "526870").write_text(
            "# Satisfactory\n"
            "vars=(SLC_TEST_VAR=hello)\n"
            "prefix=(env)\n"
            "args=(--extra-arg)\n",
            encoding="utf-8",
        )

        dry = self.run_cli("dry-run", "526870", "--", "/bin/echo", "game")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("SLC_TEST_VAR=hello", dry.stdout)
        self.assertIn("--extra-arg", dry.stdout)

        # Real launch using a tiny shell script that prints env + args and exits 7
        fake_game = self.tmp / "fake-game.sh"
        fake_game.write_text('#!/usr/bin/env bash\nprintf "VAR=%s ARGS=%s\n" "$SLC_TEST_VAR" "$*"\nexit 7\n', encoding="utf-8")
        fake_game.chmod(0o755)

        launch = self.run_cli(str(fake_game), "base-arg", extra_env={"SteamAppId": "526870"})
        self.assertEqual(launch.returncode, 7)
        self.assertEqual(launch.stdout.strip(), "VAR=hello ARGS=base-arg --extra-arg")

        log = self.run_cli("log")
        self.assertEqual(log.returncode, 0)
        self.assertIn("appid: 526870", log.stdout)
        self.assertIn("applied: yes", log.stdout)
        self.assertIn("exit: 7", log.stdout)

    def test_custom_command_with_leading_env_var(self) -> None:
        set_res = self.run_cli("set", "526870", "custom", "SLC_CUSTOM_VAR=ok %command% --custom-flag")
        self.assertEqual(set_res.returncode, 0, set_res.stderr)

        fake_game = self.tmp / "fake-custom.sh"
        fake_game.write_text('#!/usr/bin/env bash\nprintf "CVAR=%s ARGS=%s\n" "$SLC_CUSTOM_VAR" "$*"\n', encoding="utf-8")
        fake_game.chmod(0o755)

        run_res = self.run_cli(str(fake_game), "AppId=526870", extra_env={"SteamAppId": "526870"})
        self.assertEqual(run_res.returncode, 0, run_res.stderr)
        self.assertEqual(run_res.stdout.strip(), "CVAR=ok ARGS=AppId=526870 --custom-flag")

    def test_no_config_launches_untouched_and_double_wrap_guard(self) -> None:
        res = self.run_cli("/bin/echo", "plain-launch", extra_env={"SteamAppId": "1091500"})
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.stdout.strip(), "plain-launch")

        # Even with config present, STEAM_LAUNCH_COMMANDER_ACTIVE prevents double wrapping
        self.conf_dir.mkdir(parents=True, exist_ok=True)
        (self.conf_dir / "1091500").write_text("args=(--should-not-apply)\n", encoding="utf-8")
        res2 = self.run_cli(
            "/bin/echo",
            "inner",
            extra_env={"SteamAppId": "1091500", "STEAM_LAUNCH_COMMANDER_ACTIVE": "1"},
        )
        self.assertEqual(res2.returncode, 0)
        self.assertEqual(res2.stdout.strip(), "inner")

    def test_enable_all_and_exceptions_and_export_import(self) -> None:
        # Exclude Satisfactory while enable-all is on
        self.assertEqual(self.run_cli("set", "Satisfactory", "enabled", "off").returncode, 0)
        self.assertEqual(self.run_cli("set", "Satisfactory", "custom", "env A=1 %command% --fast").returncode, 0)

        st = self.run_cli("status", "526870")
        self.assertIn("enabled: no", st.stdout)

        export_tar = self.tmp / "backup.tar"
        exp = self.run_cli("export", str(export_tar))
        self.assertEqual(exp.returncode, 0, exp.stderr)
        self.assertTrue(export_tar.is_file())

        # Flip everything around, then restore via import
        self.assertEqual(self.run_cli("set", "enable-all", "off").returncode, 0)
        self.assertEqual(self.run_cli("set", "Satisfactory", "custom", "--clear").returncode, 0)
        self.assertIn("enable_all: no", self.run_cli("status").stdout)

        imp = self.run_cli("import", str(export_tar))
        self.assertEqual(imp.returncode, 0, imp.stderr)
        self.assertIn("enable_all: yes", self.run_cli("status").stdout)
        self.assertIn("enabled: no", self.run_cli("status", "526870").stdout)
        self.assertIn("A=1", (self.conf_dir / "526870").read_text(encoding="utf-8"))


class TestSettingsPanel(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="slc-test-panel-"))
        self.steam_root = create_mock_steam_root(self.tmp)
        self.conf_dir = self.tmp / "config" / "steam-commander"
        self.state_dir = self.tmp / "state"
        self.env = {
            "SLC_STEAM_ROOT": str(self.steam_root),
            "SLC_CONFIG_DIR": str(self.conf_dir),
            "XDG_STATE_HOME": str(self.state_dir),
        }
        self.server = slc_panel.create_server(
            host="127.0.0.1",
            port=0,
            cli_path=str(CLI_BIN),
            env=self.env,
        )
        self.port = self.server.server_port
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def request(
        self,
        path: str,
        method: str = "GET",
        body: bytes | None = None,
        content_type: str = "application/json",
        origin: str | None = "__default__",
        host_header: str | None = None,
    ) -> tuple[int, bytes]:
        import http.client

        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers: dict[str, str] = {}
        headers["Host"] = host_header if host_header is not None else f"127.0.0.1:{self.port}"
        if body is not None:
            headers["Content-Type"] = content_type
        if origin == "__default__":
            if method == "POST":
                headers["Origin"] = f"http://{headers['Host']}"
        elif origin is not None:
            headers["Origin"] = origin
        try:
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            return resp.status, resp.read()
        finally:
            conn.close()

    def test_panel_ui_and_api_workflow(self) -> None:
        # 1. HTML page renders game names (not app IDs) and has expected controls
        code, html_bytes = self.request("/")
        self.assertEqual(code, 200)
        html = html_bytes.decode("utf-8")
        self.assertIn("Enable for all", html)
        self.assertIn("titleBtn.textContent = g.name;", html)

        # 2. Initial state: enable_all on by default, games listed by name
        code, data = self.request("/api/state")
        self.assertEqual(code, 200)
        state = json.loads(data)
        self.assertTrue(state["enable_all"])
        self.assertEqual(state["mode"], "blacklist")
        self.assertEqual([g["name"] for g in state["games"]], ["Cyberpunk 2077", "Satisfactory"])
        self.assertTrue(all(g["enabled"] for g in state["games"]))

        # 3. Toggle one title off (flips away from global default)
        code, updated = self.request(
            "/api/games/526870",
            method="POST",
            body=json.dumps({"enabled": False}).encode("utf-8"),
        )
        self.assertEqual(code, 200)
        self.assertFalse(json.loads(updated)["enabled"])

        state2 = json.loads(self.request("/api/state")[1])
        sat = next(g for g in state2["games"] if g["appid"] == "526870")
        self.assertFalse(sat["enabled"])
        self.assertTrue(sat["is_exception"])

        # 4. Open game options and set custom command + re-enable
        code, updated2 = self.request(
            "/api/games/526870",
            method="POST",
            body=json.dumps({"enabled": True, "custom": "gamemoderun %command% --skip-launcher"}).encode("utf-8"),
        )
        self.assertEqual(code, 200)
        info = json.loads(updated2)
        self.assertTrue(info["enabled"])
        self.assertEqual(info["custom"], "gamemoderun %command% --skip-launcher")
        self.assertIn("gamemoderun", info["command"])
        self.assertIn("--skip-launcher", info["command"])

        # 5. Export settings as one file, change global toggle, then import back
        code, tar_bytes = self.request("/api/export")
        self.assertEqual(code, 200)
        self.assertGreater(len(tar_bytes), 0)

        code, off_state = self.request(
            "/api/enable-all",
            method="POST",
            body=json.dumps({"enabled": False}).encode("utf-8"),
        )
        self.assertEqual(code, 200)
        self.assertFalse(json.loads(off_state)["enable_all"])
        self.assertEqual(json.loads(off_state)["mode"], "whitelist")

        code, imp_res = self.request(
            "/api/import",
            method="POST",
            body=tar_bytes,
            content_type="application/x-tar",
        )
        self.assertEqual(code, 200)
        imp_json = json.loads(imp_res)
        self.assertTrue(imp_json["imported"])
        self.assertTrue(imp_json["state"]["enable_all"])

    def test_panel_rejects_foreign_origin_and_host_and_accepts_panel_requests(self) -> None:
        # Prepare a valid export archive to test /api/import rejection too
        code, tar_bytes = self.request("/api/export")
        self.assertEqual(code, 200)

        # Foreign Origin on POST endpoints -> 403 and no state mutation
        for foreign_origin in [
            "https://evil.example",
            "http://evil.example",
            f"http://127.0.0.1:{self.port + 1}",
            "null",
            f"https://127.0.0.1:{self.port}",
        ]:
            code, _ = self.request(
                "/api/enable-all",
                method="POST",
                body=json.dumps({"enabled": False}).encode("utf-8"),
                origin=foreign_origin,
            )
            self.assertEqual(code, 403, f"expected 403 for Origin={foreign_origin}")

        # Missing Origin on POST -> 403
        code, _ = self.request(
            "/api/games/526870",
            method="POST",
            body=json.dumps({"enabled": False}).encode("utf-8"),
            origin=None,
        )
        self.assertEqual(code, 403)

        # Foreign Origin on /api/import -> 403
        code, _ = self.request(
            "/api/import",
            method="POST",
            body=tar_bytes,
            content_type="application/x-tar",
            origin="https://evil.example",
        )
        self.assertEqual(code, 403)

        # Foreign Host on POST and GET -> 403
        code, _ = self.request(
            "/api/enable-all",
            method="POST",
            body=json.dumps({"enabled": False}).encode("utf-8"),
            host_header=f"evil.example:{self.port}",
            origin=f"http://evil.example:{self.port}",
        )
        self.assertEqual(code, 403)

        code, _ = self.request(
            "/api/state",
            method="GET",
            host_header=f"evil.example:{self.port}",
        )
        self.assertEqual(code, 403)

        # Mismatched Host vs Origin (localhost vs 127.0.0.1) -> 403
        code, _ = self.request(
            "/api/enable-all",
            method="POST",
            body=json.dumps({"enabled": False}).encode("utf-8"),
            host_header=f"127.0.0.1:{self.port}",
            origin=f"http://localhost:{self.port}",
        )
        self.assertEqual(code, 403)

        # Confirm state was never mutated by any rejected request
        state = json.loads(self.request("/api/state")[1])
        self.assertTrue(state["enable_all"])

        # Accepted panel requests with matching localhost Host and Origin -> 200
        code, body = self.request(
            "/api/enable-all",
            method="POST",
            body=json.dumps({"enabled": False}).encode("utf-8"),
            host_header=f"localhost:{self.port}",
            origin=f"http://localhost:{self.port}",
        )
        self.assertEqual(code, 200)
        self.assertFalse(json.loads(body)["enable_all"])


class TestInstaller(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="slc-test-install-"))
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.xdg_config = self.home / ".config"
        self.xdg_data = self.home / ".local" / "share"
        self.bin_dir = self.home / ".local" / "bin"
        self.data_dir = self.xdg_data / "steam-launch-commander"
        self.env = os.environ.copy()
        self.env.update(
            {
                "HOME": str(self.home),
                "XDG_CONFIG_HOME": str(self.xdg_config),
                "XDG_DATA_HOME": str(self.xdg_data),
                "SLC_BIN_DIR": str(self.bin_dir),
                "SLC_DATA_DIR": str(self.data_dir),
            }
        )
        self.env.pop("SLC_MILLENNIUM_CONFIG", None)
        self.env.pop("SLC_MILLENNIUM_PLUGINS_DIR", None)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_installer(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([str(INSTALLER), *args], capture_output=True, text=True, env=self.env)

    def _setup_millennium(self, config_body: str = '{"plugins": {"enabledPlugins": ["other.plugin"]}}\n') -> tuple[pathlib.Path, pathlib.Path]:
        cfg = self.xdg_config / "millennium" / "config.json"
        plugins_dir = self.xdg_data / "millennium" / "plugins"
        cfg.parent.mkdir(parents=True, exist_ok=True)
        plugins_dir.mkdir(parents=True, exist_ok=True)
        cfg.write_text(config_body, encoding="utf-8")
        return cfg, plugins_dir

    def test_millennium_missing_warns_and_leaves_no_files(self) -> None:
        res = self.run_installer()
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("Millennium is required", res.stderr)
        self.assertFalse(self.bin_dir.exists())
        self.assertFalse(self.data_dir.exists())
        self.assertFalse((self.xdg_data / "millennium").exists())

    def test_dry_run_makes_no_changes(self) -> None:
        cfg, plugins_dir = self._setup_millennium()
        before = cfg.read_text(encoding="utf-8")

        res = self.run_installer("--dry-run")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("[dry-run] install wrapper:", res.stdout)
        self.assertIn("[dry-run] install plugin:", res.stdout)
        self.assertIn("[dry-run] enable plugin:", res.stdout)
        self.assertFalse(self.bin_dir.exists())
        self.assertFalse(self.data_dir.exists())
        self.assertEqual(list(plugins_dir.iterdir()), [])
        self.assertEqual(cfg.read_text(encoding="utf-8"), before)

    def test_install_when_millennium_present_and_idempotent(self) -> None:
        cfg, plugins_dir = self._setup_millennium()

        res = self.run_installer()
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue((self.bin_dir / "steam-launch-commander").is_file())
        self.assertTrue(os.access(self.bin_dir / "steam-launch-commander", os.X_OK))
        self.assertTrue((self.data_dir / "slc_panel.py").is_file())
        self.assertTrue((plugins_dir / "dev.berition.steam-launch-commander.star").is_file())

        parsed = json.loads(cfg.read_text(encoding="utf-8"))
        self.assertEqual(
            parsed["plugins"]["enabledPlugins"],
            ["other.plugin", "dev.berition.steam-launch-commander"],
        )

        # Re-running does not duplicate plugin id
        res2 = self.run_installer()
        self.assertEqual(res2.returncode, 0, res2.stderr)
        parsed2 = json.loads(cfg.read_text(encoding="utf-8"))
        self.assertEqual(
            parsed2["plugins"]["enabledPlugins"],
            ["other.plugin", "dev.berition.steam-launch-commander"],
        )

    def test_malformed_millennium_config_leaves_no_half_install(self) -> None:
        self._setup_millennium(config_body="{not valid json")
        res = self.run_installer()
        self.assertNotEqual(res.returncode, 0)
        self.assertFalse(self.bin_dir.exists())
        self.assertFalse(self.data_dir.exists())

    def test_uninstall_removes_files_disables_plugin_and_strips_vdf(self) -> None:
        cfg, plugins_dir = self._setup_millennium()
        steam_root = self.tmp / "steam"
        vdf_dir = steam_root / "userdata" / "12345" / "config"
        vdf_dir.mkdir(parents=True, exist_ok=True)
        vdf = vdf_dir / "localconfig.vdf"
        vdf.write_text(
            '"UserLocalConfigStore"\n'
            '{\n'
            '\t"526870"\n'
            '\t{\n'
            '\t\t"LaunchOptions"\t\t"/home/user/.local/bin/steam-launch-commander %command% -dx12"\n'
            '\t}\n'
            '\t"1091500"\n'
            '\t{\n'
            '\t\t"LaunchOptions"\t\t"/home/user/.local/bin/steam-launch-commander %command%"\n'
            '\t}\n'
            '\t"999"\n'
            '\t{\n'
            '\t\t"LaunchOptions"\t\t"MANGOHUD=1 %command%"\n'
            '\t}\n'
            '}\n',
            encoding="utf-8",
        )
        self.env["SLC_STEAM_ROOT"] = str(steam_root)

        res = self.run_installer()
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertTrue((plugins_dir / "dev.berition.steam-launch-commander.star").is_file())

        dry = self.run_installer("--uninstall", "--dry-run")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("[dry-run] strip leftover wrapper entries", dry.stdout)
        self.assertTrue((plugins_dir / "dev.berition.steam-launch-commander.star").is_file())

        un = self.run_installer("--uninstall")
        self.assertEqual(un.returncode, 0, un.stderr)
        self.assertFalse((self.bin_dir / "steam-launch-commander").exists())
        self.assertFalse((self.data_dir / "slc_panel.py").exists())
        self.assertFalse((plugins_dir / "dev.berition.steam-launch-commander.star").exists())

        parsed = json.loads(cfg.read_text(encoding="utf-8"))
        self.assertEqual(parsed["plugins"]["enabledPlugins"], ["other.plugin"])

        cleaned_vdf = vdf.read_text(encoding="utf-8")
        self.assertNotIn("steam-launch-commander", cleaned_vdf)
        self.assertIn('"LaunchOptions"\t\t"-dx12"', cleaned_vdf)
        self.assertIn('"LaunchOptions"\t\t""', cleaned_vdf)
        self.assertIn('"LaunchOptions"\t\t"MANGOHUD=1 %command%"', cleaned_vdf)


class TestMillenniumPlugin(unittest.TestCase):
    def test_star_package_exists_and_inspects(self) -> None:
        self.assertTrue(PLUGIN_STAR.is_file(), f"missing {PLUGIN_STAR}")
        if STARLIGHT_BIN.is_file():
            res = subprocess.run(
                [str(STARLIGHT_BIN), "inspect", str(PLUGIN_STAR)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("dev.berition.steam-launch-commander", res.stdout)
            self.assertIn("backend/main.lua", res.stdout)
            self.assertIn("bundle.js", res.stdout)

    def test_launch_options_builder_logic(self) -> None:
        if not shutil.which("node"):
            self.skipTest("node not available")
        script = f"""
import assert from 'node:assert/strict';
import {{ buildWrappedLaunchOptions }} from '{(REPO_ROOT / "plugin" / "frontend" / "launch_options.ts").as_uri()}';

const bin = '/home/user/.local/bin/steam-launch-commander';
assert.equal(buildWrappedLaunchOptions('', bin), bin + ' %command%');
assert.equal(buildWrappedLaunchOptions('--windowed -novid', bin), bin + ' %command% --windowed -novid');
assert.equal(buildWrappedLaunchOptions('MANGOHUD=1 %command% --dx12', bin), 'MANGOHUD=1 ' + bin + ' %command% --dx12');
assert.equal(buildWrappedLaunchOptions(bin + ' %command%', bin), bin + ' %command%');
assert.equal(buildWrappedLaunchOptions('steam-launch-commander %command%', bin), 'steam-launch-commander %command%');
assert.equal(buildWrappedLaunchOptions('', '/home/my user/bin/steam-launch-commander'), '"/home/my user/bin/steam-launch-commander" %command%');
console.log('NODE_OK');
"""
        res = subprocess.run(["node", "--experimental-strip-types", "--input-type=module", "-e", script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("NODE_OK", res.stdout)

    def test_launch_hook_wrap_and_restore_lifecycle(self) -> None:
        if not shutil.which("node"):
            self.skipTest("node not available")
        script = f"""
import assert from 'node:assert/strict';
import {{
  LaunchHookController,
  stripWrappedLaunchOptions,
}} from '{(REPO_ROOT / "plugin" / "frontend" / "launch_options.ts").as_uri()}';

const bin = '/home/user/.local/bin/steam-launch-commander';

// stripWrappedLaunchOptions cases
assert.equal(stripWrappedLaunchOptions(bin + ' %command%', bin), '');
assert.equal(stripWrappedLaunchOptions(bin + ' %command% --windowed -novid', bin), '--windowed -novid');
assert.equal(stripWrappedLaunchOptions('MANGOHUD=1 ' + bin + ' %command% --dx12', bin), 'MANGOHUD=1 %command% --dx12');
assert.equal(stripWrappedLaunchOptions('"/home/my user/bin/steam-launch-commander" %command% -dx12', '/home/my user/bin/steam-launch-commander'), '-dx12');
assert.equal(stripWrappedLaunchOptions('-novid', bin), '-novid');

// Controller lifecycle
const stored = new Map([[526870, '-dx12'], [1091500, ''], [777, bin + ' %command% --manual']]);
const backups = new Map();
const ctrl = new LaunchHookController({{
  wrapperPath: bin,
  getCachedLaunchOptions: (id) => stored.has(id) ? stored.get(id) : null,
  requestAppDetails: () => () => {{}},
  isShortcut: () => false,
  setLaunchOptions: (id, opts) => {{ stored.set(id, opts); }},
  saveBackup: (id, opts, sc) => {{ backups.set(id, {{ app_id: id, original_options: opts, is_shortcut: sc }}); }},
  clearBackup: (id) => {{ backups.delete(id); }},
  listBackups: async () => Array.from(backups.values()),
  setTimeoutFn: () => 1,
  clearTimeoutFn: () => {{}},
}});

// 1. Wrap on launch start, restore on GameActionEnd
ctrl.onGameActionStart(10, 526870, 'LaunchApp');
assert.equal(stored.get(526870), bin + ' %command% -dx12');
assert.equal(backups.has(526870), true);
ctrl.onGameActionEnd(10);
assert.equal(stored.get(526870), '-dx12');
assert.equal(backups.has(526870), false);

// 2. Restore on launch failure (ShowError)
ctrl.onGameActionStart(11, 1091500, 'LaunchApp');
assert.equal(stored.get(1091500), bin + ' %command%');
ctrl.onGameActionShowError(11);
assert.equal(stored.get(1091500), '');
assert.equal(backups.has(1091500), false);

// 3. Restore on Failed/Cancelled task change
ctrl.onGameActionStart(12, 526870, 'LaunchApp');
assert.equal(stored.get(526870), bin + ' %command% -dx12');
ctrl.onGameActionTaskChange(12, 'Cancelled');
assert.equal(stored.get(526870), '-dx12');

// 4. Restore on onDismount (restoreAllActive)
ctrl.onGameActionStart(13, 526870, 'LaunchApp');
assert.equal(stored.get(526870), bin + ' %command% -dx12');
assert.equal(ctrl.restoreAllActive(), 1);
assert.equal(stored.get(526870), '-dx12');

// 5. Double-wrap guard leaves manual wrapper untouched and does not strip it
ctrl.onGameActionStart(14, 777, 'LaunchApp');
assert.equal(stored.get(777), bin + ' %command% --manual');
ctrl.onGameActionEnd(14);
assert.equal(stored.get(777), bin + ' %command% --manual');

// 6. Crash recovery restores persisted backups on startup
stored.set(526870, bin + ' %command% -dx12');
backups.set(526870, {{ app_id: 526870, original_options: '-dx12', is_shortcut: false }});
const recovered = await ctrl.restoreCrashBackups();
assert.equal(recovered, 1);
assert.equal(stored.get(526870), '-dx12');
assert.equal(backups.size, 0);

// 7. Manual cleanup strips any leftover wrapper
stored.set(526870, bin + ' %command% -dx12');
const cleaned = ctrl.cleanupGames([{{ appId: 526870, launchOptions: stored.get(526870) }}]);
assert.equal(cleaned, 1);
assert.equal(stored.get(526870), '-dx12');

console.log('HOOK_OK');
"""
        res = subprocess.run(["node", "--experimental-strip-types", "--input-type=module", "-e", script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("HOOK_OK", res.stdout)

    def test_crash_recovery_treats_empty_object_backups_as_none(self) -> None:
        """Millennium serializes an empty Lua table as {}, which the frontend receives as-is."""
        if not shutil.which("node"):
            self.skipTest("node not available")
        script = f"""
import assert from 'node:assert/strict';
import {{ LaunchHookController }} from '{(REPO_ROOT / "plugin" / "frontend" / "launch_options.ts").as_uri()}';

const bin = '/home/user/.local/bin/steam-launch-commander';
const stored = new Map([[526870, bin + ' %command% -dx12'], [1091500, bin + ' %command%']]);
const cleared = [];
let listResult = {{}};
const ctrl = new LaunchHookController({{
  wrapperPath: bin,
  getCachedLaunchOptions: (id) => stored.has(id) ? stored.get(id) : null,
  requestAppDetails: () => () => {{}},
  isShortcut: () => false,
  setLaunchOptions: (id, opts) => {{ stored.set(id, opts); }},
  saveBackup: () => {{}},
  clearBackup: (id) => {{ cleared.push(id); }},
  listBackups: async () => listResult,
  setTimeoutFn: () => 1,
  clearTimeoutFn: () => {{}},
}});

// Empty JSON object (no crash-backup file): treated as no backups, no throw.
assert.equal(await ctrl.restoreCrashBackups(), 0);
assert.equal(stored.get(526870), bin + ' %command% -dx12');
assert.deepEqual(cleared, []);

// Other non-array results are also treated as no backups.
for (const value of [null, undefined, 'x', 42]) {{
  listResult = value;
  assert.equal(await ctrl.restoreCrashBackups(), 0);
}}

// An empty array is fine too.
listResult = [];
assert.equal(await ctrl.restoreCrashBackups(), 0);

// A real array still restores.
listResult = [
  {{ app_id: 526870, original_options: '-dx12', is_shortcut: false }},
  {{ app_id: 1091500, original_options: '', is_shortcut: true }},
];
assert.equal(await ctrl.restoreCrashBackups(), 2);
assert.equal(stored.get(526870), '-dx12');
assert.equal(stored.get(1091500), '');
assert.deepEqual(cleared, [526870, 1091500]);

console.log('EMPTY_OBJECT_OK');
"""
        res = subprocess.run(["node", "--experimental-strip-types", "--input-type=module", "-e", script], capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("EMPTY_OBJECT_OK", res.stdout)

    def test_plugin_entry_returns_icon_for_settings_panel(self) -> None:
        source = (REPO_ROOT / "plugin" / "frontend" / "index.tsx").read_text(encoding="utf-8")
        self.assertRegex(source, r"\bicon:\s*null,")
        packed = extract_star_files(PLUGIN_STAR).get("bundle.js", b"").decode("utf-8")
        self.assertRegex(packed, r"\bicon:\s*null\b", "packaged .star frontend is stale; rebuild it with starlight")
        self.assertIn("Array.isArray(backups)", packed, "packaged .star frontend is stale; rebuild it with starlight")


MILLENNIUM_BACKEND_HARNESS = r"""-- Loads a plugin backend with a stub of Millennium's Lua runtime.
-- args: <backend.lua> <mode: json|cjson|none> <state_dir>
-- Millennium registers lua-cjson as "json"; requiring "cjson" fails there.
local backend, mode, state_dir = arg[1], arg[2], arg[3]

local real_require = require
local provided = { logger = true, millennium = true, fs = true, utils = true, http = true, regex = true, datetime = true }
if mode == "json" then provided.json = true end
if mode == "cjson" then provided.cjson = true end

local logs = {}
local modules = {
    logger = setmetatable({}, { __index = function(_, level)
        return function(_, msg) logs[#logs + 1] = level .. ": " .. tostring(msg) end
    end }),
    millennium = { ready = function() logs[#logs + 1] = "ready" return true end },
    fs = {
        exists = function(p) local f = io.open(p, "rb") if f then f:close() return true end return os.rename(p, p) == true end,
        remove = function(p) return os.remove(p) end,
        parent_path = function(p) return (p:match("^(.*)/[^/]*$")) or "" end,
        create_directories = function(p) return os.execute("mkdir -p '" .. p .. "'") end,
        rename = function(a, b) return os.rename(a, b) end,
    },
}

-- Stand-in for lua-cjson: Python's json via a subprocess, so the test does not
-- depend on the backend's own fallback codec.
local function shell_quote(s) return "'" .. s:gsub("'", "'\\''") .. "'" end
local py_json = {}
local function run_py(code, input)
    local inp = os.tmpname()
    local f = assert(io.open(inp, "wb")); f:write(input); f:close()
    local p = assert(io.popen("python3 -c " .. shell_quote(code) .. " < " .. shell_quote(inp)))
    local out = p:read("*a")
    local ok = p:close()
    os.remove(inp)
    if not ok then error("python json failed") end
    return out
end
function py_json.encode(v)
    -- serialize Lua value to a Python literal via JSON-ish transport: use fallback? no.
    -- Convert Lua tables to JSON using a simple encoder implemented here.
    return py_json._encode(v)
end
function py_json.decode(s)
    -- Ask Python to validate and re-emit canonical JSON, then parse with the
    -- backend-independent parser below.
    local canon = run_py("import json,sys; json.dump(json.load(sys.stdin), sys.stdout, ensure_ascii=False)", s)
    return py_json._decode(canon)
end

-- Independent codec for the stub module (kept separate from backend code).
local function enc(v)
    local t = type(v)
    if t == "string" then
        return '"' .. v:gsub('[%c"\\]', function(c)
            local map = { ['"'] = '\\"', ['\\'] = '\\\\', ['\n'] = '\\n', ['\r'] = '\\r', ['\t'] = '\\t' }
            return map[c] or string.format("\\u%04x", c:byte())
        end) .. '"'
    elseif t == "number" then
        if math.type and math.type(v) == "integer" then return string.format("%d", v) end
        if v == math.floor(v) and math.abs(v) < 2^53 then return string.format("%d", v) end
        return tostring(v)
    elseif t == "boolean" then return tostring(v)
    elseif t == "nil" then return "null"
    elseif t == "table" then
        local n, count = #v, 0
        for _ in pairs(v) do count = count + 1 end
        local parts = {}
        if n > 0 and n == count then
            for i = 1, n do parts[i] = enc(v[i]) end
            return "[" .. table.concat(parts, ",") .. "]"
        end
        for k, val in pairs(v) do parts[#parts + 1] = enc(tostring(k)) .. ":" .. enc(val) end
        return "{" .. table.concat(parts, ",") .. "}"
    end
    error("cannot encode " .. t)
end
py_json._encode = enc

local function make_decoder()
    local src, pos
    local parse
    local function ws() pos = src:find("[^ \t\r\n]", pos) or (#src + 1) end
    local function str()
        pos = pos + 1
        local out = {}
        while true do
            local c = src:sub(pos, pos)
            if c == '"' then pos = pos + 1 return table.concat(out) end
            if c == "\\" then
                local e = src:sub(pos + 1, pos + 1)
                local map = { ['"'] = '"', ['\\'] = '\\', ['/'] = '/', n = '\n', r = '\r', t = '\t', b = '\b', f = '\f' }
                if e == "u" then
                    local cp = tonumber(src:sub(pos + 2, pos + 5), 16)
                    pos = pos + 6
                    if cp >= 0xD800 and cp <= 0xDBFF and src:sub(pos, pos + 1) == "\\u" then
                        local lo = tonumber(src:sub(pos + 2, pos + 5), 16)
                        if lo and lo >= 0xDC00 and lo <= 0xDFFF then cp = 0x10000 + (cp - 0xD800) * 1024 + (lo - 0xDC00); pos = pos + 6 end
                    end
                    if cp < 0x80 then out[#out + 1] = string.char(cp)
                    elseif cp < 0x800 then out[#out + 1] = string.char(0xC0 + math.floor(cp / 64), 0x80 + cp % 64)
                    elseif cp < 0x10000 then out[#out + 1] = string.char(0xE0 + math.floor(cp / 4096), 0x80 + math.floor(cp / 64) % 64, 0x80 + cp % 64)
                    else out[#out + 1] = string.char(0xF0 + math.floor(cp / 262144), 0x80 + math.floor(cp / 4096) % 64, 0x80 + math.floor(cp / 64) % 64, 0x80 + cp % 64) end
                else
                    out[#out + 1] = assert(map[e], "bad escape")
                    pos = pos + 2
                end
            else
                out[#out + 1] = c
                pos = pos + 1
            end
        end
    end
    parse = function()
        ws()
        local c = src:sub(pos, pos)
        if c == '"' then return str() end
        if c == "{" or c == "[" then
            local is_arr = c == "["
            local close = is_arr and "]" or "}"
            local res, idx = {}, 1
            pos = pos + 1
            ws()
            if src:sub(pos, pos) == close then pos = pos + 1 return res end
            while true do
                local key
                if is_arr then key = idx idx = idx + 1 else ws() key = str() ws() assert(src:sub(pos, pos) == ":") pos = pos + 1 end
                res[key] = parse()
                ws()
                local d = src:sub(pos, pos)
                pos = pos + 1
                if d == close then return res end
                assert(d == ",", "bad json")
            end
        end
        if src:sub(pos, pos + 3) == "true" then pos = pos + 4 return true end
        if src:sub(pos, pos + 4) == "false" then pos = pos + 5 return false end
        if src:sub(pos, pos + 3) == "null" then pos = pos + 4 return nil end
        local num = src:match("^%-?%d+%.?%d*[eE]?[%+%-]?%d*", pos)
        assert(num and num ~= "", "bad json at " .. pos)
        pos = pos + #num
        local n = tonumber(num)
        return math.tointeger and (math.tointeger(n) or n) or n
    end
    return function(s) src, pos = s, 1 return parse() end
end
py_json._decode = make_decoder()

modules.json = py_json
modules.cjson = py_json

require = function(name)
    if provided[name] and modules[name] then return modules[name] end
    if provided[name] then return {} end
    if modules[name] or name == "json" or name == "cjson" then
        error("module '" .. name .. "' not found:\n\tno field package.preload['" .. name .. "']", 2)
    end
    return real_require(name)
end

local chunk, load_err = loadfile(backend)
assert(chunk, load_err)
local ok, plugin = pcall(chunk)
if not ok then
    io.stderr:write("LOAD_FAILED: " .. tostring(plugin) .. "\n")
    os.exit(1)
end
plugin.on_load()

local state_file = state_dir .. "/steam-launch-commander/active-hooks.json"
local failures = 0
local function check(cond, msg)
    if cond then print("ok: " .. msg) else failures = failures + 1 print("FAIL: " .. msg) end
end

local tricky = 'MANGOHUD=1 %command% -dx12 --name "quoted" C:\\Games\\x\nsecond\tline caf\xc3\xa9 \001'
check(save_hook_backup(526870, tricky, false) == true, "save_hook_backup returns true")
check(save_hook_backup(42, "", true) == true, "second save_hook_backup returns true")
check(save_hook_backup(526870, "overwrite-attempt", false) == true, "repeat save keeps first original")

local f = io.open(state_file, "rb")
check(f ~= nil, "active-hooks.json written")
if f then
    local raw = f:read("*a"); f:close()
    local pok, parsed = pcall(py_json._decode, raw)
    check(pok and type(parsed) == "table", "active-hooks.json is valid JSON")
    if pok and type(parsed) == "table" then
        local a = parsed["526870"]
        check(type(a) == "table" and a.original_options == tricky, "stored original options round-trip exactly")
        check(type(a) == "table" and a.app_id == 526870 and a.is_shortcut == false, "stored app_id and is_shortcut")
        local b = parsed["42"]
        check(type(b) == "table" and b.original_options == "" and b.is_shortcut == true, "shortcut backup stored")
    end
end

local list = list_hook_backups()
local by_id = {}
for _, e in ipairs(list) do by_id[e.app_id] = e end
check(#list == 2, "list_hook_backups returns both backups (got " .. #list .. ")")
check(by_id[526870] and by_id[526870].original_options == tricky and by_id[526870].is_shortcut == false, "listed backup keeps original options")
check(by_id[42] and by_id[42].is_shortcut == true, "listed shortcut flag")

check(clear_hook_backup(42) == true, "clear_hook_backup returns true")
check(#list_hook_backups() == 1, "one backup left after clear")
check(clear_hook_backup(526870) == true, "clear last backup")
check(#list_hook_backups() == 0, "no backups left")
local g = io.open(state_file, "rb")
check(g == nil, "state file removed when empty")
if g then g:close() end

-- A backup written by an earlier plugin version (lua-cjson output) must still load.
os.execute("mkdir -p '" .. state_dir .. "/steam-launch-commander'")
local legacy = io.open(state_file, "wb")
legacy:write('{"777":{"app_id":777,"original_options":"-novid \\"x\\"","is_shortcut":false}}')
legacy:close()
local legacy_list = list_hook_backups()
check(#legacy_list == 1 and legacy_list[1].app_id == 777 and legacy_list[1].original_options == '-novid "x"', "reads existing cjson-written backup file")

local ready = false
for _, l in ipairs(logs) do if l == "ready" then ready = true end end
check(ready, "millennium.ready() called")

if failures > 0 then os.exit(1) end
print("BACKEND_OK " .. mode)
"""


def _lz4_block_decompress(src: bytes) -> bytes:
    size = struct.unpack_from("<I", src, 0)[0]
    ip, end, out = 4, len(src), bytearray()
    while ip < end:
        token = src[ip]
        ip += 1
        lit = token >> 4
        if lit == 15:
            while True:
                b = src[ip]
                ip += 1
                lit += b
                if b != 255:
                    break
        out += src[ip:ip + lit]
        ip += lit
        if ip >= end:
            break
        offset = src[ip] | (src[ip + 1] << 8)
        ip += 2
        match = (token & 15) + 4
        if (token & 15) == 15:
            while True:
                b = src[ip]
                ip += 1
                match += b
                if b != 255:
                    break
        start = len(out) - offset
        for i in range(match):
            out.append(out[start + i])
    if len(out) != size:
        raise ValueError("LZ4 size mismatch")
    return bytes(out)


def extract_star_files(path: pathlib.Path) -> dict[str, bytes]:
    """Return the backend/frontend files packed in a Starlight v2 .star (xor + parity + LZ4)."""
    data = path.read_bytes()
    base = 4 + struct.unpack_from("<I", data, 0)[0]
    if data[base:base + 4] != b"STAR":
        raise ValueError("not a .star package")
    count = data[base + 6]
    table = base + 12
    files: dict[str, bytes] = {}
    for i in range(count):
        entry = table + i * 256
        section_id, flags = data[entry], data[entry + 1]
        offset, length = struct.unpack_from("<QQ", data, entry + 8)
        raw = data[base + offset:base + offset + length]
        if flags & 0x40:
            raw = bytes(((c ^ 0x4D) ^ (j % 256)) for j, c in enumerate(raw))
        chunks, pos = [], 0
        while pos < len(raw):
            end = min(pos + 64, len(raw) - 12)
            chunks.append(raw[pos:end])
            pos = end + 12
        section = b"".join(chunks)
        if flags & 0x80:
            section = _lz4_block_decompress(section)
        if section_id not in (2, 3, 4):
            continue
        n = struct.unpack_from("<I", section, 0)[0]
        p = 4
        for _ in range(n):
            name_len, data_len = struct.unpack_from("<HI", section, p)
            p += 6
            name = section[p:p + name_len].decode("utf-8")
            files[name] = section[p + name_len:p + name_len + data_len]
            p += name_len + data_len
    return files


class TestMillenniumBackendRuntime(unittest.TestCase):
    """Load the Lua backend against a stub of Millennium's runtime, which has no 'cjson' module."""

    def _run_backend(self, backend: pathlib.Path, mode: str) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as tmp:
            harness = pathlib.Path(tmp) / "harness.lua"
            harness.write_text(MILLENNIUM_BACKEND_HARNESS, encoding="utf-8")
            state = pathlib.Path(tmp) / "state"
            env = dict(os.environ, XDG_STATE_HOME=str(state), HOME=tmp)
            return subprocess.run(
                ["lua", str(harness), str(backend), mode, str(state)],
                capture_output=True,
                text=True,
                env=env,
            )

    def _check_backend(self, backend: pathlib.Path) -> None:
        for mode in ("json", "cjson", "none"):
            with self.subTest(mode=mode):
                res = self._run_backend(backend, mode)
                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
                self.assertNotIn("LOAD_FAILED", res.stderr)
                self.assertIn(f"BACKEND_OK {mode}", res.stdout)

    def test_backend_source_loads_without_cjson(self) -> None:
        if not shutil.which("lua"):
            self.skipTest("lua not available")
        self._check_backend(REPO_ROOT / "plugin" / "backend" / "main.lua")

    def test_packed_star_backend_loads_without_cjson_and_matches_source(self) -> None:
        if not shutil.which("lua"):
            self.skipTest("lua not available")
        packed = extract_star_files(PLUGIN_STAR)
        self.assertIn("backend/main.lua", packed)
        source = (REPO_ROOT / "plugin" / "backend" / "main.lua").read_bytes()
        self.assertEqual(packed["backend/main.lua"], source, "packaged .star backend is stale; rebuild it with starlight")
        with tempfile.TemporaryDirectory() as tmp:
            backend = pathlib.Path(tmp) / "main.lua"
            backend.write_bytes(packed["backend/main.lua"])
            self._check_backend(backend)


class TestJSONOutput(unittest.TestCase):
    fixture = REPO_ROOT / "tests" / "fixtures" / "text-output.json"

    def setUp(self) -> None:
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="slc-test-json-"))
        self.steam_root = create_mock_steam_root(self.tmp)
        self.conf_dir = self.tmp / "config" / "steam-commander"
        self.state_dir = self.tmp / "state"
        self.last_log = self.state_dir / "steam-launch-commander" / "last-launch.log"
        self.env = os.environ.copy()
        self.env.update({
            "HOME": str(self.tmp),
            "SLC_STEAM_ROOT": str(self.steam_root),
            "SLC_CONFIG_DIR": str(self.conf_dir),
            "XDG_STATE_HOME": str(self.state_dir),
        })
        for key in ("STEAM_LAUNCH_COMMANDER_ACTIVE", "SteamAppId", "SteamGameId"):
            self.env.pop(key, None)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_cli(self, *args: str, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        env = self.env.copy()
        if extra_env:
            env.update(extra_env)
        binary = getattr(self, "binary", CLI_BIN)
        return subprocess.run([str(binary), *args], capture_output=True, text=True, env=env)

    def configure(self) -> None:
        self.conf_dir.mkdir(parents=True, exist_ok=True)
        (self.conf_dir / "settings").write_text("enable_all=true\nexceptions=(1091500)\n", encoding="utf-8")
        (self.conf_dir / "526870").write_text(
            "# Satisfactory\nvars=(SLC_TEST_VAR=hello)\nprefix=(env)\nargs=(--extra-arg)\n",
            encoding="utf-8",
        )

    def write_log(self) -> None:
        self.last_log.parent.mkdir(parents=True, exist_ok=True)
        self.last_log.write_text(
            "time: 2026-01-02 03:04:05\n"
            "appid: 526870\n"
            "enabled: yes\n"
            f"config: {self.conf_dir / '526870'} (present)\n"
            "applied: yes\n"
            "vars: SLC_TEST_VAR=hello\n"
            "prefix: env\n"
            "args: --extra-arg\n"
            "custom: \n"
            "steam_command: /bin/echo game\n"
            "command: env SLC_TEST_VAR=hello env /bin/echo game --extra-arg\n"
            "exit: 7\n",
            encoding="utf-8",
        )

    def get_json(self, *args: str) -> dict:
        res = self.run_cli(*args)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertEqual(res.stderr, "")
        data = json.loads(res.stdout)
        self.assertIsInstance(data, dict)
        return data

    def assert_types(self, data: dict, expected: dict) -> None:
        self.assertEqual(set(data), set(expected))
        for key, typ in expected.items():
            with self.subTest(key=key):
                self.assertIs(type(data[key]), typ)

    def assert_strings(self, values: list) -> None:
        self.assertIsInstance(values, list)
        for value in values:
            self.assertIsInstance(value, str)

    def test_status_json(self) -> None:
        empty = self.get_json("status", "--json")
        self.assertEqual(empty, {
            "enable_all": True,
            "exceptions": [],
            "installed_games": 2,
            "config_dir": str(self.conf_dir),
            "last_launch": None,
        })
        self.configure()
        self.write_log()
        data = self.get_json("status", "--json")
        self.assert_types(data, {
            "enable_all": bool,
            "exceptions": list,
            "installed_games": int,
            "config_dir": str,
            "last_launch": str,
        })
        self.assertEqual(data["exceptions"], ["1091500"])
        self.assertEqual(data["last_launch"], "2026-01-02 03:04:05")

        game = self.get_json("status", "--json", "Satisfactory", "--", "/bin/echo", "two words")
        self.assert_types(game, {
            "appid": str,
            "name": str,
            "enabled": bool,
            "config_path": str,
            "config_present": bool,
            "command": list,
        })
        self.assertEqual(game, {
            "appid": "526870",
            "name": "Satisfactory",
            "enabled": True,
            "config_path": str(self.conf_dir / "526870"),
            "config_present": True,
            "command": ["env", "SLC_TEST_VAR=hello", "env", "/bin/echo", "two words", "--extra-arg"],
        })
        missing = self.get_json("status", "999", "--json")
        self.assertIsNone(missing["name"])
        self.assertIs(missing["config_present"], False)
        self.assertEqual(missing["command"], ["%command%"])

    def test_list_json(self) -> None:
        self.configure()
        data = self.get_json("list", "--json")
        self.assert_types(data, {"enable_all": bool, "games": list})
        self.assertEqual(data, {
            "enable_all": True,
            "games": [
                {"appid": "1091500", "name": "Cyberpunk 2077", "enabled": False},
                {"appid": "526870", "name": "Satisfactory", "enabled": True},
            ],
        })
        for game in data["games"]:
            self.assert_types(game, {"appid": str, "name": str, "enabled": bool})
        for manifest in (self.steam_root / "steamapps").glob("appmanifest_*.acf"):
            manifest.unlink()
        self.assertEqual(self.get_json("list", "--json"), {"enable_all": True, "games": []})

    def test_dry_run_json(self) -> None:
        self.configure()
        data = self.get_json("dry-run", "526870", "--json", "--", "/bin/echo", "--json", "", 'quote"\\line\nnext')
        self.assert_types(data, {"appid": str, "enabled": bool, "applied": bool, "command": list})
        self.assert_strings(data["command"])
        self.assertEqual(data, {
            "appid": "526870",
            "enabled": True,
            "applied": True,
            "command": ["env", "SLC_TEST_VAR=hello", "env", "/bin/echo", "--json", "", 'quote"\\line\nnext', "--extra-arg"],
        })
        disabled = self.get_json("dry-run", "--json", "Cyberpunk 2077")
        self.assertEqual(disabled, {
            "appid": "1091500", "enabled": False, "applied": False, "command": ["%command%"],
        })
        self.assertFalse(self.state_dir.exists())

    def test_log_json(self) -> None:
        self.assertEqual(self.get_json("log", "--json"), {"last_launch": None})
        self.configure()
        self.write_log()
        data = self.get_json("log", "--json")
        self.assert_types(data, {"last_launch": dict})
        launch = data["last_launch"]
        self.assert_types(launch, {
            "time": str,
            "appid": str,
            "enabled": bool,
            "already_wrapped": bool,
            "config_path": str,
            "config_present": bool,
            "applied": bool,
            "vars": list,
            "prefix": list,
            "args": list,
            "custom": list,
            "steam_command": list,
            "command": list,
            "exit_code": int,
        })
        for key in ("vars", "prefix", "args", "custom", "steam_command", "command"):
            self.assert_strings(launch[key])
        self.assertEqual(launch["exit_code"], 7)
        self.assertEqual(launch["steam_command"], ["/bin/echo", "game"])
        self.assertEqual(self.get_json("last-launch", "--json"), data)

        special = ["", "two words", "it's", "back\\slash", "line\nbreak", "tab\t", "é", "$HOME"]
        args = ["/bin/sh", "-c", "exit 3", "game", *special]
        res = self.run_cli(*args, extra_env={"SteamAppId": "526870"})
        self.assertEqual(res.returncode, 3, res.stderr)
        actual = self.get_json("log", "--json")["last_launch"]
        self.assertEqual(actual["steam_command"], args)
        self.assertEqual(actual["command"], ["env", "SLC_TEST_VAR=hello", "env", *args, "--extra-arg"])
        self.assertEqual(actual["exit_code"], 3)

        res = self.run_cli("/bin/true", extra_env={"SteamAppId": "0", "SteamGameId": "0"})
        self.assertEqual(res.returncode, 0, res.stderr)
        unknown = self.get_json("log", "--json")["last_launch"]
        self.assertIsNone(unknown["appid"])
        self.assertEqual(unknown["config_path"], str(self.conf_dir) + "/")

    def test_json_errors(self) -> None:
        cases = [
            (("status", "Missing Game", "--json"), "unknown game: Missing Game"),
            (("dry-run", "--json", "Missing Game"), "unknown game: Missing Game"),
            (("dry-run", "--json"), "usage: steam-launch-commander dry-run <game> [-- <command>...]"),
        ]
        for args, message in cases:
            with self.subTest(args=args):
                res = self.run_cli(*args)
                self.assertEqual(res.returncode, 1)
                self.assertEqual(res.stderr, "")
                data = json.loads(res.stdout)
                self.assertEqual(data, {"error": message, "code": 1})
                self.assert_types(data, {"error": str, "code": int})

    @unittest.skipIf(os.geteuid() == 0, "root can read files regardless of permissions")
    def test_json_unreadable_log(self) -> None:
        self.write_log()
        self.last_log.chmod(0)
        try:
            for command in ("log", "status"):
                res = self.run_cli(command, "--json")
                self.assertEqual(res.returncode, 1)
                data = json.loads(res.stdout)
                self.assert_types(data, {"error": str, "code": int})
                self.assertEqual(data["code"], 1)
                self.assertIn("cannot read last launch log", data["error"])
        finally:
            self.last_log.chmod(0o600)

    def text_outputs(self) -> list:
        commands = [
            ("status",), ("list",), ("log",),
            ("status", "Satisfactory"), ("dry-run", "Satisfactory"),
        ]
        results = []

        def collect() -> None:
            for command in commands:
                res = self.run_cli(*command)
                results.append({
                    "args": list(command),
                    "stdout": res.stdout.replace(str(self.tmp), "<tmp>"),
                    "stderr": res.stderr.replace(str(self.tmp), "<tmp>"),
                    "code": res.returncode,
                })

        collect()
        self.configure()
        self.write_log()
        collect()
        res = self.run_cli("dry-run", "526870", "--", "/bin/echo", "--json")
        results.append({
            "args": ["dry-run", "526870", "--", "/bin/echo", "--json"],
            "stdout": res.stdout,
            "stderr": res.stderr,
            "code": res.returncode,
        })
        return results

    def test_default_text_output_matches_fixture(self) -> None:
        expected = json.loads(self.fixture.read_text(encoding="utf-8"))
        self.assertEqual(self.text_outputs(), expected)



if __name__ == "__main__":
    unittest.main()
