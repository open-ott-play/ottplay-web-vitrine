# here.now rollback runbook

Use this runbook for an emergency whole-site rollback of the public player site.
The guarded helper restores an earlier here.now version, then verifies that the
live owner copy of `.herenow/proxy.json` still matches the reviewed manifest in
`static/.herenow/proxy.json`. It does not publish, rebuild or modify the
reviewed source tree.

The helper is dry-run by default. Nothing is restored unless `--apply` is
explicitly supplied.

## Before starting

- Stop competing publishers and confirm no here.now publication is in flight.
- Use a here.now owner API key for workspace `ottplay` through
  `HERENOW_API_KEY` or `~/.herenow/credentials`. Never pass a key on the
  command line or paste it into logs.
- Save the current owner metadata, version history, live inventory and the
  displaced version's receipt so a further recovery remains possible.
- Review the target version in [here.now version history](https://here.now/docs#versions).
  A restore event (`restoredFromVersionId` is set) cannot itself be restored;
  choose an earlier content version instead.

The deployed site is `liminal-sketch-vv8r` in workspace `ottplay`:

```bash
curl --disable --tlsv1.2 --proto '=https' --ciphers 'DEFAULT:@SECLEVEL=2' -sS \
  -H "Authorization: Bearer $HERENOW_API_KEY" \
  -H "X-HereNow-Account: ottplay" \
  https://here.now/api/v1/publish/liminal-sketch-vv8r/versions
```

Do not print the API key. The helper makes all owner requests itself and rejects
redirects so credentials cannot be forwarded to another host.

## 1. Preflight (read-only)

Substitute the reviewed current version and earlier target version:

```bash
python3 scripts/rollback_herenow.py \
  --workspace ottplay \
  --slug liminal-sketch-vv8r \
  --expected-version <CURRENT_VERSION_ID> \
  --target-version <EARLIER_VERSION_ID>
```

The preflight only performs `GET` requests. It fails closed unless:

- the owner metadata names this slug and reports `currentVersionId` equal to
  `--expected-version`;
- `pendingVersionId` is present and null;
- the target appears exactly once in retained version history and is not a
  restore event or already current.

The JSON result reports `applied: false`, the target source and timestamp, and
the reviewed proxy manifest size and SHA-256 that will be expected after the
restore.

## 2. Apply the rollback

After reviewing the preflight result and confirming the intended target:

```bash
python3 scripts/rollback_herenow.py \
  --workspace ottplay \
  --slug liminal-sketch-vv8r \
  --expected-version <CURRENT_VERSION_ID> \
  --target-version <EARLIER_VERSION_ID> \
  --apply
```

The helper then:

1. Repeats the metadata and version-history preflight.
2. Calls the here.now owner restore endpoint for the target version and requires
   a successful response naming this slug and the target as
   `currentVersionId`.
3. Reads the live owner file `.herenow/proxy.json` and requires its bytes to
   match the SHA-256 of `static/.herenow/proxy.json` (and, when supplied, its
   `X-HereNow-Version` header to name the target version).
4. If verification fails, automatically restores the original
   `--expected-version` and exits non-zero. If that automatic restore also
   fails, the live site may remain on the target; stop and recover through the
   owner version controls.

The successful result is JSON with `applied: true` and
`verifiedProxySha256`. It does not include credentials or response bodies.
Restoring keeps the current access mode, password and domains, but it is a
whole-site change: it can revert player, EPG and proxy assets and omit URLs
added by later releases.

## 3. Verify the live site

After the helper succeeds:

- Confirm the live owner metadata reports the target as `currentVersionId` and
  has no pending publication.
- Confirm the live inventory contains the expected hosted profile and
  `.herenow/proxy.json` hash recorded by the helper.
- Reload affected test players and repeat discovery, playback, EPG and SWOP
  acceptance. Run `python3 scripts/check-hosted-profile.py <release-stage>`
  against the matching staged release when one is available.
- Keep the displaced version receipt and the helper output with the incident
  record so a further rollback or forward correction is possible.

Do not claim a catalog rollback also rolls back the separate controller. For a
catalog-only mistake, prefer a forward correction with a normal reviewed
publication as described in the [Home discovery runbook](home-control-discovery.md#roll-back-safely).
