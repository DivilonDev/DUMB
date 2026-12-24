"""Pinned source/runtime installer for the optional JellyPlex-Watched service."""

from __future__ import annotations

import hashlib
import os
import stat
import tempfile
from pathlib import Path

from utils.jellyplex_watched_config import ensure_jellyplex_watched_config

JELLYPLEX_WATCHED_RELEASE_VERSION = "v9.1.0"
JELLYPLEX_WATCHED_COMMIT = "96a042b0563a397e47abd7ed7461bc5eae59a0aa"
JELLYPLEX_WATCHED_ARCHIVE_SHA256 = (
    "3baf7014932f27025210586b28b118df2fc64e0d26b83697b79bed0d36859a8a"
)
JELLYPLEX_WATCHED_UV_LOCK_SHA256 = (
    "127caa1a6e2e77e8bc2d7c5a43ef8512d0b4ee46345d369197729b54b8533a65"
)
JELLYPLEX_WATCHED_REQUIREMENTS_SHA256 = (
    "de3f3e7a16126a0271e77f7949c5708ca1965e9521bde70d14d2b04f21b3e331"
)
JELLYPLEX_WATCHED_SOURCE_URL = (
    "https://github.com/luigi311/JellyPlex-Watched/archive/"
    f"{JELLYPLEX_WATCHED_COMMIT}.zip"
)
JELLYPLEX_WATCHED_ARCHIVE_ROOT = f"JellyPlex-Watched-{JELLYPLEX_WATCHED_COMMIT}"


class JellyPlexWatchedInstallError(RuntimeError):
    """The pinned JellyPlex-Watched runtime could not be installed safely."""


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _regular_file(path: Path) -> bool:
    return path.is_file() and not path.is_symlink()


def _validate_source_tree(root: Path) -> tuple[bool, str | None]:
    required = (root / "main.py", root / "pyproject.toml", root / "uv.lock")
    if any(not _regular_file(path) for path in required):
        return False, "The pinned source archive is missing a required regular file."
    if not _regular_file(root / "src" / "main.py"):
        return False, "The pinned source archive is missing src/main.py."
    try:
        project = (root / "pyproject.toml").read_text(encoding="utf-8")
        if (
            'version = "9.1.0"' not in project
            or 'requires-python = ">=3.12"' not in project
        ):
            return False, "The pinned source archive has unexpected project metadata."
        if _sha256_file(root / "uv.lock") != JELLYPLEX_WATCHED_UV_LOCK_SHA256:
            return False, "The pinned source archive has an unexpected uv.lock digest."
    except (OSError, UnicodeError) as error:
        return False, f"Unable to validate the pinned source archive: {error}"
    return True, None


def _runtime_source_is_current(runtime_dir: Path) -> bool:
    marker = runtime_dir / "version.txt"
    commit_marker = runtime_dir / "source_commit.txt"
    try:
        if not _regular_file(marker) or not _regular_file(commit_marker):
            return False
        if (
            marker.read_text(encoding="ascii").strip()
            != JELLYPLEX_WATCHED_RELEASE_VERSION
        ):
            return False
        if (
            commit_marker.read_text(encoding="ascii").strip()
            != JELLYPLEX_WATCHED_COMMIT
        ):
            return False
    except (OSError, UnicodeError):
        return False
    return _validate_source_tree(runtime_dir)[0]


def _write_managed_file(path: Path, content: bytes, mode: int = 0o644) -> None:
    if path.is_symlink():
        raise JellyPlexWatchedInstallError(
            "A managed JellyPlex-Watched runtime file cannot be a symbolic link."
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary_name, mode)
        os.replace(temporary_name, path)
    except OSError:
        try:
            os.unlink(temporary_name)
        except OSError:
            pass
        raise


def _setup_python_environment(process_handler, runtime_dir: Path):
    """Use DUMB's common Python 3.12 venv installer for the pinned requirements."""
    from utils.setup import setup_python_environment

    return setup_python_environment(
        process_handler, "jellyplex_watched", str(runtime_dir)
    )


