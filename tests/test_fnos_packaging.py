"""Static contracts for the fnOS/FYGO native package source."""
from __future__ import annotations

import configparser
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import re
import shutil
import socket
import sys
import subprocess
import time
import tempfile
import threading
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "packaging" / "fnos" / "AngeMedia"


class FnosPackagingContractTest(unittest.TestCase):
    def test_required_package_sources_exist(self) -> None:
        required = (
            "manifest",
            "build.py",
            "fnos_wheels.py",
            "fnos_package.py",
            "wheelhouse.SHA256SUMS",
            "assets/ICON.PNG",
            "assets/ICON_256.PNG",
            "app/ui/config",
            "cmd/main",
            "cmd/install_callback",
            "cmd/config_callback",
            "cmd/upgrade_callback",
            "cmd/uninstall_callback",
            "config/privilege",
            "config/resource",
            "wizard/install",
            "wizard/config",
            "wizard/upgrade",
            "wizard/uninstall",
            "i18n/en-US",
            "i18n/zh-CN",
        )
        for relative in required:
            with self.subTest(relative=relative):
                self.assertTrue((PKG / relative).is_file())

    def test_manifest_is_dual_arch_fnos_source_without_generated_checksum(self) -> None:
        text = (PKG / "manifest").read_text(encoding="utf-8")
        self.assertRegex(text, r"(?m)^platform\s*=\s*all\s*$")
        self.assertRegex(text, r"(?m)^install_dep_apps\s*=\s*python312\s*$")
        self.assertNotRegex(text, r"(?m)^install_dep_apps\s*=.*\bredis\b")
        self.assertRegex(text, r"(?m)^desc\s*=\s*\$\{common\.desc\}\s*$")
        self.assertRegex(text, r"(?m)^changelog\s*=\s*\$\{common\.changelog\}\s*$")
        self.assertNotRegex(text, r"(?m)^checksum\s*=")
        # A custom port must be the same for preflight, the desktop shortcut and the server.
        desktop = json.loads((PKG / "app/ui/config").read_text())[".url"]["AngeMedia.Application"]
        fields = {k.strip(): v.strip() for k, v in (line.split("=", 1) for line in text.splitlines() if "=" in line)}
        self.assertEqual(fields["service_port"], desktop["port"])
        self.assertEqual(fields["checkport"], "true")
        self.assertGreaterEqual(tuple(map(int, fields["os_min_version"].split("."))), (1, 2, 1200))

    def test_wizard_json_and_locale_placeholder_contract(self) -> None:
        wizard_files = tuple(PKG.joinpath("wizard", name) for name in ("install", "config", "upgrade", "uninstall"))
        for path in wizard_files:
            with self.subTest(path=path.name):
                json.loads(path.read_text(encoding="utf-8"))

        locale_keys: dict[str, set[tuple[str, str]]] = {}
        for locale in ("en-US", "zh-CN"):
            parser = configparser.ConfigParser(interpolation=None)
            parser.optionxform = str
            parser.read(PKG / "i18n" / locale, encoding="utf-8")
            locale_keys[locale] = {
                (section, key)
                for section in parser.sections()
                for key in parser[section]
            }
        self.assertEqual(locale_keys["en-US"], locale_keys["zh-CN"])

        placeholder = re.compile(r"\$\{([A-Za-z0-9_-]+)\.([A-Za-z0-9_-]+)\}")
        referenced: set[tuple[str, str]] = set()
        for path in (PKG / "manifest", *wizard_files):
            referenced.update(placeholder.findall(path.read_text(encoding="utf-8")))
        self.assertTrue(referenced)
        self.assertEqual(referenced, locale_keys["en-US"])

    def test_package_copy_is_policy_neutral(self) -> None:
        forbidden = (
            "fnOS",
            "50 张/天",
            "400 张/天",
            "50 free images",
            "400 free images",
            "当前可免费调用",
            "currently free to call",
            "&mdash;",
        )
        for locale in ("en-US", "zh-CN"):
            text = (PKG / "i18n" / locale).read_text(encoding="utf-8")
            for token in forbidden:
                with self.subTest(locale=locale, token=token):
                    self.assertNotIn(token, text)

    def test_shared_resource_names_are_namespaced(self) -> None:
        resource = json.loads((PKG / "config" / "resource").read_text(encoding="utf-8"))
        names = [item["name"] for item in resource["data-share"]["shares"]]
        self.assertEqual(
            names,
            ["angemedia/generated", "angemedia/uploads", "angemedia/logs"],
        )

    def test_lifecycle_scripts_are_offline_and_share_aware(self) -> None:
        install = (PKG / "cmd" / "install_callback").read_text(encoding="utf-8")
        upgrade = (PKG / "cmd" / "upgrade_callback").read_text(encoding="utf-8")
        main = (PKG / "cmd" / "main").read_text(encoding="utf-8")
        for source in (install, upgrade):
            for required in (
                "TRIM_DATA_SHARE_PATHS",
                "resolve_share_path",
                "--no-index",
                "--only-binary=:all:",
                "--find-links",
                "sha256sum -c SHA256SUMS",
            ):
                with self.subTest(required=required):
                    self.assertIn(required, source)
            self.assertNotIn("wizard_pip_index", source)
            self.assertNotIn("requirements.txt", source)
        self.assertIn("ANGEMEDIA_LOG_DIR", install)
        self.assertIn("ANGEMEDIA_LOG_DIR", upgrade)
        self.assertIn("ANGEMEDIA_LOG_DIR", main)
        self.assertIn('write_env_value QUEUE_BACKEND "local"', install)
        self.assertNotIn("REDIS_URL", install)
        self.assertNotIn("CELERY_BROKER_URL", install)
        self.assertNotIn("set_env_value QUEUE_BACKEND", upgrade)
        self.assertNotIn("set_env_value REDIS_URL", upgrade)
        self.assertNotIn("set_env_value CELERY_BROKER_URL", upgrade)
        self.assertIn('${QUEUE_BACKEND:-celery}', main)
        self.assertIn("local)", main)
        self.assertIn("celery)", main)
        config = (PKG / "cmd" / "config_callback").read_text(encoding="utf-8")
        self.assertIn("angemedia_gateway.cli.reset_admin", config)
        self.assertIn("ADMIN_USERNAME", config)
        self.assertIn("ADMIN_DEFAULT_PASSWORD", config)
        self.assertIn(r"%s\0%s\0", config)
        self.assertNotIn("REDIS_URL", config)
        self.assertNotIn("CELERY_BROKER_URL", config)
        install_wizard = (PKG / "wizard" / "install").read_text(encoding="utf-8")
        config_wizard = (PKG / "wizard" / "config").read_text(encoding="utf-8")
        self.assertNotIn("wizard_redis_db", install_wizard)
        self.assertNotIn("wizard_redis_db", config_wizard)
        self.assertNotIn("wizard_generate_gateway_api_key", config_wizard)
        upgrade_wizard = (PKG / "wizard" / "upgrade").read_text(encoding="utf-8")
        for forbidden in (
            "wizard_http_port",
            "wizard_redis_db",
            "wizard_admin_username",
            "wizard_admin_password",
            "wizard_generate_gateway_api_key",
        ):
            self.assertNotIn(forbidden, upgrade_wizard)

    @unittest.skipUnless(sys.platform.startswith("linux"), "fnOS process lifecycle requires Linux")
    def test_start_rejects_a_live_api_process_that_never_listens(self) -> None:
        with tempfile.TemporaryDirectory() as directory, socket.socket() as reserved:
            root = Path(directory)
            # Reserve a local port without listening; the probe cannot reach another service.
            reserved.bind(("127.0.0.1", 0))
            for folder in ("app", "etc", "var/venv/bin", "tmp"):
                (root / folder).mkdir(parents=True)
            (root / "app/server").symlink_to(ROOT, target_is_directory=True)
            (root / "etc/angemedia.env").write_text(
                f"QUEUE_BACKEND=local\nPROXY_PORT={reserved.getsockname()[1]}\n")
            py = root / "var/venv/bin/python"
            py.write_text('#!/bin/bash\nif [[ "$2" == "angemedia_gateway.cli.fnos_ready" ]]; then '
                          'exec "$FIXTURE_PYTHON" "$@"; fi\nexec sleep 3\n')
            py.chmod(0o755)
            env = dict(os.environ, TRIM_APPDEST=str(root / "app"), TRIM_PKGETC=str(root / "etc"),
                       TRIM_PKGVAR=str(root / "var"), TRIM_PKGTMP=str(root / "tmp"),
                       TRIM_TEMP_LOGFILE=str(root / "diagnostic"), FIXTURE_PYTHON=sys.executable)
            result = subprocess.run(["bash", str(PKG / "cmd/main"), "start"],
                                    env=env, capture_output=True, timeout=45)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("not ready", (root / "diagnostic").read_text())
            self.assertEqual(list((root / "var/run").glob("*.pid")), [])

    @unittest.skipUnless(sys.platform.startswith("linux"), "fnOS listener ownership requires Linux")
    def test_fnOS_probe_rejects_another_process_health_response(self) -> None:
        py = (ROOT / "scripts/angemedia_gateway/cli/fnos_ready.py").resolve()

        class HealthyHTTP(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"status":"ok"}')

            def log_message(self, *args: object) -> None:
                pass

        with HTTPServer(("127.0.0.1", 0), HealthyHTTP) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                def probe(pid: int) -> int:
                    return subprocess.run([sys.executable, str(py), str(server.server_port), str(pid), "--once"],
                                          capture_output=True, timeout=5).returncode
                # The process running this test really owns the healthy listener.
                self.assertEqual(probe(os.getpid()), 0)
                # Another live process (same user) and an exited one must fail.
                with subprocess.Popen(["sleep", "15"]) as other:
                    try:
                        self.assertNotEqual(probe(other.pid), 0)
                    finally:
                        other.terminate()
                        other.wait()
                    self.assertNotEqual(probe(other.pid), 0)
            finally:
                server.shutdown()
                thread.join(timeout=2)

    @unittest.skipUnless(sys.platform.startswith("linux"), "fnOS lifecycle requires Linux")
    def test_fnOS_launch_denial_precedes_exec_and_can_retry(self) -> None:
        source = ROOT / "scripts/fnos/processes.sh"
        script = r"""
set -eu
source "$1"
RUN_DIR="$2"; LOG_DIR="$2"; TRIM_TEMP_LOGFILE="$2/error"
PYTHON=/usr/bin/python3
role="$3"; fault="$4"
declare -A started=()
lock_lifecycle
if [[ "$role" != api ]]; then
  start_one api sleep 30
  old_api="$(owned_pid api)"
  started=()
fi
eval "$(declare -f process_id | sed '1s/^process_id /real_process_id /')"
if [[ "$role" != api ]]; then
  # A transient failure reading an already running instance must neither
  # produce a second service nor remove the record needed for later recovery.
  process_id() { if [[ "$1" == "$old_api" ]]; then return 1; fi; real_process_id "$@"; }
  old_record="$(cat "$RUN_DIR/api.pid")"
  if start_one api sleep 30 || stop_one api; then exit 9; fi
  [[ "$(cat "$RUN_DIR/api.pid")" == "$old_record" ]]
fi
process_id() {
  if [[ "$fault" == identity && ! -e "$RUN_DIR/injected" && "${name:-}" == "$role" ]]; then
    touch "$RUN_DIR/injected"
    return 1
  fi
  real_process_id "$@"
}
mv() {
  if [[ "$fault" == record && ! -e "$RUN_DIR/injected" && "${*: -1}" == "$RUN_DIR/$role.pid" ]]; then
    touch "$RUN_DIR/injected"
    return 1
  fi
  command mv "$@"
}
producer=(bash -c 'printf "executed\n" >> "$1"; exec sleep 30' bash "$RUN_DIR/executed")
if start_one "$role" "${producer[@]}"; then exit 9; fi
rollback_start
[[ -e "$RUN_DIR/injected" && ! -e "$RUN_DIR/executed" && ! -e "$RUN_DIR/$role.pid" ]]
if [[ "$role" != api ]]; then [[ "$(owned_pid api)" == "$old_api" ]]; fi
# Retry after this one-time failure. Each service must execute exactly once.
start_one "$role" "${producer[@]}"
[[ "$(wc -l < "$RUN_DIR/executed")" -eq 1 ]]
stop_one "$role"
if [[ "$role" != api ]]; then
  [[ "$(owned_pid api)" == "$old_api" ]]
  stop_one api
fi
"""
        for role in ("api", "dispatcher", "worker"):
            for fault in ("identity", "record"):
                with self.subTest(role=role, fault=fault), tempfile.TemporaryDirectory() as directory:
                    subprocess.run(["bash", "-c", script, "probe", str(source), directory, role, fault],
                                   capture_output=True, check=True, timeout=45)

    @unittest.skipUnless(sys.platform.startswith("linux"), "fnOS lifecycle requires Linux")
    def test_fnOS_child_does_not_exec_if_parent_exits_before_permission(self) -> None:
        source = ROOT / "scripts/fnos/processes.sh"
        parent_script = r"""
set -eu
source "$1"
RUN_DIR="$2"; LOG_DIR="$2"; TRIM_TEMP_LOGFILE="$2/error"
PYTHON=/usr/bin/python3
declare -A started=()
lock_lifecycle
mkfifo "$RUN_DIR/pause"; exec {pause_fd}<>"$RUN_DIR/pause"
eval "$(declare -f write_pid_record | sed '1s/^write_pid_record /real_write_pid_record /')"
write_pid_record() {
  real_write_pid_record "$@" || return 1
  printf '%s\n' "$2" > "$RUN_DIR/registered"
  read -r -t 30 -u "$pause_fd" unused
}
start_one api bash -c 'printf "executed\n" >> "$1"; exec sleep 30' bash "$RUN_DIR/executed"
"""
        recovery_script = r"""
set -eu
source "$1"
RUN_DIR="$2"; LOG_DIR="$2"; TRIM_TEMP_LOGFILE="$2/error"
PYTHON=/usr/bin/python3
declare -A started=()
lock_lifecycle
start_one api bash -c 'printf "executed\n" >> "$1"; exec sleep 30' bash "$RUN_DIR/executed"
[[ "$(wc -l < "$RUN_DIR/executed")" -eq 1 ]]
rollback_start
[[ ! -e "$RUN_DIR/api.pid" ]]
"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            parent = subprocess.Popen(["bash", "-c", parent_script, "probe", str(source), directory])
            try:
                deadline = time.monotonic() + 6
                while not (root / "registered").is_file() and parent.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.025)
                self.assertTrue((root / "registered").is_file())
                recorded_pid = int((root / "api.pid").read_text().splitlines()[0])
                # Registration exists, but a gated child is not a ready role.
                owned = subprocess.run(["bash", "-c",
                                        'source "$1"; RUN_DIR="$2"; owned_pid api',
                                        "probe", str(source), directory],
                                       capture_output=True, timeout=3)
                self.assertEqual(owned.returncode, 2)
                parent.kill()
                parent.wait(timeout=3)
                # The gated child must not inherit the lock, even if the parent dies.
                subprocess.run(["flock", "-w", "2", str(root / "lifecycle.lock"), "true"],
                               check=True, timeout=3)
                deadline = time.monotonic() + 13
                while time.monotonic() < deadline:
                    try:
                        state = Path(f"/proc/{recorded_pid}/stat").read_text().rsplit(") ", 1)[-1].split()[0]
                    except FileNotFoundError:
                        break
                    if state in ("Z", "X"):
                        break
                    time.sleep(0.05)
                else:
                    self.fail("the gated child did not terminate after parent exit")
                self.assertFalse((root / "executed").exists())
                subprocess.run(["bash", "-c", recovery_script, "probe", str(source), directory],
                               check=True, timeout=15, capture_output=True)
            finally:
                if parent.poll() is None:
                    parent.kill()
                    parent.wait(timeout=3)

    def test_wheel_checksum_manifest_is_complete_and_unique(self) -> None:
        lines = [
            line.strip()
            for line in (PKG / "wheelhouse.SHA256SUMS").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        from packaging.requirements import Requirement
        from packaging.utils import canonicalize_name, parse_wheel_filename
        expected = {canonicalize_name(Requirement(line).name) for line in (ROOT / "requirements.lock").read_text(encoding="utf-8").splitlines()
                    if line.strip() and not line.startswith("#")}
        self.assertEqual({parse_wheel_filename(line.split()[1])[0] for line in lines}, expected)
        filenames: set[str] = set()
        for line in lines:
            digest, filename = line.split(maxsplit=1)
            self.assertRegex(digest, r"^[0-9a-f]{64}$")
            self.assertTrue(filename.endswith(".whl"))
            self.assertNotIn(filename, filenames)
            filenames.add(filename)

    def test_config_callback_preserves_custom_media_origin_and_migrates_only_the_package_default(self) -> None:
        bash = shutil.which("bash")
        if os.name == "nt":
            git = shutil.which("git")
            bash = Path(git).resolve().parents[1] / "bin/bash.exe" if git else None
        if not bash or not Path(bash).is_file():
            self.skipTest("requires Bash to exercise the native package callback")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for folder in ("etc", "var/venv/bin", "app/server/scripts/angemedia_gateway/cli"):
                (root / folder).mkdir(parents=True)
            shutil.copyfile(PKG / "cmd/config_callback", root / "config_callback")
            (root / "app/server/scripts/angemedia_gateway/cli/reset_admin.py").touch()
            # Isolate the credential-reset dependency; test the actual configuration writer.
            py = root / "var/venv/bin/python"
            py.write_bytes(b'#!/bin/bash\ncat >/dev/null\n')
            py.chmod(0o700)
            env = dict(os.environ, TRIM_APPDEST="app", TRIM_PKGVAR="var", TRIM_PKGETC="etc",
                       TRIM_TEMP_LOGFILE="callback.log", wizard_http_port="9123",
                       PUBLIC_BASE_URL="https://ambient.example.test", PROXY_PORT="3000",
                       wizard_admin_username="user", wizard_admin_password="test-fixture")
            for before, after in (
                (None, "http://127.0.0.1:9123"),
                ("http://127.0.0.1:9010", "http://127.0.0.1:9123"),
                ("https://media.example.test:9443/private/v1", "https://media.example.test:9443/private/v1"),
                ("http://127.0.0.1:9010/files", "http://127.0.0.1:9010/files"),
                ("http://127.0.0.1:8700", "http://127.0.0.1:8700"),
            ):
                with self.subTest(before=before):
                    file = root / "etc/angemedia.env"
                    initial = "PROXY_PORT=9010\nGATEWAY_API_KEY=fixture\n"
                    file.write_bytes((initial + (f"PUBLIC_BASE_URL={before}\n" if before else "")).encode())
                    subprocess.run([bash, "config_callback"], cwd=root, env=env, check=True, capture_output=True)
                    lines = file.read_text().splitlines()
                    self.assertEqual([line for line in lines if line.startswith("PUBLIC_BASE_URL=")],
                                     [f"PUBLIC_BASE_URL={after}"])
                    self.assertIn("PROXY_PORT=9123", lines)
                    self.assertIn("GATEWAY_API_KEY=fixture", lines)

    def test_copy_tree_filters_generated_python_cache(self) -> None:
        import importlib.util
        import tempfile

        spec = importlib.util.spec_from_file_location("angemedia_fnos_build", PKG / "build.py")
        self.assertIsNotNone(spec)
        self.assertIsNotNone(spec.loader)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)

        with tempfile.TemporaryDirectory(prefix="angemedia-copy-tree-") as temp_dir:
            root = Path(temp_dir)
            source = root / "source"
            destination = root / "destination"
            source.mkdir()
            (source / "keep.py").write_text("print('ok')\n", encoding="utf-8")
            (source / ".DS_Store").write_text("junk", encoding="utf-8")
            cache = source / "__pycache__"
            cache.mkdir()
            (cache / "keep.cpython-312.pyc").write_bytes(b"pyc")
            (source / "module.pyc").write_bytes(b"pyc")
            (source / "module.pyo").write_bytes(b"pyo")

            module.copy_tree(source, destination)

            self.assertTrue((destination / "keep.py").is_file())
            self.assertFalse((destination / ".DS_Store").exists())
            self.assertFalse((destination / "__pycache__").exists())
            self.assertFalse((destination / "module.pyc").exists())
            self.assertFalse((destination / "module.pyo").exists())

    def test_build_script_stages_core_and_verifies_output(self) -> None:
        source = (PKG / "build.py").read_text(encoding="utf-8")
        for required in (
            'for directory in ("app", "scripts", "docs")',
            '"requirements.lock"',
            '"wheelhouse.SHA256SUMS"',
            '["fnpack", "build"]',
            "stage_snapshot(stage)",
            "verify_package(built",
        ):
            with self.subTest(required=required):
                self.assertIn(required, source)

    def test_committed_package_files_match_reviewed_hashes(self) -> None:
        expected = {
            "cmd/install_callback": "1d434a9741631596c3b347a680a1a4ccb2473b12fcbed35c8cd41080ae81e73a",
            "cmd/upgrade_callback": "476a2d517711dc2b9cd36954c4ef2fb0bf3a17bfdb5f78bbe37f0389e22d6d91",
            "cmd/config_callback": "37ec7b28462bbd0ac61661e5cf855f5cf0f113f48a3764e1a8c51f7e0fc86847",
            "cmd/main": "f918bb18fdf58242e6e4f7a6833a1442d77ec44930c79ee986a1003e3044e6ea",
        }
        for relative, wanted in expected.items():
            actual = hashlib.sha256((PKG / relative).read_bytes()).hexdigest()
            with self.subTest(relative=relative):
                self.assertEqual(actual, wanted)


if __name__ == "__main__":
    unittest.main()
