"""Pinned installation, private config, process gating, and write opt-in tests."""

from __future__ import annotations

import hashlib
import ast
import asyncio
import copy
import json
import os
import tempfile
import threading
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from jsonschema import ValidationError, validate

from utils.arrangement_catalog import OPTIONAL_KEYS, docs_url, service_roles
from utils.jellyplex_watched_config import (
    DEFAULT_JELLYPLEX_WATCHED_CONFIG,
    JellyPlexWatchedConfigurationError,
    build_jellyplex_watched_environment,
    ensure_jellyplex_watched_config,
    validate_jellyplex_watched_config_file,
)
from utils.jellyplex_watched_installer import (
    JELLYPLEX_WATCHED_ARCHIVE_ROOT,
    JELLYPLEX_WATCHED_ARCHIVE_SHA256,
    JELLYPLEX_WATCHED_COMMIT,
    JELLYPLEX_WATCHED_RELEASE_VERSION,
    JELLYPLEX_WATCHED_REQUIREMENTS_SHA256,
    JELLYPLEX_WATCHED_UV_LOCK_SHA256,
    install_jellyplex_watched_runtime,
)

ROOT = Path(__file__).resolve().parents[1]

try:
    from api.routers import config as config_router
except ModuleNotFoundError as error:
    if os.name == "nt" and error.name in {"pwd", "fcntl", "grp"}:
        config_router = None
    else:
        raise


class _RouteLogger:
    def info(self, *_args, **_kwargs):
        pass

    def warning(self, *_args, **_kwargs):
        pass

    def error(self, *_args, **_kwargs):
        pass

    def exception(self, *_args, **_kwargs):
        pass


class _RouteConfigManager:
    def __init__(self, root, *, enabled=True, write_sync_enabled=True):
        self.config = json.loads((ROOT / "utils/dumb_config.json").read_text())
        self.schema = json.loads((ROOT / "utils/dumb_config_schema.json").read_text())
        self.config["jellyplex_watched"]["enabled"] = enabled
        self.config["jellyplex_watched"]["write_sync_enabled"] = write_sync_enabled
        service = self.config["jellyplex_watched"]
        service["runtime_dir"] = str(Path(root) / "runtime")
        service["config_dir"] = str(Path(root) / "private")
        service["config_file"] = str(Path(root) / "private" / "config.yaml")
        service["log_file"] = str(Path(root) / "process.log")
        self.saved = []

    def find_key_for_process(self, process_name):
        if process_name == "JellyPlex-Watched":
            return "jellyplex_watched", None
        return None, None

    def save_config(self, *, process_name=None):
        self.saved.append((process_name, copy.deepcopy(self.config)))


class _RouteProcess:
    _next_pid = 20000

    def __init__(self, returncode=None):
        type(self)._next_pid += 1
        self.pid = type(self)._next_pid
        self.returncode = returncode

    def poll(self):
        return self.returncode


class _RouteProcessHandler:
    def __init__(self, *, stop_result=True):
        self.process = _RouteProcess()
        self.stop_result = stop_result
        self.stop_calls = 0
        self.startup_lock = threading.RLock()
        self.active_startup_attempts = {}

    @staticmethod
    def _normalize_process_name(name):
        return str(name).replace(" ", "").lower()

    def _find_process_entry(self, _process_name):
        return self.process.pid, self.process

    @contextmanager
    def service_start_guard(self, _process_name):
        yield

    def stop_process(self, _process_name):
        self.stop_calls += 1
        if self.stop_result is True:
            self.process.returncode = 0
        return self.stop_result


class _RouteUpdater:
    def __init__(self, manager, process_handler, *, fail=False):
        self.manager = manager
        self.process_handler = process_handler
        self.fail = fail
        self.calls = []
        self.dry_run_values = []

    def auto_update(self, process_name, *, enable_update):
        self.calls.append((process_name, enable_update))
        service_config = self.manager.config["jellyplex_watched"]
        environment = build_jellyplex_watched_environment({}, service_config)
        self.dry_run_values.append(environment["JPW_DRYRUN"])
        if self.fail:
            return None, "fixture restart failure"
        self.process_handler.process = _RouteProcess()
        return self.process_handler.process, None


class JellyPlexWatchedServiceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="dumb-jellyplex-")
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name)
        self.config = {
            "enabled": False,
            "process_name": "JellyPlex-Watched",
            "release_version": JELLYPLEX_WATCHED_RELEASE_VERSION,
            "commit_sha": JELLYPLEX_WATCHED_COMMIT,
            "runtime_dir": str(root / "runtime"),
            "config_dir": str(root / "private"),
            "config_file": str(root / "private" / "config.yaml"),
            "log_file": str(root / "process.log"),
            "write_sync_enabled": False,
        }

    def test_default_and_schema_are_pinned_disabled_and_write_safe(self):
        defaults = json.loads((ROOT / "utils/dumb_config.json").read_text())
        schema = json.loads((ROOT / "utils/dumb_config_schema.json").read_text())
        service = defaults["jellyplex_watched"]
        validate(defaults, schema)
        validate(service, schema["properties"]["jellyplex_watched"])

        self.assertFalse(service["enabled"])
        self.assertFalse(service["write_sync_enabled"])
        self.assertFalse(service["auto_update"])
        self.assertEqual(service["release_version"], "v9.1.0")
        self.assertEqual(service["commit_sha"], JELLYPLEX_WATCHED_COMMIT)
        self.assertEqual(service["env"], {})
        self.assertNotIn("port", service)
        self.assertIn("jellyplex_watched", OPTIONAL_KEYS)
        self.assertEqual(
            docs_url("jellyplex_watched"),
            "https://github.com/luigi311/JellyPlex-Watched",
        )
        self.assertTrue(service_roles("jellyplex_watched"))

        with self.assertRaises(ValidationError):
            validate(
                {**service, "release_version": "latest"},
                schema["properties"]["jellyplex_watched"],
            )
        with self.assertRaises(ValidationError):
            validate(
                {**service, "env": {"JPW_SERVER_TOKENS": "secret"}},
                schema["properties"]["jellyplex_watched"],
            )

    def test_private_template_is_empty_dry_run_and_preserves_operator_config(self):
        config_path = ensure_jellyplex_watched_config(self.config)
        original = config_path.read_bytes()
        self.assertEqual(
            original.decode().replace("\r\n", "\n"),
            DEFAULT_JELLYPLEX_WATCHED_CONFIG,
        )
        self.assertIn("dryrun: true", original.decode())
        self.assertIn("plex: []", original.decode())
        self.assertIn("jellyfin: []", original.decode())
        self.assertNotIn("sync_to", original.decode())
        self.assertNotIn("PLEX_TOKEN", original.decode())
        self.assertNotIn("JELLYFIN_API_KEY", original.decode())
        if os.name != "nt":
            self.assertEqual(config_path.parent.stat().st_mode & 0o777, 0o700)
            self.assertEqual(config_path.stat().st_mode & 0o777, 0o600)

        edited = original + b"# operator-owned value\n"
        config_path.write_bytes(edited)
        self.assertEqual(
            ensure_jellyplex_watched_config(self.config).read_bytes(), edited
        )

    def test_config_validator_requires_two_servers_without_echoing_yaml(self):
        config_path = ensure_jellyplex_watched_config(self.config)
        with self.assertRaises(JellyPlexWatchedConfigurationError) as missing:
            validate_jellyplex_watched_config_file(self.config)
        self.assertIn("two", str(missing.exception))

        secret = "private-config-sentinel"
        config_path.write_text(
            "plex:\n  - name: plex-main\n    token: " + secret + "\n    malformed: [\n",
            encoding="utf-8",
        )
        with self.assertRaises(JellyPlexWatchedConfigurationError) as malformed:
            validate_jellyplex_watched_config_file(self.config)
        self.assertNotIn(secret, str(malformed.exception))

        config_path.write_text(
            "plex:\n  - name: plex-main\n    baseurl: http://plex:32400\n"
            "    token: private-one\n    sync_to: []\n"
            "jellyfin:\n  - name: jellyfin-main\n"
            "    baseurl: http://jellyfin:8096\n    token: private-two\n",
            encoding="utf-8",
        )
        self.assertEqual(
            validate_jellyplex_watched_config_file(self.config), config_path
        )

    def test_environment_filters_credentials_and_enforces_explicit_write_opt_in(self):
        config_path = ensure_jellyplex_watched_config(self.config)
        incoming = {
            "PATH": "/usr/bin",
            "HOME": "/config",
            "TZ": "UTC",
            "PLEX_TOKEN": "do-not-forward",
            "JPW_SERVER_TOKENS": '{"plex-main":"do-not-forward"}',
            "DRYRUN": "false",
            "JPW_DRYRUN": "false",
        }

        dry_environment = build_jellyplex_watched_environment(incoming, self.config)
        self.assertEqual(dry_environment["JPW_DRYRUN"], "true")
        self.assertEqual(dry_environment["YAML_FILE"], str(config_path))
        self.assertEqual(dry_environment["PATH"], "/usr/bin")
        self.assertEqual(dry_environment["TZ"], "UTC")
        for secret_key in ("PLEX_TOKEN", "JPW_SERVER_TOKENS", "DRYRUN"):
            self.assertNotIn(secret_key, dry_environment)
        self.assertNotIn("do-not-forward", repr(dry_environment))

        write_config = {**self.config, "write_sync_enabled": True}
        write_environment = build_jellyplex_watched_environment(incoming, write_config)
        self.assertEqual(write_environment["JPW_DRYRUN"], "false")
        self.assertNotIn("JPW_SERVER_TOKENS", write_environment)

        config_path.write_text(
            "dryrun: false\nplex: []\njellyfin: []\nemby: []\n",
            encoding="utf-8",
        )
        safe_override = build_jellyplex_watched_environment(incoming, self.config)
        self.assertEqual(safe_override["YAML_FILE"], str(config_path))
        self.assertIn("dryrun: false", config_path.read_text(encoding="utf-8"))
        self.assertEqual(safe_override["JPW_DRYRUN"], "true")

    @unittest.skipIf(
        config_router is None, "DUMB's process router requires POSIX modules."
    )
    def test_live_write_toggle_restarts_through_updater_with_new_dry_run_mode(self):
        manager = _RouteConfigManager(
            self.temporary.name, enabled=True, write_sync_enabled=True
        )
        handler = _RouteProcessHandler()
        updater = _RouteUpdater(manager, handler)
        request = config_router.ConfigUpdateRequest(
            process_name="JellyPlex-Watched",
            updates={"write_sync_enabled": False},
            persist=True,
        )

        with (
            patch.object(config_router, "CONFIG_MANAGER", manager),
            patch.object(config_router, "record_config_change"),
        ):
            result = asyncio.run(
                config_router.update_config(
                    request,
                    logger=_RouteLogger(),
                    process_handler=handler,
                    updater=updater,
                )
            )

        self.assertEqual(handler.stop_calls, 1)
        self.assertEqual(updater.calls, [("JellyPlex-Watched", False)])
        self.assertEqual(updater.dry_run_values, ["true"])
        self.assertFalse(manager.config["jellyplex_watched"]["write_sync_enabled"])
        self.assertEqual(result["service_status"], "running")
        self.assertFalse(result["write_sync_enabled"])
        self.assertTrue(manager.saved)

    @unittest.skipIf(
        config_router is None, "DUMB's process router requires POSIX modules."
    )
    def test_live_write_toggle_requires_persistence_before_mutating(self):
        manager = _RouteConfigManager(
            self.temporary.name, enabled=True, write_sync_enabled=True
        )
        handler = _RouteProcessHandler()
        updater = _RouteUpdater(manager, handler)
        request = config_router.ConfigUpdateRequest(
            process_name="JellyPlex-Watched",
            updates={"write_sync_enabled": False},
            persist=False,
        )

        with (
            patch.object(config_router, "CONFIG_MANAGER", manager),
            patch.object(config_router, "record_config_change"),
            self.assertRaises(HTTPException) as raised,
        ):
            asyncio.run(
                config_router.update_config(
                    request,
                    logger=_RouteLogger(),
                    process_handler=handler,
                    updater=updater,
                )
            )

        self.assertEqual(raised.exception.status_code, 409)
        self.assertTrue(manager.config["jellyplex_watched"]["write_sync_enabled"])
        self.assertFalse(manager.saved)
        self.assertEqual(handler.stop_calls, 0)
        self.assertFalse(updater.calls)

    @unittest.skipIf(
        config_router is None, "DUMB's process router requires POSIX modules."
    )
    def test_disabling_service_with_live_write_toggle_stops_without_restarting(self):
        manager = _RouteConfigManager(
            self.temporary.name, enabled=True, write_sync_enabled=True
        )
        handler = _RouteProcessHandler()
        old_process = handler.process
        updater = _RouteUpdater(manager, handler)
        request = config_router.ConfigUpdateRequest(
            process_name="JellyPlex-Watched",
            updates={"enabled": False, "write_sync_enabled": False},
            persist=True,
        )

        with (
            patch.object(config_router, "CONFIG_MANAGER", manager),
            patch.object(config_router, "record_config_change"),
        ):
            result = asyncio.run(
                config_router.update_config(
                    request,
                    logger=_RouteLogger(),
                    process_handler=handler,
                    updater=updater,
                )
            )

        self.assertEqual(handler.stop_calls, 1)
        self.assertIsNotNone(old_process.poll())
        self.assertFalse(updater.calls)
        self.assertFalse(manager.config["jellyplex_watched"]["enabled"])
        self.assertFalse(manager.config["jellyplex_watched"]["write_sync_enabled"])
        self.assertEqual(result["service_status"], "stopped")

    @unittest.skipIf(
        config_router is None, "DUMB's process router requires POSIX modules."
    )
    def test_write_enable_restart_failure_rolls_config_back_and_leaves_process_stopped(
        self,
    ):
        manager = _RouteConfigManager(
            self.temporary.name, enabled=True, write_sync_enabled=False
        )
        handler = _RouteProcessHandler()
        old_process = handler.process
        updater = _RouteUpdater(manager, handler, fail=True)
        request = config_router.ConfigUpdateRequest(
            process_name="JellyPlex-Watched",
            updates={"write_sync_enabled": True},
            persist=True,
        )

        with (
            patch.object(config_router, "CONFIG_MANAGER", manager),
            patch.object(config_router, "record_config_change"),
            self.assertRaises(HTTPException) as raised,
        ):
            asyncio.run(
                config_router.update_config(
                    request,
                    logger=_RouteLogger(),
                    process_handler=handler,
                    updater=updater,
                )
            )

        self.assertEqual(raised.exception.status_code, 503)
        self.assertFalse(manager.config["jellyplex_watched"]["write_sync_enabled"])
        self.assertIsNotNone(old_process.poll())
        self.assertEqual(updater.dry_run_values, ["false"])
        self.assertEqual(
            manager.saved[-1][1]["jellyplex_watched"]["write_sync_enabled"], False
        )

    @unittest.skipIf(
        config_router is None, "DUMB's process router requires POSIX modules."
    )
    def test_refused_stop_rolls_config_back_without_starting_replacement(self):
        manager = _RouteConfigManager(
            self.temporary.name, enabled=True, write_sync_enabled=True
        )
        handler = _RouteProcessHandler(stop_result=(False, "fixture stop refusal"))
        old_process = handler.process
        updater = _RouteUpdater(manager, handler)
        request = config_router.ConfigUpdateRequest(
            process_name="JellyPlex-Watched",
            updates={"write_sync_enabled": False},
            persist=True,
        )

        with (
            patch.object(config_router, "CONFIG_MANAGER", manager),
            patch.object(config_router, "record_config_change"),
            self.assertRaises(HTTPException) as raised,
        ):
            asyncio.run(
                config_router.update_config(
                    request,
                    logger=_RouteLogger(),
                    process_handler=handler,
                    updater=updater,
                )
            )

        self.assertEqual(raised.exception.status_code, 409)
        self.assertTrue(manager.config["jellyplex_watched"]["write_sync_enabled"])
        self.assertTrue(handler.process is old_process)
        self.assertIsNone(old_process.poll())
        self.assertFalse(updater.calls)
        self.assertEqual(
            manager.saved[-1][1]["jellyplex_watched"]["write_sync_enabled"], True
        )

    def test_installer_verifies_source_pin_and_locked_hashed_runtime(self):
        lock_bytes = b"test lock content"
        lock_digest = hashlib.sha256(lock_bytes).hexdigest()
        install_calls = []

        class FakeDownloader:
            def download_and_extract(self, url, target_dir, **kwargs):
                install_calls.append((url, target_dir, kwargs))
                stage = Path(target_dir).parent / "source-stage"
                stage.mkdir()
                (stage / "main.py").write_text("# entry\n", encoding="utf-8")
                (stage / "pyproject.toml").write_text(
                    'version = "9.1.0"\nrequires-python = ">=3.12"\n',
                    encoding="utf-8",
                )
                (stage / "uv.lock").write_bytes(lock_bytes)
                (stage / "src").mkdir()
                (stage / "src" / "main.py").write_text("# app\n", encoding="utf-8")
                valid, reason = kwargs["staging_validator"](stage)
                self.assert_valid = (valid, reason)
                if not valid:
                    return False, reason
                target = Path(target_dir)
                for source in ("main.py", "pyproject.toml", "uv.lock"):
                    (target / source).write_bytes((stage / source).read_bytes())
                (target / "src").mkdir(exist_ok=True)
                (target / "src" / "main.py").write_bytes(
                    (stage / "src" / "main.py").read_bytes()
                )
                return True, None

        def fake_python_setup(_handler, runtime_dir):
            self.assertEqual(Path(runtime_dir), Path(self.config["runtime_dir"]))
            python = Path(runtime_dir) / "venv" / "bin" / "python"
            python.parent.mkdir(parents=True, exist_ok=True)
            python.write_bytes(b"python fixture")
            return True, None

        with (
            patch(
                "utils.jellyplex_watched_installer.JELLYPLEX_WATCHED_UV_LOCK_SHA256",
                lock_digest,
            ),
            patch(
                "utils.jellyplex_watched_installer._setup_python_environment",
                side_effect=fake_python_setup,
            ),
        ):
            entrypoint = install_jellyplex_watched_runtime(
                self.config,
                process_handler=object(),
                downloader=FakeDownloader(),
            )

        self.assertTrue(entrypoint.is_file())
        self.assertEqual(len(install_calls), 1)
        url, target_dir, kwargs = install_calls[0]
        self.assertIn(JELLYPLEX_WATCHED_COMMIT, url)
        self.assertEqual(kwargs["expected_sha256"], JELLYPLEX_WATCHED_ARCHIVE_SHA256)
        self.assertEqual(kwargs["zip_folder_name"], JELLYPLEX_WATCHED_ARCHIVE_ROOT)
        self.assertFalse(kwargs["cache_read"])
        self.assertIn(str(Path(target_dir) / "venv"), kwargs["exclude_dirs"])
        self.assertEqual(
            (Path(target_dir) / "version.txt").read_text(encoding="ascii").strip(),
            JELLYPLEX_WATCHED_RELEASE_VERSION,
        )
        requirements = Path(target_dir) / "requirements.txt"
        self.assertEqual(
            hashlib.sha256(requirements.read_bytes()).hexdigest(),
            JELLYPLEX_WATCHED_REQUIREMENTS_SHA256,
        )
        self.assertEqual(
            (Path(target_dir) / "requirements.sha256")
            .read_text(encoding="ascii")
            .strip(),
            JELLYPLEX_WATCHED_REQUIREMENTS_SHA256,
        )

    def test_requirements_manifest_is_fully_pinned_and_hash_required(self):
        manifest_path = ROOT / "utils/jellyplex_watched_requirements.txt"
        raw = manifest_path.read_bytes()
        text = raw.decode("utf-8")
        for digest in (
            JELLYPLEX_WATCHED_ARCHIVE_SHA256,
            JELLYPLEX_WATCHED_UV_LOCK_SHA256,
            JELLYPLEX_WATCHED_REQUIREMENTS_SHA256,
        ):
            self.assertRegex(digest, r"^[0-9a-f]{64}$")
        self.assertEqual(
            hashlib.sha256(raw).hexdigest(), JELLYPLEX_WATCHED_REQUIREMENTS_SHA256
        )
        self.assertIn(JELLYPLEX_WATCHED_UV_LOCK_SHA256, text)
        self.assertTrue(
            text.startswith("# Exported from luigi311/JellyPlex-Watched v9.1.0")
        )
        self.assertIn("--require-hashes\n", text)
        pinned = [
            line
            for line in text.splitlines()
            if line and not line.startswith(("#", " ", "--"))
        ]
        self.assertGreaterEqual(len(pinned), 18)
        self.assertTrue(all("==" in line for line in pinned))
        self.assertGreaterEqual(text.count("--hash=sha256:"), len(pinned))

    def test_process_start_wires_config_validation_and_secret_safe_environment(self):
        tree = ast.parse((ROOT / "utils/processes.py").read_text(encoding="utf-8"))
        handler = next(
            node
            for node in tree.body
            if isinstance(node, ast.ClassDef) and node.name == "ProcessHandler"
        )
        method = next(
            node
            for node in handler.body
            if isinstance(node, ast.FunctionDef)
            and node.name == "_start_process_admitted"
        )
        calls = {
            (
                node.func.id
                if isinstance(node.func, ast.Name)
                else node.func.attr if isinstance(node.func, ast.Attribute) else ""
            )
            for node in ast.walk(method)
            if isinstance(node, ast.Call)
        }
        self.assertIn("validate_jellyplex_watched_config_file", calls)
        self.assertIn("build_jellyplex_watched_environment", calls)

    def test_pinned_update_paths_only_reinstall_the_reviewed_manual_release(self):
        tree = ast.parse((ROOT / "utils/auto_update.py").read_text(encoding="utf-8"))
        update_class = next(
            node
            for node in tree.body
            if isinstance(node, ast.ClassDef) and node.name == "Update"
        )
        methods = {
            node.name: node
            for node in update_class.body
            if isinstance(node, ast.FunctionDef)
        }
        manual_check = methods["_manual_check_jellyplex_watched"]
        manual_calls = {
            node.func.attr
            for node in ast.walk(manual_check)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        }
        self.assertIn("version_check", manual_calls)

        reinstall = methods["_update_jellyplex_watched"]
        install_call = next(
            node
            for node in ast.walk(reinstall)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "install_jellyplex_watched_runtime"
        )
        self.assertTrue(
            any(
                keyword.arg == "force"
                and isinstance(keyword.value, ast.Constant)
                and keyword.value.value is True
                for keyword in install_call.keywords
            )
        )
        self.assertIn(
            "JELLYPLEX_WATCHED_RELEASE_VERSION",
            {node.id for node in ast.walk(reinstall) if isinstance(node, ast.Name)},
        )

        dispatches = [
            node
            for node in ast.walk(update_class)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "_update_jellyplex_watched"
        ]
        self.assertGreaterEqual(len(dispatches), 2)


if __name__ == "__main__":
    unittest.main()
