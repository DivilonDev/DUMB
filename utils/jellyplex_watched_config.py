"""Private configuration and write-safety controls for JellyPlex-Watched."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import yaml

DEFAULT_JELLYPLEX_WATCHED_CONFIG = """# Configure at least two servers before starting JellyPlex-Watched.
# DUMB starts in dry-run mode. Enable write sync in DUMB only after reviewing
# every server direction, user mapping, and library mapping below.
dryrun: true
debug_level: INFO
run_only_once: false
sleep_duration: 3600
log_file: /log/jellyplex-watched-service.log
mark_file: /config/jellyplex-watched/mark.log
request_timeout: 300
max_threads: 1
generate_guids: true
generate_locations: true
blacklist_users: []
whitelist_users: []
blacklist_libraries: []
whitelist_libraries: []
blacklist_library_types: [music, photos]
whitelist_library_types: [movie, show, movies, tvshows]
plex: []
jellyfin: []
emby: []
user_mappings: []
library_mappings: []
user_sync_rules: []
library_sync_rules: []
"""

_SAFE_PARENT_ENV = frozenset(
    {"PATH", "HOME", "TMP", "TMPDIR", "TEMP", "LANG", "LC_ALL", "TZ"}
)
_SERVER_KEYS = ("plex", "jellyfin", "emby")
MAX_JELLYPLEX_CONFIG_BYTES = 1024 * 1024


class JellyPlexWatchedConfigurationError(ValueError):
    """A safe JellyPlex-Watched configuration could not be prepared."""


def jellyplex_watched_config_path(config: dict) -> Path:
    """Return the configured YAML path, confined to its private state folder."""
    config_dir = Path(str(config.get("config_dir") or "/config/jellyplex-watched"))
    config_file = Path(str(config.get("config_file") or config_dir / "config.yaml"))
    if not config_dir.is_absolute() or not config_file.is_absolute():
        raise JellyPlexWatchedConfigurationError(
            "JellyPlex-Watched config paths must be absolute."
        )
    if config_dir.is_symlink() or config_file.is_symlink():
        raise JellyPlexWatchedConfigurationError(
            "JellyPlex-Watched config paths cannot be symbolic links."
        )
    try:
        if config_file.parent.resolve(strict=False) != config_dir.resolve(strict=False):
            raise JellyPlexWatchedConfigurationError(
                "JellyPlex-Watched config_file must stay inside config_dir."
            )
    except OSError as error:
        raise JellyPlexWatchedConfigurationError(
            "Unable to resolve the JellyPlex-Watched config path."
        ) from error
    return config_file


def ensure_jellyplex_watched_config(
    config: dict, owner: tuple[int, int] | None = None
) -> Path:
    """Create a no-credential dry-run template once and protect the YAML file."""
    config_file = jellyplex_watched_config_path(config)
    config_dir = config_file.parent
    try:
        config_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        if config_dir.is_symlink() or not config_dir.is_dir():
            raise JellyPlexWatchedConfigurationError(
                "JellyPlex-Watched config_dir must be a regular directory."
            )
        os.chmod(config_dir, stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR)
        if owner and os.name != "nt":
            os.chown(config_dir, owner[0], owner[1])

        if config_file.exists():
            if config_file.is_symlink() or not config_file.is_file():
                raise JellyPlexWatchedConfigurationError(
                    "JellyPlex-Watched config_file must be a regular file."
                )
        else:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            if hasattr(os, "O_NOFOLLOW"):
                flags |= os.O_NOFOLLOW
            try:
                descriptor = os.open(
                    config_file,
                    flags,
                    stat.S_IRUSR | stat.S_IWUSR,
                )
            except FileExistsError:
                descriptor = None
            if descriptor is not None:
                with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                    handle.write(DEFAULT_JELLYPLEX_WATCHED_CONFIG)
                    handle.flush()
                    os.fsync(handle.fileno())
        os.chmod(config_file, stat.S_IRUSR | stat.S_IWUSR)
        if owner and os.name != "nt":
            os.chown(config_file, owner[0], owner[1])
    except JellyPlexWatchedConfigurationError:
        raise
    except OSError as error:
        raise JellyPlexWatchedConfigurationError(
            "Unable to create or secure the JellyPlex-Watched config file."
        ) from error
    return config_file


def validate_jellyplex_watched_config_file(config: dict) -> Path:
    """Validate file shape and require two server definitions without echoing it."""
    config_file = jellyplex_watched_config_path(config)
    try:
        if not config_file.is_file() or config_file.is_symlink():
            raise JellyPlexWatchedConfigurationError(
                "JellyPlex-Watched config.yaml is missing or unsafe."
            )
        if config_file.stat().st_size > MAX_JELLYPLEX_CONFIG_BYTES:
            raise JellyPlexWatchedConfigurationError(
                "JellyPlex-Watched config.yaml is larger than 1 MiB."
            )
        data = yaml.safe_load(config_file.read_text(encoding="utf-8"))
    except JellyPlexWatchedConfigurationError:
        raise
    except (OSError, UnicodeError, yaml.YAMLError) as error:
        raise JellyPlexWatchedConfigurationError(
            "JellyPlex-Watched config.yaml cannot be read as safe YAML."
        ) from error

    if not isinstance(data, dict):
        raise JellyPlexWatchedConfigurationError(
            "JellyPlex-Watched config.yaml must contain a YAML object."
        )
    configured_servers = 0
    for key in _SERVER_KEYS:
        entries = data.get(key, [])
        if entries is None:
            continue
        if not isinstance(entries, list) or any(
            not isinstance(entry, dict) for entry in entries
        ):
            raise JellyPlexWatchedConfigurationError(
                f"JellyPlex-Watched {key} servers must be a list of objects."
            )
        configured_servers += len(entries)
    if configured_servers < 2:
        raise JellyPlexWatchedConfigurationError(
            "Configure at least two Plex, Jellyfin, or Emby servers before starting JellyPlex-Watched."
        )
    return config_file


def build_jellyplex_watched_environment(environment: dict, config: dict) -> dict:
    """Pass only safe runtime variables and force dry-run unless explicitly opted in."""
    write_sync_enabled = config.get("write_sync_enabled", False)
    if type(write_sync_enabled) is not bool:
        raise JellyPlexWatchedConfigurationError(
            "JellyPlex-Watched write_sync_enabled must be a boolean."
        )

    result = {
        str(key): str(value)
        for key, value in (environment or {}).items()
        if str(key).upper() in _SAFE_PARENT_ENV
    }
    result["PYTHONUNBUFFERED"] = "1"
    result["YAML_FILE"] = str(jellyplex_watched_config_path(config))
    result["JPW_DRYRUN"] = "false" if write_sync_enabled else "true"
    return result
