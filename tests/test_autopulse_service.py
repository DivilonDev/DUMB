"""Autopulse release, private-state, and runtime boundary contracts."""

from __future__ import annotations

import ast
import copy
import json
import os
from contextlib import nullcontext
from pathlib import Path
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from jsonschema import ValidationError, validate

from utils.arrangement_catalog import OPTIONAL_KEYS, docs_url, service_roles
from utils.autopulse_config import (
    AutopulseConfigurationError,
    ensure_autopulse_files,
)
from utils.autopulse_installer import (
    AUTOPULSE_RELEASE_ASSETS,
    AUTOPULSE_RELEASE_VERSION,
    AutopulseInstallError,
    autopulse_asset_for_platform,
    install_autopulse_runtime,
)
from utils.autopulse_runtime import build_autopulse_environment

ROOT = Path(__file__).resolve().parents[1]


def _load_class_methods(source_path, source_class, names, namespace):
    tree = ast.parse(Path(source_path).read_text(encoding="utf-8"))
    original = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == source_class
    )
    methods = [
        node
        for node in original.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name in names
    ]
    harness = ast.ClassDef(
        name="Harness",
        bases=[],
        keywords=[],
        body=methods,
        decorator_list=[],
    )
    module = ast.Module(body=[harness], type_ignores=[])
    exec(  # noqa: S102 - methods are loaded from this repository's checked-in source.
        compile(ast.fix_missing_locations(module), str(source_path), "exec"),
        namespace,
    )
    return namespace["Harness"]


class AutopulseServiceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="dumb-autopulse-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        defaults = json.loads((ROOT / "utils/dumb_config.json").read_text())
        self.config = copy.deepcopy(defaults["autopulse"])
        self.config.update(
            runtime_dir=str(self.root / "runtime"),
            config_dir=str(self.root / "state"),
            config_file=str(self.root / "state" / "config.yaml"),
        )

    def test_defaults_are_disabled_pinned_and_reject_environment_overrides(self):
        defaults = json.loads((ROOT / "utils/dumb_config.json").read_text())
        schema = json.loads((ROOT / "utils/dumb_config_schema.json").read_text())
        service_schema = schema["properties"]["autopulse"]
        validate(defaults, schema)
        validate(defaults["autopulse"], service_schema)

        service = defaults["autopulse"]
        self.assertFalse(service["enabled"])
        self.assertFalse(service["auto_update"])
        self.assertEqual(service["release_version"], AUTOPULSE_RELEASE_VERSION)
        self.assertEqual(service["command"][-2:], ["--config", service["config_file"]])
        self.assertEqual(service_schema["properties"]["env"]["const"], {})
        self.assertIn("autopulse", OPTIONAL_KEYS)
        self.assertEqual(service_roles("autopulse")[0]["key"], "media-scan-automation")
        self.assertEqual(
            docs_url("autopulse"), "https://github.com/dan-online/autopulse"
        )

        for secret_field in ("password", "auth_password", "api_key", "token"):
            self.assertNotIn(secret_field, service)
        with self.assertRaises(ValidationError):
            validate(
                {**self.config, "env": {"AUTOPULSE__AUTH__PASSWORD": "secret"}},
                service_schema,
            )

    def test_platform_assets_are_limited_to_pinned_verified_musl_archives(self):
        self.assertEqual(
            autopulse_asset_for_platform("x86_64"),
            AUTOPULSE_RELEASE_ASSETS["amd64"],
        )
        self.assertEqual(
            autopulse_asset_for_platform("aarch64"),
            AUTOPULSE_RELEASE_ASSETS["arm64"],
        )
        self.assertEqual(
            AUTOPULSE_RELEASE_ASSETS["amd64"]["sha256"],
            "4987a38f402237eb34974f6a086373a489cef443f1542160505e30203e2d1d3e",
        )
        self.assertEqual(
            AUTOPULSE_RELEASE_ASSETS["arm64"]["sha256"],
            "4984e9f4aeb27a8b4806fd5eb86201ba0d647807d0341282a776c041d5a3a99f",
        )
        with self.assertRaises(AutopulseInstallError):
            autopulse_asset_for_platform("riscv64")

    def test_setup_creates_private_files_once_and_preserves_existing_state(self):
        config_file, password_file = ensure_autopulse_files(self.config)
        generated_config = config_file.read_text(encoding="utf-8")
        generated_password = password_file.read_text(encoding="utf-8")
        self.assertNotIn("password:", generated_config.lower())
        self.assertIn("hostname: 127.0.0.1", generated_config)
        self.assertIn(
            "database_url: sqlite:///config/autopulse/autopulse.db", generated_config
        )
        self.assertIn("api_logging: false", generated_config)
        self.assertTrue(generated_password.strip())
        self.assertGreaterEqual(len(generated_password.strip()), 48)

        database = Path(self.config["config_dir"]) / "autopulse.db"
        database.write_bytes(b"persistent sqlite fixture")
        config_file.write_text(
            "# operator configuration\ntriggers:\n  radarr:\n    type: radarr\n",
            encoding="utf-8",
        )
        edited_config = config_file.read_bytes()
        ensure_autopulse_files(self.config)

        self.assertEqual(config_file.read_bytes(), edited_config)
        self.assertEqual(password_file.read_text(encoding="utf-8"), generated_password)
        self.assertEqual(database.read_bytes(), b"persistent sqlite fixture")
        if os.name != "nt":
            state = Path(self.config["config_dir"])
            self.assertEqual(state.stat().st_mode & 0o777, 0o700)
            self.assertEqual(config_file.stat().st_mode & 0o777, 0o600)
            self.assertEqual(password_file.stat().st_mode & 0o777, 0o600)

    def test_setup_rejects_symlinked_config_or_secret_without_rotation(self):
        config_dir = Path(self.config["config_dir"])
        config_dir.mkdir()
        config_file = config_dir / "config.yaml"
        config_file.write_text("targets: {}\n", encoding="utf-8")
        password_file = config_dir / "auth-password"
        password_file.write_text("stable-secret\n", encoding="utf-8")

        if hasattr(os, "symlink"):
            linked = self.root / "linked-password"
            try:
                password_file.unlink()
                os.symlink(self.root / "missing-secret", linked)
                os.symlink(linked, password_file)
            except OSError:
                self.skipTest("Symbolic links are unavailable in this environment.")
            with self.assertRaises(AutopulseConfigurationError):
                ensure_autopulse_files(self.config)
        else:
            self.skipTest("Symbolic links are unavailable in this environment.")

    def test_install_checks_exact_digest_and_keeps_database_and_credentials(self):
        state = Path(self.config["config_dir"])
        state.mkdir()
        existing_db = state / "autopulse.db"
        existing_db.write_bytes(b"keep the database")
        existing_password = state / "auth-password"
        existing_password.write_text("existing-stable-secret\n", encoding="utf-8")
        existing_config = state / "config.yaml"
        existing_config.write_text(
            "# preserve manual config\ntargets: {}\n", encoding="utf-8"
        )

        class Download:
            kwargs = None

            def download_release_version(self, **kwargs):
                self.kwargs = kwargs
                target = Path(kwargs["target_dir"])
                target.mkdir(parents=True, exist_ok=True)
                (target / "autopulse").write_bytes(b"fixture binary")
                return True, None

        downloader = Download()
        with patch("utils.autopulse_installer.platform.machine", return_value="x86_64"):
            binary = install_autopulse_runtime(self.config, downloader, force=True)

        self.assertTrue(binary.is_file())
        self.assertTrue(os.access(binary, os.X_OK))
        self.assertEqual(existing_db.read_bytes(), b"keep the database")
        self.assertEqual(
            existing_password.read_text(encoding="utf-8"), "existing-stable-secret\n"
        )
        self.assertEqual(
            existing_config.read_text(encoding="utf-8"),
            "# preserve manual config\ntargets: {}\n",
        )
        self.assertEqual(downloader.kwargs["key"], "autopulse")
        self.assertEqual(
            downloader.kwargs["release_version"], AUTOPULSE_RELEASE_VERSION
        )
        self.assertEqual(
            downloader.kwargs["expected_sha256_override"],
            AUTOPULSE_RELEASE_ASSETS["amd64"]["sha256"],
        )
        self.assertFalse(downloader.kwargs["cache_read"])
        self.assertTrue((Path(self.config["runtime_dir"]) / "version.txt").is_file())

    def test_installer_rejects_a_floating_release(self):
        self.config["release_version"] = "latest"
        with self.assertRaisesRegex(AutopulseInstallError, "pinned Autopulse release"):
            install_autopulse_runtime(self.config, Mock())

    def test_installer_rejects_symlinked_runtime_marker(self):
        runtime = Path(self.config["runtime_dir"])
        runtime.mkdir()
        outside_marker = self.root / "outside-version.txt"
        outside_marker.write_text("unmodified\n", encoding="ascii")
        try:
            (runtime / "version.txt").symlink_to(outside_marker)
        except OSError:
            self.skipTest("Symbolic links are unavailable in this environment.")

        with patch("utils.autopulse_installer.platform.machine", return_value="x86_64"):
            with self.assertRaisesRegex(AutopulseInstallError, "must not be symlinks"):
                install_autopulse_runtime(self.config, Mock(), force=True)
        self.assertEqual(outside_marker.read_text(encoding="ascii"), "unmodified\n")

    def test_runtime_environment_filters_secrets_and_tracks_reserved_port(self):
        _config_file, password_file = ensure_autopulse_files(self.config)
        secret = password_file.read_text(encoding="utf-8").strip()
        environment = build_autopulse_environment(
            {
                "PATH": "/bin",
                "AUTOPULSE__AUTH__PASSWORD": secret,
                "AUTOPULSE__APP__HOSTNAME": "0.0.0.0",
                "AUTOPULSE__AUTH__ENABLED": "false",
                "AUTOPULSE__APP__API_LOGGING": "true",
            },
            {**self.config, "port": 2876},
        )
        self.assertEqual(environment["PATH"], "/bin")
        self.assertEqual(environment["AUTOPULSE__APP__HOSTNAME"], "127.0.0.1")
        self.assertEqual(environment["AUTOPULSE__APP__PORT"], "2876")
        self.assertEqual(environment["AUTOPULSE__AUTH__ENABLED"], "true")
        self.assertEqual(environment["AUTOPULSE__APP__API_LOGGING"], "false")
        self.assertEqual(
            environment["AUTOPULSE__APP__DATABASE_URL"],
            f"sqlite://{(Path(self.config['config_dir']) / 'autopulse.db').as_posix()}",
        )
        self.assertEqual(
            environment["AUTOPULSE__AUTH__PASSWORD__FILE"], str(password_file)
        )
        self.assertNotIn("AUTOPULSE__AUTH__PASSWORD", environment)
        self.assertNotIn(secret, repr(environment))

    def test_runtime_environment_fails_closed_for_missing_private_files_and_bad_ports(
        self,
    ):
        with self.assertRaisesRegex(ValueError, "explicit private config"):
            build_autopulse_environment({}, self.config)
        ensure_autopulse_files(self.config)
        with self.assertRaisesRegex(ValueError, "port"):
            build_autopulse_environment({}, {**self.config, "port": 0})

        password_file = Path(self.config["config_dir"]) / "auth-password"
        password_file.unlink()
        with self.assertRaisesRegex(ValueError, "authentication file"):
            build_autopulse_environment({}, self.config)

    def test_api_projections_remove_autopulse_environment_values(self):
        process_source = (ROOT / "api/routers/process.py").read_text(encoding="utf-8")
        process_tree = ast.parse(process_source)
        public_config = next(
            node
            for node in process_tree.body
            if isinstance(node, ast.FunctionDef)
            and node.name == "_public_service_config"
        )
        process_namespace = {}
        exec(  # noqa: S102 - source is this repository's checked-in function.
            compile(
                ast.Module(body=[public_config], type_ignores=[]),
                "process.py",
                "exec",
            ),
            process_namespace,
        )
        canary = "AUTOPULSE-API-REDACTION-CANARY-2026"
        returned = process_namespace["_public_service_config"](
            "autopulse",
            {"enabled": True, "env": {"AUTOPULSE__AUTH__PASSWORD": canary}},
        )
        self.assertEqual(returned["env"], {})
        self.assertNotIn(canary, repr(returned))

        config_source = (ROOT / "api/routers/config.py").read_text(encoding="utf-8")
        config_tree = ast.parse(config_source)
        redact = next(
            node
            for node in config_tree.body
            if isinstance(node, ast.FunctionDef)
            and node.name == "_redact_notification_secrets"
        )
        config_namespace = {"copy": copy, "Dict": dict, "Any": object}
        exec(  # noqa: S102 - source is this repository's checked-in function.
            compile(ast.Module(body=[redact], type_ignores=[]), "config.py", "exec"),
            config_namespace,
        )
        global_response = config_namespace["_redact_notification_secrets"](
            {"autopulse": {"env": {"AUTOPULSE__AUTH__PASSWORD": canary}}}
        )
        self.assertEqual(global_response["autopulse"]["env"], {})
        self.assertNotIn(canary, repr(global_response))

    def test_catalog_and_startup_register_autopulse_as_optional(self):
        process_tree = ast.parse(
            (ROOT / "api/routers/process.py").read_text(encoding="utf-8")
        )
        assignments = {
            target.id: ast.literal_eval(node.value)
            for node in process_tree.body
            if isinstance(node, ast.Assign)
            for target in node.targets
            if isinstance(target, ast.Name)
            and target.id
            in {
                "OPTIONAL_SERVICES",
                "DEFAULT_SERVICE_PORTS",
                "OPTIONAL_POST_CORE",
            }
        }
        self.assertEqual(assignments["OPTIONAL_SERVICES"]["autopulse"], "Autopulse")
        self.assertEqual(assignments["DEFAULT_SERVICE_PORTS"]["autopulse"], 2875)
        self.assertIn("autopulse", assignments["OPTIONAL_POST_CORE"])

        main_tree = ast.parse((ROOT / "main.py").read_text(encoding="utf-8"))
        grouped = next(
            node
            for node in ast.walk(main_tree)
            if isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "grouped_keys"
                for target in node.targets
            )
        )
        self.assertIn("autopulse", ast.literal_eval(grouped.value))

    def test_manual_update_status_uses_only_the_reviewed_release(self):
        versions = Mock()
        versions.return_value.version_check.return_value = ("v2.1.0", None)
        update_class = _load_class_methods(
            ROOT / "utils/auto_update.py",
            "Update",
            {"_manual_check_autopulse"},
            {
                "AUTOPULSE_RELEASE_VERSION": AUTOPULSE_RELEASE_VERSION,
                "Versions": versions,
            },
        )
        updater = update_class()
        result = updater._manual_check_autopulse(
            "Autopulse", self.config, None, 123, True, 24, "04:00", 456
        )
        self.assertEqual(result["status"], "update_available")
        self.assertEqual(result["available_version"], AUTOPULSE_RELEASE_VERSION)
        self.assertFalse(result["auto_update_enabled"])


if __name__ == "__main__":
    unittest.main()
