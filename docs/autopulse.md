# Autopulse

Autopulse receives events from media organizers such as Sonarr and Radarr, then
asks configured media servers to refresh the affected items. It can reduce
unnecessary full-library scans. It complements Kometa's scheduled metadata and
collection work.

## Enable and configure

Autopulse is disabled by default. Enable it from DUMB's optional services and
install it from the service controls. DUMB pins the official `v2.2.0` Linux
musl release, verifies the amd64 or arm64 archive SHA-256, and keeps the
application config and SQLite database in `/config/autopulse`.

DUMB creates `/config/autopulse/config.yaml` once. Add only the triggers,
targets, rewrites, and filters you need. The default `opts.check_path: false`
does not require a media mount. If you change it to `true`, mount only the
required paths read-only and ensure that your path rewrites match the paths
visible to Autopulse.

DUMB forces Basic Auth on, binds the listener to `127.0.0.1`, keeps API request
logging off, and synchronizes the process port with DUMB's reservation. The
service UI is not reachable through a direct published port. Sonarr, Radarr,
and Autopulse processes inside the DUMB container can use the loopback URLs
below. Services in another container or on another host cannot reach that
loopback address directly; expose the webhook through an intentional DUMB
Traefik route to `http://127.0.0.1:<reserved port>` and use the route URL from
those services. Do not publish Autopulse's port directly. Autopulse still
requires its Basic Auth credentials through the route.

## Configure Arr webhooks

DUMB creates a random Basic Auth password at
`/config/autopulse/auth-password` with private file permissions. It never
returns the password from the DUMB API, stores it in `dumb_config.json` or
`.env`, or puts it in the process environment. The process receives only the
path through Autopulse's `AUTOPULSE__AUTH__PASSWORD__FILE` setting.

Read the file inside the DUMB container with
`docker exec DUMB cat /config/autopulse/auth-password` (or read the same path
in a native installation). Enter `admin` as the username and the file content
as the password in the Sonarr/Radarr webhook's username/password fields. Keep
the terminal output private. Servarr's webhook integration supports POST and
Basic Auth username/password fields; Autopulse v2.2.0 expects those same
credentials on its trigger endpoint. Use the direct loopback URL below only
when the Arr service shares DUMB's network namespace. For other Arr instances,
use the intentional Traefik route URL instead.

```text
http://127.0.0.1:<reserved port>/triggers/sonarr
http://127.0.0.1:<reserved port>/triggers/radarr
```

Select import and upgrade events that include the final media path. Do not put
credentials in the webhook URL. DUMB does not import Arr API keys or target
tokens. Configure those manually in the private YAML file.

Review existing Sonarr/Radarr connections before adding the matching webhook.
Using native scan connections and Autopulse for the same events can cause
duplicate refreshes.

## State and updates

The YAML config, database, and password file persist under
`/config/autopulse`. DUMB preserves them on restarts and does not rotate the
password. Keep the directory private and include it in backups. If you
intentionally replace the password file, update every matching Arr webhook
before relying on notifications.

Autopulse's DUMB auto-update setting is disabled. Install and manual update
operations use the reviewed release pin and checksum; a future release needs a
new reviewed pin before DUMB can install it.

See the upstream [Autopulse README](https://github.com/dan-online/autopulse),
[release v2.2.0](https://github.com/dan-online/autopulse/releases/tag/v2.2.0),
and [MIT license](https://github.com/dan-online/autopulse/blob/v2.2.0/LICENSE).
The upstream source documents `__FILE` handling in
[`settings/mod.rs`](https://github.com/dan-online/autopulse/blob/v2.2.0/crates/service/src/settings/mod.rs)
and persistent SQLite path initialization in
[`conn.rs`](https://github.com/dan-online/autopulse/blob/v2.2.0/crates/database/src/conn.rs).
The matching Arr webhook fields are defined in the official
[Sonarr](https://github.com/Sonarr/Sonarr/blob/develop/src/NzbDrone.Core/Notifications/Webhook/WebhookSettings.cs)
and [Radarr](https://github.com/Radarr/Radarr/blob/develop/src/NzbDrone.Core/Notifications/Webhook/WebhookSettings.cs)
sources.
