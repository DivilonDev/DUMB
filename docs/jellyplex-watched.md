# JellyPlex-Watched

JellyPlex-Watched can copy watched, in-progress, and view-date history between
Plex, Jellyfin, and Emby. DUMB runs it as an optional background process. It
does not add a web listener, published port, sidecar container, or container
privilege.

DUMB pins the official `v9.1.0` source tag at commit
`96a042b0563a397e47abd7ed7461bc5eae59a0aa`. The source archive is checked
against its reviewed SHA-256. Runtime dependencies are exported from that
release's `uv.lock` with `uv 0.13.5`; DUMB installs the resulting pinned,
hashed requirements with pip hash checking. Automatic updates are disabled.

## Safe setup

1. Enable JellyPlex-Watched in DUMB's optional services and install it.
2. Edit `/config/jellyplex-watched/config.yaml`. DUMB creates a private
   no-credential template with `dryrun: true` and no configured servers.
3. Add at least two Plex, Jellyfin, or Emby server definitions and their API
   credentials. DUMB does not copy tokens or settings from other services.
4. Review the `sync_to` direction on every server. A server pushes history to
   the names in its list; a two-way relationship must be listed in both
   directions. Review user and library mappings as well.
5. Start the service while **Write sync** is disabled. Read the dry-run output
   and confirm the intended users, libraries, and directions.
6. Enable **Write sync** in DUMB settings only after that review. DUMB then
   supplies the upstream `JPW_DRYRUN=false` override. Turning the setting off
   forces `JPW_DRYRUN=true` even if the YAML or another environment file says
   otherwise.

The YAML file is stored as plaintext because that is JellyPlex-Watched's
configuration format. DUMB restricts its directory and file to the configured
container user (`0700` directory and `0600` YAML file), preserves an existing
file during setup and reinstalls, and never returns its contents from the
service API. Protect DUMB's `/config` backups accordingly.

The first install has no server credentials and therefore cannot sync anything.
Startup is blocked until at least two server entries are present. Editing YAML
requires restarting the service because upstream loads settings at startup.
Changing **Write sync** through DUMB requires a persistent save. If the worker is
running, DUMB confirms it stopped before starting it again through the normal
updater path, so the new `JPW_DRYRUN` value reaches the replacement process. If
the same save disables the service, DUMB stops the worker and leaves it stopped
instead of letting the updater start it again. A failed transition to write mode
restores the previous setting and leaves the worker stopped; a failed restart in
dry-run mode keeps writes disabled and reports that the worker needs a manual
start.

## Logs and troubleshooting

- DUMB's process log: `/log/jellyplex-watched-process.log`
- JellyPlex-Watched's application log: `/log/jellyplex-watched-service.log`
- Persistent mark state: `/config/jellyplex-watched/mark.log`
- Configuration: `/config/jellyplex-watched/config.yaml`

Process health means the worker is running; it does not guarantee the latest
sync succeeded. Review the application log for connection, matching, or
configuration errors. Check endpoint reachability from the DUMB container and
verify that the configured server names exactly match names used by mappings
and `sync_to` entries. Use a Plex client token created through the upstream
login flow, not the Plex Media Server's own `PlexOnlineToken`.

The integration follows the upstream [JellyPlex-Watched documentation and
release notes](https://github.com/luigi311/JellyPlex-Watched), including its
[sample configuration](https://github.com/luigi311/JellyPlex-Watched/blob/v9.1.0/sample.config.yaml).
