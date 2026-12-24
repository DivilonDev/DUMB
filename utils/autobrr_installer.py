"""Pinned, checksum-verified installer for the optional Autobrr service."""

from __future__ import annotations

import os
import platform
import stat
from pathlib import Path

AUTOBRR_RELEASE_VERSION = "v1.94.0"
AUTOBRR_RELEASE_ASSETS = {
    "amd64": {
        "asset_arch": "linux_x86_64",
        "sha256": "d261e8eaefac90ce074a49cc4063353415ca576f8fa4ad26336ae650de1df44d",
    },
    "arm64": {
        "asset_arch": "linux_arm64",
        "sha256": "9161849f9f3c730d81bf35d97401c982d2ebdff1dd392c0082a61bf48fd34643",
    },
    "arm": {
        "asset_arch": "linux_arm",
        "sha256": "ee378e4ec46cbe3dc07e2541f460a37b4f4977f71ea5b7dfcafe8cb3e0e5a076",
    },
}


class AutobrrInstallError(RuntimeError):
    """Autobrr could not be installed with the pinned safe defaults."""


def autobrr_asset_for_platform(machine: str | None = None) -> dict:
    machine = (machine or platform.machine()).strip().lower()
    arch = {
        "x86_64": "amd64",
        "x64": "amd64",
        "amd64": "amd64",
        "aarch64": "arm64",
        "arm64": "arm64",
        "armv6l": "arm",
        "armv7l": "arm",
        "armv7": "arm",
        "armhf": "arm",
        "arm": "arm",
    }.get(machine)
    if not arch:
        raise AutobrrInstallError(
            f"Autobrr has no pinned Linux release asset for architecture {machine!r}."
        )
    return dict(AUTOBRR_RELEASE_ASSETS[arch])


def ensure_autobrr_config_dir(
    config: dict, owner: tuple[int, int] | None = None
) -> Path:
    """Secure Autobrr's private state directory without changing its contents."""
    config_dir = Path(str(config.get("config_dir") or "/config/autobrr"))
    if not config_dir.is_absolute():
        raise AutobrrInstallError("Autobrr config_dir must be an absolute path.")
    try:
        if config_dir.is_symlink():
            raise AutobrrInstallError("Autobrr config_dir must not be a symbolic link.")
        config_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not config_dir.is_dir() or config_dir.is_symlink():
            raise AutobrrInstallError("Autobrr config_dir must be a regular directory.")
        os.chmod(config_dir, stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR)
        if owner and os.name != "nt":
            os.chown(config_dir, owner[0], owner[1])
    except AutobrrInstallError:
        raise
    except OSError as error:
        raise AutobrrInstallError(
            "Unable to create or secure the Autobrr config directory."
        ) from error
    return config_dir


def install_autobrr_runtime(
    config: dict,
    downloader,
    force: bool = False,
    owner: tuple[int, int] | None = None,
) -> Path:
    """Install the exact official Linux asset and preserve Autobrr's state."""
    version = str(config.get("release_version") or "").strip()
    if version != AUTOBRR_RELEASE_VERSION:
        raise AutobrrInstallError(
            f"Only the pinned Autobrr release {AUTOBRR_RELEASE_VERSION} is supported."
        )
    asset = autobrr_asset_for_platform()
    runtime_dir = Path(str(config.get("runtime_dir") or "/opt/autobrr"))
    if not runtime_dir.is_absolute():
        raise AutobrrInstallError("Autobrr runtime_dir must be an absolute path.")
    binary = runtime_dir / "autobrr"
    marker = runtime_dir / "version.txt"

    installed_version = ""
    try:
        if marker.is_file() and not marker.is_symlink():
            installed_version = marker.read_text(encoding="ascii").strip()
    except OSError:
        installed_version = ""

    if (
        force
        or installed_version != version
        or not binary.is_file()
        or binary.is_symlink()
    ):
        runtime_dir.mkdir(parents=True, exist_ok=True)
        archive_name = (
            f"autobrr_{version.removeprefix('v')}_{asset['asset_arch']}.tar.gz"
        )
        success, error = downloader.download_release_version(
            process_name=str(config.get("process_name") or "Autobrr"),
            key="autobrr",
            repo_owner="autobrr",
            repo_name="autobrr",
            release_version=version,
            target_dir=str(runtime_dir),
            zip_folder_name=None,
            expected_sha256_override=asset["sha256"],
            cache_read=False,
            staging_validator=lambda staged: _validate_release_stage(staged),
        )
        if not success:
            raise AutobrrInstallError(f"Autobrr download failed: {error}")
        if not binary.is_file() or binary.is_symlink():
            raise AutobrrInstallError(
                f"The verified Autobrr asset did not contain {archive_name}'s binary."
            )
        try:
            binary.chmod(0o755)
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(version + "\n", encoding="ascii")
        except OSError as error:
            raise AutobrrInstallError(
                "Unable to finalize the Autobrr runtime marker."
            ) from error

    ensure_autobrr_config_dir(config, owner=owner)
    return binary


def _validate_release_stage(staged_dir) -> tuple[bool, str | None]:
    binary = Path(staged_dir) / "autobrr"
    if not binary.is_file() or binary.is_symlink():
        return False, "The release archive does not contain a regular autobrr binary."
    return True, None
