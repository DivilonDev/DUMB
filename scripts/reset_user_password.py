#!/usr/bin/env python3
"""Reset a DUMB local account password from the container's trusted shell."""

from __future__ import annotations

import argparse
import getpass
import sys
from typing import Optional

from utils.auth import MAX_PASSWORD_BYTES, password_byte_length
from utils.auth_config import AuthConfigManager


def reset_password(
    username: str, new_password: str, config_path: Optional[str] = None
) -> None:
    """Set a local account password without placing it in process arguments."""
    if len(new_password) < 8:
        raise ValueError("Password must be at least 8 characters long")
    try:
        byte_length = password_byte_length(new_password)
    except (TypeError, ValueError) as exc:
        raise ValueError("Password must contain valid Unicode text") from exc
    if byte_length > MAX_PASSWORD_BYTES:
        raise ValueError(f"Password cannot exceed {MAX_PASSWORD_BYTES} UTF-8 bytes")

    manager = AuthConfigManager(config_path)
    if not manager.update_user_password(username, new_password):
        raise ValueError(f"No local account named {username!r} exists")


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("username", help="local DUMB username to reset")
    args = parser.parse_args(argv)

    new_password = getpass.getpass("New DUMB password: ")
    confirmation = getpass.getpass("Confirm new DUMB password: ")
    if new_password != confirmation:
        print("Passwords do not match", file=sys.stderr)
        return 2

    try:
        reset_password(args.username, new_password)
    except (OSError, ValueError) as exc:
        print(f"Password reset failed: {exc}", file=sys.stderr)
        return 1

    print(f"Password reset for local account {args.username!r}.")
    print("Existing local access and refresh tokens have been revoked.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
