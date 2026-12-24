"""Optional Autobrr lifecycle, release and secret-boundary contracts."""

import ast
import copy
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from contextlib import nullcontext

from jsonschema import ValidationError, validate

from utils.autobrr_config import build_autobrr_environment
from utils.autobrr_installer import (
    AUTOBRR_RELEASE_ASSETS,
    AUTOBRR_RELEASE_VERSION,
    AutobrrInstallError,
    autobrr_asset_for_platform,
    ensure_autobrr_config_dir,
    install_autobrr_runtime,
)
from utils.arrangement_catalog import (
    MANUAL_TASKS,
    OPTIONAL_KEYS,
    docs_url,
    service_roles,
)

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


class AutobrrServiceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="dumb-autobrr-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        defaults = json.loads((ROOT / "utils/dumb_config.json").read_text())
        self.config = copy.deepcopy(defaults["autobrr"])
        self.config.update(
            runtime_dir=str(self.root / "runtime"),
            config_dir=str(self.root / "state"),
        )

    def test_defaults_validate_and_keep_service_optional(self):
        defaults = json.loads((ROOT / "utils/dumb_config.json").read_text())
        schema = json.loads((ROOT / "utils/dumb_config_schema.json").read_text())
        validate(defaults, schema)
        validate(defaults["autobrr"], schema["properties"]["autobrr"])
        self.assertFalse(defaults["autobrr"]["enabled"])
        self.assertFalse(defaults["autobrr"]["auto_update"])
        self.assertEqual(defaults["autobrr"]["release_version"], "v1.94.0")
        self.assertEqual(defaults["autobrr"]["port"], 7474)
        self.assertEqual(
            schema["properties"]["autobrr"]["properties"]["env"]["const"], {}
        )
        for secret_field in (
            "api_key",
            "tracker_password",
            "client_secret",
            "oidc_client_secret",
        ):
            self.assertNotIn(secret_field, defaults["autobrr"])
        with self.assertRaises(ValidationError):
            validate(
                {**self.config, "env": {"AUTOBRR__OIDC_CLIENT_SECRET": "secret"}},
                schema["properties"]["autobrr"],
            )
        self.assertIn("autobrr", OPTIONAL_KEYS)
        self.assertEqual(service_roles("autobrr")[0]["key"], "tracker-automation")
        self.assertEqual(docs_url("autobrr"), "https://autobrr.com/")
        self.assertEqual(MANUAL_TASKS["autobrr"][0][0], "tracker_filters")
        process_tree = ast.parse(
            (ROOT / "api/routers/process.py").read_text(encoding="utf-8")
        )
        assignments = {
            target.id: ast.literal_eval(node.value)
            for node in process_tree.body
            if isinstance(node, ast.Assign)
            for target in node.targets
            if isinstance(target, ast.Name)
            and target.id in {"OPTIONAL_SERVICES", "DEFAULT_SERVICE_PORTS"}
        }
        self.assertEqual(assignments["OPTIONAL_SERVICES"]["autobrr"], "Autobrr")
        self.assertEqual(assignments["DEFAULT_SERVICE_PORTS"]["autobrr"], 7474)

    def test_platform_assets_are_pinned_to_official_checksums(self):
        self.assertEqual(
            autobrr_asset_for_platform("x86_64"),
            {
                **AUTOBRR_RELEASE_ASSETS["amd64"],
                "asset_arch": "linux_x86_64",
            },
        )
        self.assertEqual(
            autobrr_asset_for_platform("aarch64"), AUTOBRR_RELEASE_ASSETS["arm64"]
        )
        self.assertEqual(
            autobrr_asset_for_platform("armv7l"), AUTOBRR_RELEASE_ASSETS["arm"]
        )
        self.assertEqual(
            AUTOBRR_RELEASE_ASSETS["amd64"]["sha256"],
            "d261e8eaefac90ce074a49cc4063353415ca576f8fa4ad26336ae650de1df44d",
        )
        with self.assertRaises(AutobrrInstallError):
            autobrr_asset_for_platform("riscv64")

    def test_install_checks_digest_preserves_state_and_creates_private_directory(self):
        state = Path(self.config["config_dir"])
        state.mkdir()
        existing = state / "operator-state.db"
        existing.write_bytes(b"preserve this existing state")

        class Download:
            kwargs = None

            def download_release_version(self, **kwargs):
                self.kwargs = kwargs
                target = Path(kwargs["target_dir"])
                target.mkdir(parents=True, exist_ok=True)
                (target / "autobrr").write_bytes(b"fixture binary")
                (target / "autobrrctl").write_bytes(b"fixture cli")
                return True, None

        downloader = Download()
        with patch("utils.autobrr_installer.platform.machine", return_value="x86_64"):
            binary = install_autobrr_runtime(self.config, downloader, force=True)

        self.assertTrue(binary.is_file())
        self.assertTrue(os.access(binary, os.X_OK))
        self.assertEqual(existing.read_bytes(), b"preserve this existing state")
        self.assertFalse((state / "config.toml").exists())
        self.assertEqual(downloader.kwargs["key"], "autobrr")
        self.assertEqual(downloader.kwargs["release_version"], AUTOBRR_RELEASE_VERSION)
        self.assertEqual(downloader.kwargs["zip_folder_name"], None)
        self.assertFalse(downloader.kwargs["cache_read"])
        self.assertEqual(
            downloader.kwargs["expected_sha256_override"],
            AUTOBRR_RELEASE_ASSETS["amd64"]["sha256"],
        )
        if os.name != "nt":
            self.assertEqual(state.stat().st_mode & 0o777, 0o700)

    def test_pinned_release_and_private_directory_reject_unsafe_values(self):
        self.config["release_version"] = "latest"
        with self.assertRaisesRegex(AutobrrInstallError, "pinned Autobrr release"):
            install_autobrr_runtime(self.config, Mock())

        self.config["release_version"] = AUTOBRR_RELEASE_VERSION
        self.config["config_dir"] = "relative/state"
        with self.assertRaisesRegex(AutobrrInstallError, "absolute path"):
            ensure_autobrr_config_dir(self.config)

    def test_version_reader_uses_managed_runtime_marker(self):
        runtime = Path(self.config["runtime_dir"])
        runtime.mkdir()
        (runtime / "version.txt").write_text(AUTOBRR_RELEASE_VERSION, encoding="ascii")
        manager = SimpleNamespace(get_instance=lambda *_args: self.config)
        version_method_class = _load_class_methods(
            ROOT / "utils/versions.py",
            "Versions",
            {"version_check"},
            {"CONFIG_MANAGER": manager, "os": os},
        )
        version, error = version_method_class().version_check(
            "Autobrr", None, "autobrr"
        )
        self.assertIsNone(error)
        self.assertEqual(version, AUTOBRR_RELEASE_VERSION)

    def test_manual_update_status_compares_only_the_reviewed_pin(self):
        versions = Mock()
        versions.return_value.version_check.return_value = ("v1.93.0", None)
        update_class = _load_class_methods(
            ROOT / "utils/auto_update.py",
            "Update",
            {"_manual_check_autobrr"},
            {"AUTOBRR_RELEASE_VERSION": AUTOBRR_RELEASE_VERSION, "Versions": versions},
        )
        payload = update_class()._manual_check_autobrr(
            "Autobrr", self.config, "release", 123, True, 24, "04:00", 456
        )
        self.assertEqual(payload["status"], "blocked")
        self.assertEqual(payload["available_version"], AUTOBRR_RELEASE_VERSION)
        self.assertFalse(payload["auto_update_enabled"])
        self.assertFalse(payload["configured_target_installed"])

    def test_manual_update_installs_the_pin_without_following_latest(self):
        versions = Mock()
        versions.return_value.version_check.return_value = ("v1.93.0", None)
        install = Mock()
        manager = SimpleNamespace(
            get=lambda key, default=None: {"puid": 1000, "pgid": 1000}.get(key, default)
        )
        update_class = _load_class_methods(
            ROOT / "utils/auto_update.py",
            "Update",
            {"_update_autobrr"},
            {
                "AUTOBRR_RELEASE_VERSION": AUTOBRR_RELEASE_VERSION,
                "AutobrrInstallError": AutobrrInstallError,
                "Versions": versions,
                "CONFIG_MANAGER": manager,
                "_get_install_lock": lambda _key: nullcontext(),
                "install_autobrr_runtime": install,
                "configure_project": Mock(return_value=(True, None)),
            },
        )
        updater = update_class()
        updater.process_handler = SimpleNamespace(
            process_names={},
            setup_tracker=set(),
            setup_tracker_lock=threading.Lock(),
        )
        updater.downloader = Mock()
        updater.start_process = Mock(return_value=(object(), None))
        updater.stop_process = Mock()
        success, message = updater._update_autobrr(
            "Autobrr", self.config, "autobrr", None
        )
        self.assertTrue(success, message)
        self.assertEqual(
            install.call_args.args[0]["release_version"], AUTOBRR_RELEASE_VERSION
        )
        self.assertTrue(install.call_args.kwargs["force"])
        updater.start_process.assert_called_once()

    def test_runtime_environment_discards_autobrr_secrets_and_forces_loopback(self):
        secret = "autobrr-test-secret"
        environment = build_autobrr_environment(
            {
                "PATH": "/bin",
                "AUTOBRR__OIDC_CLIENT_SECRET": secret,
                "AUTOBRR__AUTH_DISABLED": "true",
                "AUTOBRR__POSTGRES_PASS": secret,
            },
            {"port": 7482},
        )
        self.assertEqual(environment["PATH"], "/bin")
        self.assertEqual(environment["AUTOBRR__HOST"], "127.0.0.1")
        self.assertEqual(environment["AUTOBRR__PORT"], "7482")
        self.assertNotIn("AUTOBRR__OIDC_CLIENT_SECRET", environment)
        self.assertNotIn("AUTOBRR__AUTH_DISABLED", environment)
        self.assertNotIn("AUTOBRR__POSTGRES_PASS", environment)
        self.assertNotIn(secret, repr(environment))
        with self.assertRaisesRegex(ValueError, "port"):
            build_autobrr_environment({}, {"port": 0})

    def test_process_api_projection_drops_any_unexpected_environment_values(self):
        process_source = (ROOT / "api/routers/process.py").read_text(encoding="utf-8")
        tree = ast.parse(process_source)
        function = next(
            node
            for node in tree.body
            if isinstance(node, ast.FunctionDef)
            and node.name == "_public_service_config"
        )
        namespace = {}
        exec(  # noqa: S102 - the AST comes from this repository's checked-in source.
            compile(ast.Module(body=[function], type_ignores=[]), "process.py", "exec"),
            namespace,
        )
        secret = "api-test-secret"
        returned = namespace["_public_service_config"](
            "autobrr", {"enabled": True, "env": {"AUTOBRR__OIDC_CLIENT_SECRET": secret}}
        )
        self.assertEqual(returned["env"], {})
        self.assertNotIn(secret, repr(returned))

        config_source = (ROOT / "api/routers/config.py").read_text(encoding="utf-8")
        config_tree = ast.parse(config_source)
        redact = next(
            node
            for node in config_tree.body
            if isinstance(node, ast.FunctionDef)
            and node.name == "_redact_notification_secrets"
        )
        config_namespace = {"copy": copy, "Dict": dict, "Any": object}
        exec(  # noqa: S102 - the AST comes from this repository's checked-in source.
            compile(ast.Module(body=[redact], type_ignores=[]), "config.py", "exec"),
            config_namespace,
        )
        global_response = config_namespace["_redact_notification_secrets"](
            {"autobrr": {"env": {"AUTOBRR__POSTGRES_PASS": secret}}}
        )
        self.assertEqual(global_response["autobrr"]["env"], {})
        self.assertNotIn(secret, repr(global_response))

    def test_startup_logging_and_shutdown_registries_include_autobrr(self):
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
        self.assertIn("autobrr", ast.literal_eval(grouped.value))

        source = (ROOT / "utils/processes.py").read_text(encoding="utf-8")
        self.assertIn('"autobrr",', source)
        process_tree = ast.parse(source)
        shutdown_tiers = []
        for node in ast.walk(process_tree):
            if not isinstance(node, ast.Tuple):
                continue
            try:
                value = ast.literal_eval(node)
            except (TypeError, ValueError):
                continue
            if isinstance(value, tuple):
                shutdown_tiers.append(value)
        self.assertTrue(
            any("autobrr" in tier and "sabnzbd" in tier for tier in shutdown_tiers)
        )


if __name__ == "__main__":
    unittest.main()
