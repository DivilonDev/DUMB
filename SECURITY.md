# Security Policy

## Supported Versions

| Version/Branch | Supported |
| --- | --- |
| `master` | Yes |
| `dev` | Best effort |
| Older branches/tags | No |

## Reporting a Vulnerability

Please do not open public issues for security reports.

Use GitHub's private reporting flow:
1. Open the repository Security tab.
2. Click **Report a vulnerability**.
3. Include reproduction steps, impact, and affected version/branch.

If private reporting is unavailable, contact a maintainer directly and share details privately.

## Response Targets

- Initial triage response: within 7 days.
- Status update after validation: within 14 days.
- Fix timeline depends on severity, exploitability, and release risk.

## Scope

This policy covers the DUMB backend codebase and repository workflows. Related projects (like `dmbdb`) may have separate policies.

## Local password hashes

New and changed DUMB local account passwords use Argon2id. Existing bcrypt
hashes in `users.json` remain valid and continue to use bcrypt's historical
72-byte input limit. DUMB does not silently upgrade these hashes after login:
an old bcrypt hash cannot distinguish the original password from a different
password with the same first 72 UTF-8 bytes. An authenticated user can replace
their password through `POST /api/auth/password`, which asks for the current
password again and stores the new password as Argon2id. The operation revokes
existing local access and refresh tokens. Legacy bcrypt accounts cannot use the
self-service endpoint because its 72-byte equivalence makes that reauthentication
ambiguous. A host operator can reset a local account safely from the container
shell with:

```sh
docker compose exec -it DUMB python /scripts/reset_user_password.py USERNAME
```

The script prompts for the new password without putting it in process arguments
and increments the account's token version. Restart DUMB after the reset so its
in-memory authentication config uses the new hash and rejects existing local
tokens:

```sh
docker compose restart DUMB
```

Password hashing and verification are limited to two concurrent Argon2id
operations per process; when both slots are busy, authentication returns HTTP
503 with `Retry-After`. In hybrid mode, an authenticated OIDC session must also
provide the current local password to use the self-service endpoint.
Password hashes created for managed Authelia users remain bcrypt because
Authelia's user database expects that format.

## External Arr connection storage

External Arr API keys are retained in the controller's private
setup input files under `/config/.dumb-setup`. DUMB validates the directory as
controller-owned with mode `0700` and writes each setup record atomically with
mode `0600`; these files are not encrypted at rest. The active external-service
registry stores only stable IDs and references to those existing private setup
records, so it does not duplicate API keys.

The external Arr status endpoint performs read-only system-status requests to
the previously registered endpoint through DUMB's bounded API client. It does
not accept a URL from the browser and does not return the endpoint, API key,
response body, or raw connection error. Stable IDs that contain their API key
are rejected because the ID is included in the dashboard response. Disconnecting
an external service removes DUMB's local registry reference only; it does not
contact or change the remote installation.

## Reviewing automated maintenance tickets

Keep scanner output private. The linked Actions run identifies the failed
check and, for published images, the exact platform digest. The tracking
issue is not a place to paste diagnostics. Leave it open for the next
successful scheduled check and maintenance reconciliation.

- Workflow audit: in a disposable, trusted checkout of the affected repository,
  run `SECURITY_DETAILS=1 bash scripts/security-checks.sh audit`. The scheduled
  scan uses a read-only GitHub token for advisory lookups. Without `GH_TOKEN`
  the local audit is offline. Never give a token to code from a fork.
- Image scan: use the Trivy version pinned in the
  [image scan workflow](.github/workflows/image-scan.yml). Set `ARCH` and
  `IMAGE` to the architecture and complete digest reference from the job
  summary, not a moving tag. This reads layers without starting the image.

  ```sh
  trivy image --image-src remote --platform "linux/$ARCH" \
    --scanners vuln --severity HIGH,CRITICAL --ignore-unfixed "$IMAGE"
  ```

The first image pass has no inventory exclusions. Only when the sole finding
is a known pip vendor inventory attribution, with independently patched
installations in every expected environment, may the workflow run a second
pass on the same digest without the four vendor inventory files. It still
scans the installed code and package metadata. A failed confirmation, changed
inventory, actual affected installation or any other finding requires review.
