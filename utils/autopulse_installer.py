"""Pinned, checksum-verified installer for the optional Autopulse service."""

from __future__ import annotations

import os
import platform
from pathlib import Path

from utils.autopulse_config import (
    AutopulseConfigurationError,
    ensure_autopulse_files,
)

AUTOPULSE_RELEASE_VERSION = "v2.2.0"
AUTOPULSE_RELEASE_ASSETS = {
    "amd64": {
        "asset_arch": "x86_64-unknown-linux-musl",
        "asset_name": "autopulse-x86_64-unknown-linux-musl.tar.gz",
        "sha256": "4987a38f402237eb34974f6a086373a489cef443f1542160505e30203e2d1d3e",
    },
    "arm64": {
        "asset_arch": "aarch64-unknown-linux-musl",
        "asset_name": "autopulse-aarch64-unknown-linux-musl.tar.gz",
        "sha256": "4984e9f4aeb27a8b4806fd5eb86201ba0d647807d0341282a776c041d5a3a99f",
    },
}


class AutopulseInstallError(RuntimeError):
    """Autopulse could not be installed with the reviewed release pin."""


def autopulse_asset_for_platform(machine: str | None = None) -> dict:
    machine = (machine or platform.machine()).strip().lower()
    arch = {
        "x86_64": "amd64",
        "x64": "amd64",
        "amd64": "amd64",
        "aarch64": "arm64",
        "arm64": "arm64",
    }.get(machine)
    if not arch:
        raise AutopulseInstallError(
            f"Autopulse has no pinned Linux release asset for architecture {machine!r}."
        )
    return dict(AUTOPULSE_RELEASE_ASSETS[arch])


def install_autopulse_runtime(
    config: dict,
    downloader,
    force: bool = False,
    owner: tuple[int, int] | None = None,
) -> Path:
    """Install the exact official binary and provision state without rotation."""
    version = str(config.get("release_version") or "").strip()
    if version != AUTOPULSE_RELEASE_VERSION:
        raise AutopulseInstallError(
            f"Only the pinned Autopulse release {AUTOPULSE_RELEASE_VERSION} is supported."
        )
    asset = autopulse_asset_for_platform()
    runtime_dir = Path(str(config.get("runtime_dir") or "/opt/autopulse"))
    if not runtime_dir.is_absolute():
        raise AutopulseInstallError("Autopulse runtime_dir must be an absolute path.")
    if runtime_dir.is_symlink():
        raise AutopulseInstallError("Autopulse runtime_dir must not be a symlink.")
    if runtime_dir.exists() and not runtime_dir.is_dir():
        raise AutopulseInstallError("Autopulse runtime_dir must be a directory.")
    binary = runtime_dir / "autopulse"
    marker = runtime_dir / "version.txt"
    if binary.is_symlink() or marker.is_symlink():
        raise AutopulseInstallError(
            "Autopulse runtime binary and version marker must not be symlinks."
        )

    installed_version = ""
    try:
        if marker.is_file() and not marker.is_symlink():
            installed_version = marker.read_text(encoding="ascii").strip()
    except OSError:
        installed_version = ""

    if force or installed_version != version or not binary.is_file():
        runtime_dir.mkdir(parents=True, exist_ok=True)
        success, error = downloader.download_release_version(
            process_name=str(config.get("process_name") or "Autopulse"),
            key="autopulse",
            repo_owner="dan-online",
            repo_name="autopulse",
            release_version=version,
            target_dir=str(runtime_dir),
            zip_folder_name=None,
            expected_sha256_override=asset["sha256"],
            cache_read=False,
            staging_validator=_validate_release_stage,
        )
        if not success:
            raise AutopulseInstallError(f"Autopulse download failed: {error}")
        if not binary.is_file() or binary.is_symlink():
            raise AutopulseInstallError(
                "The verified Autopulse archive did not contain a regular binary."
            )
        try:
            binary.chmod(0o755)
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text(version + "\n", encoding="ascii")
        except OSError as error:
            raise AutopulseInstallError(
                "Unable to finalize the Autopulse runtime marker."
            ) from error

    try:
        ensure_autopulse_files(config, owner=owner)
    except (AutopulseConfigurationError, OSError) as error:
        raise AutopulseInstallError(str(error)) from error
    if owner and os.name != "nt":
        try:
            os.chown(binary, owner[0], owner[1])
            os.chown(marker, owner[0], owner[1])
        except OSError as error:
            raise AutopulseInstallError(
                "Unable to assign the Autopulse runtime to its service user."
            ) from error
    return binary


def _validate_release_stage(staged_dir) -> tuple[bool, str | None]:
    binary = Path(staged_dir) / "autopulse"
    if not binary.is_file() or binary.is_symlink():
        return False, "The release archive does not contain a regular autopulse binary."
    return True, None
