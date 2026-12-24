"""Safe runtime environment for the managed Autobrr process."""

from __future__ import annotations


def build_autobrr_environment(environment: dict, config: dict) -> dict[str, str]:
    """Keep inherited or configured Autobrr secrets out of DUMB's process env.

    Autobrr owns its account, tracker and action settings in its private state
    directory. DUMB supplies only a loopback listener and its reserved port.
    """
    result = {
        str(key): str(value)
        for key, value in (environment or {}).items()
        if not str(key).upper().startswith("AUTOBRR__")
    }
    port = config.get("port", 7474)
    if isinstance(port, bool):
        raise ValueError("Autobrr port must be between 1 and 65535.")
    try:
        port = int(port)
    except (TypeError, ValueError) as error:
        raise ValueError("Autobrr port must be between 1 and 65535.") from error
    if not 1 <= port <= 65535:
        raise ValueError("Autobrr port must be between 1 and 65535.")
    result["AUTOBRR__HOST"] = "127.0.0.1"
    result["AUTOBRR__PORT"] = str(port)
    return result
