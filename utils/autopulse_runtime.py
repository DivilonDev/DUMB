"""Runtime environment boundary for the managed Autopulse process."""

from __future__ import annotations

from pathlib import Path


def build_autopulse_environment(environment: dict, config: dict) -> dict[str, str]:
    """Discard inherited Autopulse overrides and inject only safe managed values."""
    result = {
        str(key): str(value)
        for key, value in (environment or {}).items()
        if not str(key).upper().startswith("AUTOPULSE__")
    }
    port = config.get("port", 2875)
    if isinstance(port, bool):
        raise ValueError("Autopulse port must be between 1 and 65535.")
    try:
        port = int(port)
    except (TypeError, ValueError) as error:
        raise ValueError("Autopulse port must be between 1 and 65535.") from error
    if not 1 <= port <= 65535:
        raise ValueError("Autopulse port must be between 1 and 65535.")

    config_dir = Path(str(config.get("config_dir") or "/config/autopulse"))
    config_file = Path(str(config.get("config_file") or config_dir / "config.yaml"))
    password_file = config_dir / "auth-password"
    if (
        not config_dir.is_absolute()
        or not config_file.is_absolute()
        or config_file.parent != config_dir
        or config_file.is_symlink()
        or not config_file.is_file()
    ):
        raise ValueError("Autopulse requires its explicit private config file.")
    if password_file.is_symlink() or not password_file.is_file():
        raise ValueError("Autopulse private authentication file is missing.")

    result.update(
        {
            "AUTOPULSE__APP__HOSTNAME": "127.0.0.1",
            "AUTOPULSE__APP__PORT": str(port),
            "AUTOPULSE__APP__DATABASE_URL": (
                f"sqlite://{(config_dir / 'autopulse.db').as_posix()}"
            ),
            "AUTOPULSE__APP__API_LOGGING": "false",
            "AUTOPULSE__AUTH__ENABLED": "true",
            "AUTOPULSE__AUTH__PASSWORD__FILE": str(password_file),
        }
    )
    return result
