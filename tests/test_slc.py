#!/usr/bin/env python3
"""Tests for Steam Launch Commander: wrapper/CLI, settings panel, installer, and plugin."""

from __future__ import annotations

import json
import os
import pathlib
import shutil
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


if __name__ == "__main__":
    unittest.main()