def install_jellyplex_watched_runtime(
    config: dict,
    process_handler,
    downloader,
    *,
    force: bool = False,
    owner: tuple[int, int] | None = None,
) -> Path:
    """Install verified source and locked requirements without touching state."""
    version = str(config.get("release_version") or "").strip()
    commit = str(config.get("commit_sha") or "").strip().lower()
    if version != JELLYPLEX_WATCHED_RELEASE_VERSION:
        raise JellyPlexWatchedInstallError(
            f"Only JellyPlex-Watched {JELLYPLEX_WATCHED_RELEASE_VERSION} is supported."
        )
    if commit != JELLYPLEX_WATCHED_COMMIT:
        raise JellyPlexWatchedInstallError(
            "JellyPlex-Watched must use the reviewed full source commit."
        )

    runtime_dir = Path(str(config.get("runtime_dir") or "/opt/jellyplex-watched"))
    if not runtime_dir.is_absolute() or runtime_dir.is_symlink():
        raise JellyPlexWatchedInstallError(
            "JellyPlex-Watched runtime_dir must be an absolute regular path."
        )
    try:
        runtime_dir.mkdir(parents=True, exist_ok=True)
        if runtime_dir.is_symlink() or not runtime_dir.is_dir():
            raise JellyPlexWatchedInstallError(
                "JellyPlex-Watched runtime_dir must be a regular directory."
            )
    except OSError as error:
        raise JellyPlexWatchedInstallError(
            "Unable to create the JellyPlex-Watched runtime directory."
        ) from error

    ensure_jellyplex_watched_config(config, owner=owner)
    requirements_source = Path(__file__).with_name("jellyplex_watched_requirements.txt")
    if not _regular_file(requirements_source):
        raise JellyPlexWatchedInstallError(
            "The pinned JellyPlex-Watched requirements manifest is missing."
        )
    requirements_content = requirements_source.read_bytes()
    if _sha256_file(requirements_source) != JELLYPLEX_WATCHED_REQUIREMENTS_SHA256:
        raise JellyPlexWatchedInstallError(
            "The pinned JellyPlex-Watched requirements manifest failed verification."
        )
    first_requirement_directive = next(
        (
            line.strip()
            for line in requirements_content.decode("utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ),
        "",
    )
    if first_requirement_directive != "--require-hashes":
        raise JellyPlexWatchedInstallError(
            "The JellyPlex-Watched requirements manifest must require hashes."
        )

    source_current = _runtime_source_is_current(runtime_dir)
    if force or not source_current:
        venv_dir = runtime_dir / "venv"
        if venv_dir.is_symlink():
            raise JellyPlexWatchedInstallError(
                "JellyPlex-Watched venv cannot be a symbolic link."
            )
        success, error = downloader.download_and_extract(
            JELLYPLEX_WATCHED_SOURCE_URL,
            str(runtime_dir),
            zip_folder_name=JELLYPLEX_WATCHED_ARCHIVE_ROOT,
            expected_sha256=JELLYPLEX_WATCHED_ARCHIVE_SHA256,
            cache_read=False,
            exclude_dirs=[str(venv_dir)],
            staging_validator=lambda staged: _validate_source_tree(Path(staged)),
        )
        if not success:
            raise JellyPlexWatchedInstallError(
                f"JellyPlex-Watched source download failed: {error}"
            )
        valid, reason = _validate_source_tree(runtime_dir)
        if not valid:
            raise JellyPlexWatchedInstallError(
                reason or "The installed JellyPlex-Watched source failed validation."
            )

    requirements_file = runtime_dir / "requirements.txt"
    existing_requirements_ok = False
    try:
        existing_requirements_ok = (
            _regular_file(requirements_file)
            and _sha256_file(requirements_file) == JELLYPLEX_WATCHED_REQUIREMENTS_SHA256
        )
    except OSError:
        existing_requirements_ok = False
    if not existing_requirements_ok:
        _write_managed_file(requirements_file, requirements_content)

    dependency_marker = runtime_dir / "requirements.sha256"
    marker_current = False
    try:
        marker_current = (
            _regular_file(dependency_marker)
            and dependency_marker.read_text(encoding="ascii").strip()
            == JELLYPLEX_WATCHED_REQUIREMENTS_SHA256
        )
    except (OSError, UnicodeError):
        marker_current = False
    venv_python = runtime_dir / "venv" / "bin" / "python"
    needs_python_setup = force or not marker_current or not _regular_file(venv_python)
    if needs_python_setup:
        success, error = _setup_python_environment(process_handler, runtime_dir)
        if not success:
            raise JellyPlexWatchedInstallError(
                f"JellyPlex-Watched Python environment setup failed: {error}"
            )
        if not _regular_file(venv_python):
            raise JellyPlexWatchedInstallError(
                "JellyPlex-Watched Python 3.12 environment was not created."
            )
        _write_managed_file(
            dependency_marker,
            (JELLYPLEX_WATCHED_REQUIREMENTS_SHA256 + "\n").encode("ascii"),
            mode=0o644,
        )

    _write_managed_file(
        runtime_dir / "source_commit.txt",
        (JELLYPLEX_WATCHED_COMMIT + "\n").encode("ascii"),
        mode=0o644,
    )
    _write_managed_file(
        runtime_dir / "version.txt",
        (JELLYPLEX_WATCHED_RELEASE_VERSION + "\n").encode("ascii"),
        mode=0o644,
    )
    return runtime_dir / "main.py"
