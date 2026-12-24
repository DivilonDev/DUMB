# Autobrr

Autobrr monitors supported private tracker announce feeds and can run user
configured release actions. DUMB manages its optional process and the verified
upstream binary; Autobrr's filters, trackers and actions remain under your
control.

## Safe setup

Autobrr is disabled by default. Enable it from DUMB's optional services, then
install and start it from the service controls. DUMB stores Autobrr's state in
`/config/autobrr` on the persistent config volume and creates that directory
with owner-only permissions. Existing files in the directory are preserved.

On first start, add a trusted route in DUMB Traefik or Traefik Proxy Admin to
`http://127.0.0.1:<port>` inside the DUMB container if you want browser access.
DUMB does not create this route automatically; expose Traefik intentionally.
The default Autobrr port is `7474`; DUMB may reserve a different free port if
there is a collision. Autobrr binds to loopback by default. Its built-in
authentication stays enabled; complete Autobrr's own first-user registration
in its UI.

Add tracker credentials, download clients, filters and actions yourself in
Autobrr. Review each filter and action before enabling it. DUMB does not import
credentials from Prowlarr or qBittorrent, write Autobrr credentials into its
config, or enable any tracker action. DUMB's public service API exposes only
non-secret process settings; it does not return Autobrr's private state files.

## Runtime and release contract

DUMB is pinned to Autobrr `v1.94.0`. It selects the matching official Linux
`amd64`, `arm64` or 32-bit ARM tarball and checks its SHA-256 digest against the
reviewed digest published with that official release before extraction. Unsupported architectures
or a different release pin fail closed. Scheduled updates remain disabled;
the release pin and checksum must change together in a reviewed DUMB update.

Autobrr is licensed under [GPL-2.0-or-later](https://github.com/autobrr/autobrr/blob/master/LICENSE).
The upstream documentation covers [Linux installation](https://autobrr.com/installation/linux),
[configuration](https://autobrr.com/configuration/autobrr), and
[filters and actions](https://autobrr.com/filters/actions). The pinned build is
available from the [v1.94.0 release](https://github.com/autobrr/autobrr/releases/tag/v1.94.0).
