"""Private persistent configuration and credentials for Autopulse."""

from __future__ import annotations

import os
import secrets
import stat
import tempfile
from pathlib import Path

from utils.private_files import atomic_write_private_text

AUTOPULSE_DEFAULT_CONFIG = """\
app:
  hostname: 127.0.0.1
  port: 2875
  database_url: sqlite:///config/autopulse/autopulse.db
  api_logging: false

auth:
  enabled: true
  username: admin
  # DUMB loads the password from /config/autopulse/auth-password.

opts:
  check_path: false

triggers: {}
targets: {}
webhooks: {}
"""


class AutopulseConfigurationError(RuntimeError):
    """Autopulse's private configuration cannot be prepared safely."""


def _write_private_text(
    path: Path,
    content: str,
    *,
    owner: tuple[int, int] | None = None,
) -> None:
    if os.name != "nt":
        atomic_write_private_text(path, content, owner=owner)
        return

    descriptor, temporary_name = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
        text=True,
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def autopulse_config_paths(config: dict) -> tuple[Path, Path, Path]:
    config_dir = Path(str(config.get("config_dir") or "/config/autopulse"))
    config_file = Path(str(config.get("config_file") or config_dir / "config.yaml"))
    if not config_dir.is_absolute() or not config_file.is_absolute():
        raise AutopulseConfigurationError("Autopulse config paths must be absolute.")
    if config_file.parent != config_dir:
        raise AutopulseConfigurationError(
            "Autopulse config_file must be inside config_dir."
        )
    return config_dir, config_file, config_dir / "auth-password"


def ensure_autopulse_config_dir(
    config: dict, owner: tuple[int, int] | None = None
) -> Path:
    config_dir, _config_file, _password_file = autopulse_config_paths(config)
    try:
        if config_dir.is_symlink():
            raise AutopulseConfigurationError(
                "Autopulse config_dir must not be a symbolic link."
            )
        config_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not config_dir.is_dir() or config_dir.is_symlink():
            raise AutopulseConfigurationError(
                "Autopulse config_dir must be a regular directory."
            )
        os.chmod(config_dir, stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR)
        if owner and os.name != "nt":
            os.chown(config_dir, owner[0], owner[1])
    except AutopulseConfigurationError:
        raise
    except OSError as error:
        raise AutopulseConfigurationError(
            "Unable to create or secure the Autopulse config directory."
        ) from error
    return config_dir


def _secure_regular_file(
    path: Path,
    *,
    owner: tuple[int, int] | None = None,
    read_content: bool = False,
) -> str:
    flags = os.O_RDONLY
    flags |= getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NONBLOCK", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    try:
        file_stat = os.fstat(descriptor)
        if not stat.S_ISREG(file_stat.st_mode) or file_stat.st_nlink != 1:
            raise AutopulseConfigurationError(
                "Autopulse private files must be regular files without hard links."
            )
        effective_uid = getattr(os, "geteuid", lambda: 0)()
        allowed_owners = {effective_uid, path.parent.stat().st_uid}
        if owner:
            allowed_owners.add(owner[0])
        if file_stat.st_uid not in allowed_owners:
            raise AutopulseConfigurationError(
                "Autopulse private file ownership is unexpected."
            )
        if hasattr(os, "fchmod") and os.name != "nt":
            os.fchmod(descriptor, 0o600)
        if owner and os.name != "nt" and file_stat.st_uid != owner[0]:
            if effective_uid != 0:
                raise AutopulseConfigurationError(
                    "Unable to assign the Autopulse private file to its service user."
                )
            os.fchown(descriptor, owner[0], owner[1])
        if not read_content:
            return ""
        if file_stat.st_size > 4096:
            raise AutopulseConfigurationError(
                "Autopulse password file exceeds the supported size."
            )
        content = os.read(descriptor, 4097).decode("utf-8")
        if not content.strip():
            raise AutopulseConfigurationError(
                "Autopulse password file is empty; it was not rotated."
            )
        return content
    except UnicodeDecodeError as error:
        raise AutopulseConfigurationError(
            "Autopulse password file is not valid UTF-8."
        ) from error
    finally:
        os.close(descriptor)


def ensure_autopulse_files(
    config: dict, owner: tuple[int, int] | None = None
) -> tuple[Path, Path]:
    """Create missing private files and preserve existing config and password."""
    config_dir = ensure_autopulse_config_dir(config, owner=owner)
    _config_dir, config_file, password_file = autopulse_config_paths(config)

    try:
        config_stat = config_file.lstat()
    except FileNotFoundError:
        _write_private_text(
            config_file,
            AUTOPULSE_DEFAULT_CONFIG,
            owner=owner,
        )
    else:
        if stat.S_ISLNK(config_stat.st_mode) or not stat.S_ISREG(config_stat.st_mode):
            raise AutopulseConfigurationError(
                "Autopulse config_file must be a regular file, not a link."
            )
        _secure_regular_file(config_file, owner=owner)

    try:
        password_stat = password_file.lstat()
    except FileNotFoundError:
        secret = secrets.token_urlsafe(48)
        _write_private_text(password_file, secret + "\n", owner=owner)
    else:
        if stat.S_ISLNK(password_stat.st_mode) or not stat.S_ISREG(
            password_stat.st_mode
        ):
            raise AutopulseConfigurationError(
                "Autopulse password file must be a regular file, not a link."
            )
        _secure_regular_file(password_file, owner=owner, read_content=True)

    return config_file, password_file
