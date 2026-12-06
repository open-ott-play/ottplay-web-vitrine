# CI and deployment

The validation policy is defined in `.release-policy.json`. Documentation-only
changes skip application checks. Source, configuration and workflow changes run
`.github/workflows/validate.yml` and
`.github/workflows/workflow-validation.yml`; missing or failed required checks
fail `CI gate`. Manual and scheduled validation run the full configured checks.

## Local checks

Use Python 3.12+, actionlint 1.7.12 and Node.js for JavaScript validation.
Network operations additionally require the verified
[host TLS profiles](security-design.md#host-tls-profile):

```sh
python3 -m pip install --require-hashes --only-binary=:all: -r .github/requirements-workflow-contracts.txt
bash scripts/ci.sh
GH_HOST=github.com GODEBUG=fips140=on python3 scripts/release.py status
```

Request or inspect hosted validation:

```sh
gh workflow run quality-gate.yml
gh run list --workflow quality-gate.yml
```

These checks cover the repository's syntax and workflow contracts. The publish
workflow additionally runs [staged browser acceptance](browser-acceptance.md):
five targets for beta, all 35 targets for stable staging. Its `qualify_only` input
runs this acceptance without requesting production approval or publishing.
Browser acceptance receives the exact prepared artifact that the protected
production job later verifies and publishes.

## Publishing the player

This repository publishes an existing independently accepted OttPlay FOSS web
bundle; it never builds application packages. For stable, run `publish-herenow.yml`
manually from the default branch with `release_channel=stable`, an exact stable
`vX.Y.Z` player tag, `expected_version_id` from the reviewed current production
owner inventory, and `manifest_sha256` from
the independently accepted release manifest receipt. Acceptance must have matched that
manifest byte for byte to the immutable GitHub Actions `release-evidence` ZIP and
verified the ZIP digest. A compact stable envelope is accepted too: the workflow
authenticates the retained RC it references and requires the exact projection of
the shipped payloads. Do not derive this input from a fresh mutable stable
download. Verify the run title's exact tag, full digest and expected live version before approving the
protected `production` environment.

The workflow checks the raw manifest against the accepted digest before fetching
the distribution, then verifies release metadata, the source run's latest
successful attempt, Release gate and distribution SHA-256 before extraction.
A compact stable envelope (`schema: 2`, `kind: rc-payloads-v1`) is accepted only
by downloading the retained RC it references, matching the referenced manifest
digest, and recomputing the exact projection of its shipped payloads; then the
same run, Release gate and payload checks use the RC provenance. It rechecks the source run before staging. A legitimate RC retry is supported;
the manifest must identify its current successful attempt. The publishing job
does not download cross-repository Actions artifacts or need another token.
Configure the production
publishing credentials described in the [README](../README.md#secrets--never-commit).

Preparation also verifies the repository-owned `static/demo/` against
`demo-media.json` and adds the MP4, HLS playlist and all HLS segments to `dist/demo/`.
The upstream player archive intentionally omits these shared media files.
Because a here.now update replaces the complete site, the publishing wrapper
rechecks the staged demo and refuses missing or changed files before publishing.
An upstream archive containing `/demo/` fails preparation and requires an
explicit reconciliation. See [demo media maintenance](demo-media.md).

Release events and `repository_dispatch` do not publish the site. In a fresh
checkout, `python3 scripts/prepare-dist.py vX.Y.Z "$ACCEPTED_MANIFEST_SHA256"` verifies and stages the selected
bundle in `dist/` without publishing.

### Explicit qualified beta deployment

When the requested delivery is beta plus site deployment, select
`release_channel=beta` and the exact already-published `vX.Y.Z-beta.N` tag. This
publishes that beta's existing bytes without creating an RC, stable tag or build.
The default remains stable; each channel rejects tags from the other channel,
and RC, nightly, alpha and noncanonical beta tags are rejected.

Before dispatch, independent local acceptance must validate the actual source,
current successful source run and attempt, exact frozen plan, source policy,
published asset inventory, web archive and build metadata. It must also download
the source run's unique immutable `release-evidence` Actions artifact, verify the
API ZIP digest and prove its manifest bytes equal the published raw manifest.
Use that accepted raw manifest SHA-256 as the workflow input, never a digest
calculated only from a fresh mutable release download. Keep the accepted raw
manifest, ZIP, web archive and receipts, and run preview/browser acceptance on the
publication copy described below before approving production. The production
reviewer must
bind the exact beta tag, full digest and owner version in
`Publish <tag> · <digest> · from <version>` to those
receipts. A successful beta build alone is not deployment acceptance.

The protected job preserves this privilege boundary: it does not gain a
cross-repository Actions artifact token or download the evidence ZIP itself.
It checks the trusted digest before using the manifest, requires a published
beta prerelease and matching canonical beta plan, and compares the embedded
policy to the exact source Git blob. Qualification blockers must be empty.
The source must be a successful `main` push or manual release-pipeline run in
the upstream repository, with its current attempt and an explicit successful
Release gate. The job verifies the complete public release-asset inventory,
API digests and downloaded web SHA-256, and checks the full beta version,
source revision and player digest in `build-info.json`. It rechecks the source
run, tag, release and asset identities before staging. No version metadata or
upstream JavaScript is rewritten. The usual demo, MSX, hosted-profile, runtime
graph, Site Data and proxy guards still run.

For a staging-only check in a fresh checkout, use
`python3 scripts/prepare-dist.py "$ACCEPTED_BETA_TAG" "$ACCEPTED_BETA_MANIFEST_SHA256" beta`.
The ordinary RC/stable acceptance helpers are intentionally insufficient for
this path: their manifest and source-event rules differ. Use a separately
reviewed beta acceptance/approval receipt; never forge a stable-promotion receipt
or relabel beta evidence as RC evidence.

The publisher is pinned to
`heredotnow/skill@8cf033ed53b82c0c67b16359c8c431f99e111d04`. For local publishing,
clone that repository into `.ci-tools/herenow`, check out this exact commit and
use `scripts/publish-herenow.sh`. The wrapper rejects a different or modified
publisher revision. It also requires an active OpenSSL 3 curl backend, enforces
TLS 1.2+ and security level 2+, and ignores `.curlrc` only for its own commands.
See the [publisher transport profile](security-design.md#publisher-transport)
before local publishing, including how to select a stricter policy. Local checks
use this checkout for offline request-contract tests and real loopback TLS tests;
they use synthetic credentials and never access a live site.

Every existing-site update requires `HERENOW_EXPECTED_VERSION` (the workflow's
`expected_version_id`) and rejects `OVERWRITE`. Obtain the version together with
the current file inventory through the authenticated owner API, reconcile it
with the accepted production receipt, and retain that receipt for approval.
Do not automatically fetch and accept a newer version during publishing.

Existing-site updates preserve immutable runtime URLs used by already-open tabs.
The wrapper first runs the unchanged strict checks against the accepted stock
`dist/`. It then creates a private publication copy, reads the authenticated owner
inventory at exactly the reviewed version, and retains every existing
`hosted-runtime/<digest>/` graph. It never edits the stock stage or replaces a
new-release file. The current release still selects its normal canonical graph.

Each retained graph must contain exactly the seven reviewed runtime paths. Owner
sizes and SHA-256 hashes must match the downloaded bytes; JavaScript MIME types
must match the pinned publisher. The directory name must match the canonical graph hash or the previously deployed
sorted-path variant. Worker import rules still apply. Owner reads reject redirects
and pending publications, and recheck the version and inventory before the copy
is accepted. A timed-out owner GET is retried at most twice after 0.25 and 0.5
seconds, retaining the same URL, authorization and 30-second socket timeout.
Each attempt starts from byte zero; partial bodies are discarded. HTTP errors,
redirects, TLS failures and all byte/hash/version mismatches are never retried.
Any live demo, MSX, `.herenow/` or `local/swop.json` inventory, size,
hash or MIME difference from the stock stage stops publication for reconciliation.
The final copy must contain exactly the unchanged stock tree plus these attested
additions. Receipts are evidence outputs, never an input that grants exceptions.

For local browser acceptance, construct the same copy without publishing:

```sh
python3 scripts/retain_runtime.py ./dist ../publication-copy \
  --receipt ../publication-retention.json \
  --workspace ottplay --slug liminal-sketch-vv8r \
  --expected-version "$REVIEWED_PRODUCTION_VERSION_ID"
```

Use new output paths outside `dist/`; the receipt also stays outside the publication
copy. The command needs owner credentials and makes only authenticated GETs. Keep
its receipt (owner identity, graph/file hashes, exact union and final tree digest)
with browser/cache acceptance. Preview this copy and compare the complete deployed
inventory with it after publishing. The wrapper reconstructs the same copy before
its CAS update and removes its temporary copy, receipt and publisher state afterward.
The strict `swop.py --runtime` command continues to accept only the stock stage.

The final union of retained and new stock runtime graphs is bounded at 32 graphs,
2 MB per graph file, 8 MB per graph and 32 MB total. A graph present in both is
counted once. These limits are checked before downloading or writing graph files.
Exceeding a limit fails closed; it never silently prunes an old URL. Any
future removal or changed publication controls requires a separate reviewed
reconciliation, not an overwrite flag.

The EPG VPC cutover is one such source-pinned reconciliation. Only
`.herenow/proxy.json` may move from the accepted 805-byte manifest with SHA-256
`87550dd655328bc6673319ad08e02bd7522b2578a9e41cd38699ea82f9832c94`
at owner version `01M4DM24AZAX3JM60BTX7E2T5V` to the reviewed 853-byte manifest
`95c077854bc77bdcab4b0c5956e7d3675b5571d2dfb314c222f6e8a789135798`.
The change replaces only the two EPG upstream addresses. The wrapper verifies
the predecessor's actual owner bytes and retains all other protected files.
It records this transition in `changedPublicationControls`, separately from
`protectedFiles`. An already migrated owner uses ordinary exact preservation.
Any other version, byte identity, MIME type or additional control change fails;
there is no user-supplied exception file or general migration switch. The usual
owner-version comparison also guards finalization. If another publication moves
the live version before this cutover, stop and review a new source-pinned plan.

The hosted-control route addition is pinned to reviewed owner version
`01M5TYPGY49B67T3QAW261838X`, which published player `1.1.60-beta.13`.
Its 19 protected entries are unchanged from the previous accepted owner;
the proxy predecessor remains exactly 853 bytes with SHA-256
`95c077854bc77bdcab4b0c5956e7d3675b5571d2dfb314c222f6e8a789135798`.
Only the reviewed 1149-byte proxy with SHA-256
`b6d6f3efd4620a2a83f15775266bc6ef5bad824a2fa32752f6c4853174ca2329`
may replace it. The older owner version and unrelated versions are rejected,
even if their proxy bytes match. All other protected entries must remain exact.

The native-discovery route addition is separately pinned to owner version
`01M6HME985RD3JN6T1X5BH0JDG`. Only the 2217-byte proxy manifest with SHA-256
`edba89271adfc29cc9a3ab8b2efa274269c739fb06729e89b6749bb637735294`
may change to the 2509-byte manifest with SHA-256
`1db5fd88531bf0e6844c99ba5dd4fcd8f2b6b843c408ff5d6c4e6a45571ca625`.
It adds only the exact public `GET /ott-control/api/discovery` route. Existing
device transport, EPG, VPortal, Stalker and Site Data configuration stay unchanged.
The updated catalog names the canonical API, while old fingerprinted catalogs
remain retained. The publication workflow checks the canonical discovery JSON
before publishing and the public discovery entry point afterward.

A second source-pinned reconciliation corrects legacy demo MIME metadata at
owner version `01M5NVXM5S6GNY3RFA11WGRJ3H`: `demo/pattern.m3u8` changes from
`text/plain` to `application/vnd.apple.mpegurl`, and exactly `demo/pattern0.ts`
through `demo/pattern11.ts` change from `application/octet-stream` to `video/mp2t`.
All 13 file sizes and SHA-256 hashes are pinned in `retain_runtime.py`; the owner
bytes are fetched and verified before accepting the copy. The existing publisher
already emits these HLS types. Every other protected entry must remain identical,
and `changedPublicationControls` records each metadata-only transition. A different
version, partial migration, changed bytes or extra file still fails closed.

The wrapper seeds a private temporary `.herenow/state.json` with only that
reviewed version, slug and absolute publication-copy path. This is the pinned
publisher's supported mechanism for putting `baseVersionId` in the update PUT.
The service atomically rejects a stale base before granting uploads and rechecks
it when finalizing. Either conflict fails the run without retry or overwrite;
reconcile the changed owner inventory before requesting a new approval. Temporary
state is removed on success or failure; caller state and credential files are
untouched. Creation of a new preview without a slug requires no base version;
subsequent preview updates require their own reviewed version.

## Hosted profile

A compatible upstream bundle contains the `hosted-profile-v1` and
`ottplay.swop.v2` runtime markers, the exact numeric
`window.__OTT_HOSTED_EPG_SERVER_VERSION__=1` capability, plus
`hosted/epg-server.js`, `hosted/epg-worker.js`, `hosted/epg-diagnostics.js`,
`swop-input/index.html`, and `swop-input/app.js`. Preparation and direct
publication reject missing files and older runtimes, even when their release
checksums are valid. These tripwires complement runtime acceptance tests.

Preparation copies the reviewed `local/swop.json`, `.herenow/proxy.json`, and
`.herenow/data.json`, and derives `local/hosted.js` from its reviewed template.
It inserts that profile with a content-hash query as the first synchronous script
in `index.html`. Profile initialization must happen before any player code runs;
async or delayed configuration could select a legacy server transport. Archives
containing their own conflicting profile or publication controls fail preparation.

The derived server profile selects `hosted-runtime/<graph-sha>/hosted/epg-server.js`
and retains the XMLTV worker URL for explicit custom feeds. Its `diagnosticsUrl`
selects the self-contained diagnostics panel under that same immutable graph;
the entry bundle loads this optional UI only when requested.
Preparation copies both exact workers, the diagnostics panel, pako, SAX, runtime polyfills and shared core
from the verified release into that directory, preserving their relative import
paths. The graph hash binds every path and exact file bytes; the profile hash then
binds its selected graph. Validation recomputes both and rejects altered files,
extra graph entries, symlinks, stale URLs and unreviewed import dependencies.
Original release JavaScript remains unchanged and available at its original paths.

Before deployment, retain a separate browser acceptance context with HTTP caching
enabled and prime the previous profile, worker and imported dependencies. After
deployment, navigate normally and verify the newly selected profile and complete
worker graph against the staged hashes. Do not use request interception for this
check: it can disable the browser HTTP cache and conceal stale assets. Also verify
the entry page is revalidated and that no service worker substitutes old files.
The runtime tests that block legacy routes and unwanted public XMLTV downloads
remain a separate check.

The profile selects:

- Server-prepared default EPG: `mode: "server"`, `sourceId: "epg-one"`,
  `apiBase: "/epg/v1"`, using only exact match/programmes routes to the dedicated
  Rust service. Explicit custom or mixed feed profiles retain local XMLTV processing.
- SWOP QR/link pairing through here.now Site Data collection `swop_pairs`.
- One fixed VPortal provider route at `POST /vportal/provider-1`.

These features need no installation credential in the public profile. EPG now
depends on our dedicated k3s Rust service and Cloudflare tunnel; SWOP and VPortal
retain their existing here.now transports. The optional home command-server bridge
below has its own discovery and pairing boundary. The validator allows only two
exact EPG v1 routes, the existing VPortal route and the three fixed Stalker
provider routes, rejecting legacy or wildcard routes, embedded secrets, changed
upstreams and changed schemas.

## Home command-server discovery

The [Home discovery runbook](home-control-discovery.md) is the operator guide for
the exact public catalog URL, connection/profile setup, descriptor changes,
published-byte/CORS checks, troubleshooting and rollback. The static catalog
contains no credentials and does not replace the separate command server.

Every candidate still requires the upstream
`window.__OTT_CONTROL_DISCOVERY_VERSION__ = 1` capability marker, a synchronous
hashed profile and the existing hosted/SWOP/EPG checks. Publishing the profile
neither deploys the controller nor approves pairing. Existing connection settings
and deliberately disabled connections must remain unchanged.

Keep ordinary feature regression tests isolated from real control services;
exercise automatic discovery separately with fresh unconfigured fixtures and
mocked pairing. Before production, verify the exact catalog bytes and CORS from
the supported player origins, then follow the qualified release and reviewed
owner-version publication process above. The runbook adds no release-policy or
overwrite exception.

## SWOP pairing

The Site Data manifest allows public CRUD only on the reviewed bounded schema.
The TV creates a record and the phone/TV address that returned ID directly. A
pair-specific secret in the QR/link fragment protects authenticated encrypted
offer and reply envelopes. There is no shared plaintext secret in a public
record. Public access to the same Site is not proof of membership in one pair.
The client validates message direction, expiry and pair/record binding and
consumes only once locally. It deletes completed/cancelled records best effort.
This protocol does not promise a server-side atomic consume or native record TTL.

The manifest sets `1800/hour/ip`, allowing five-second polling and session
mutations with headroom for a few active devices behind one NAT. Limits are
approximate; handle HTTP 429 and do not keep polling after cancellation or expiry.
Measure the actual public API and validate deletion behavior before promotion;
provider documentation does not guarantee whether soft deletion reclaims the
record quota. Never store user input or pairing keys in Site Data unencrypted.

Acceptance includes opening the QR on another device, receiving the current
editor draft, submitting text, confirming it is applied exactly once and
cancelling without changing the draft. Test two concurrent pairs, tampered
messages, wrong keys, expired messages, retransmission and a missing record.
All browser calls must target this Site's `/.herenow/data/swop_pairs` paths,
without contacting the old SWOP Worker. Test old LG cryptographic support.

## Preserving configured Stalker routes

The hosted profile retains its three existing Stalker mappings to
`/stalker/provider-1`, `/stalker/provider-2` and `/stalker/provider-3`. The stock
proxy manifest carries the matching fixed routes with service-variable
references. It contains no installation credential values and accepts no
caller-selected upstream.

Both parts must be preserved together: retaining the proxy paths without the
`stalker.routes` profile mapping would leave the browser using the wrong
transport. Preparation verifies the exact profile and proxy contract; the
owner-version retention check then requires the deployed protected files to
match these reviewed bytes. This uses normal exact preservation, without a
new migration exception or overwrite flag. If the owner version or mappings
change during another deployment, obtain and review a fresh owner inventory
before preparing a new publication copy.

## VPortal route

The approved fixed upstream is `http://cd3c21307c36.vportalu.net/api/v1/`.
The published manifest pins method POST and JSON headers; the hosted client
matches the configured URL exactly, then sends provider params directly,
including `app: "ott-play"` and the user's key in the JSON body. Unknown URLs
fail before a network request. Native clients still use their direct transport;
local server clients retain the existing `/vportal/api` envelope.

The here.now route allows 1200 requests/hour/IP. Validate a root catalog and a
category with an authorized account, including content type, status handling and
provider redirect behavior. The previous Worker performed additional response
size/timeout/redirect enforcement; here.now's transparent proxy does not document
identical controls. Do not claim that the old Worker policy survives unchanged.
Errors in the UI must not display request keys or upstream error bodies.

## Publication acceptance

Inspect finalize warnings for both manifests. A successful static upload alone
does not prove proxy routes or Site Data were accepted. Preserve demo and MSX
files and verify the phone companion loads. Run browser EPG checks for РЕН ТВ HD
(current programme and archive), repeat with a warm cache, and verify TV playback
remains responsive during refresh. See [EPG acceptance](epg-service.md).

Default-source browser traffic must contain no public XMLTV downloads and no
legacy EPG endpoints. Verify generation conflicts, cold readiness and stale-cache
behavior. Keep the dedicated EPG Deployment, Service, NetworkPolicy and DNS/tunnel
routes available while server mode is live. The previous retirement procedure is
historical; do not execute it for this profile. Keep a recorded prior here.now
version and exact infrastructure/image identities for a reviewed rollback.

### Server EPG cutover using the next qualified beta

The source PR must first be merged and its official beta release must contain
both EPG workers and the numeric server capability marker. Do not synthesize a
version or substitute a pre-merge local build. After independent artifact
qualification, use a fresh publisher checkout at the reviewed merged revision:

```sh
python3 scripts/prepare-dist.py "$ACCEPTED_BETA_TAG" "$ACCEPTED_BETA_MANIFEST_SHA256" beta
python3 scripts/swop.py ./dist --runtime
python3 scripts/check-public-epg.py ./dist --upstream
```

These are staging/verification commands, not publication. They preserve release
bytes and fail on an old frontend, wrong proxy routes, missing worker or cold
backend. Construct the owner-verified publication copy described above and use
that exact payload and accepted backend generation for preview acceptance. Complete
the [browser/TV acceptance](epg-service.md#acceptance)
on the preview, including no default-source public XMLTV request and generation
recovery, and record the preview inventory plus backend immutable image digest.
Reconcile live owner file/version drift before the complete production replacement.

Only then dispatch the existing protected workflow from the merged default
branch, with the exact accepted tag, manifest digest and reviewed production
owner version:

```sh
gh workflow run publish-herenow.yml --repo open-ott-play/ottplay-web-vitrine --ref main \
  -f tag="$ACCEPTED_BETA_TAG" \
  -f manifest_sha256="$ACCEPTED_BETA_MANIFEST_SHA256" \
  -f expected_version_id="$REVIEWED_PRODUCTION_VERSION_ID" \
  -f release_channel=beta
```

Provision and qualify the separate [EPG VPC gateway](../deploy/epg-worker-vpc/)
before changing the site. It exposes only the fixed programme API through the
existing tunnel. The zone's legacy `epg.2560801.xyz` hostname and Bot Fight Mode
are unchanged; there is no challenge retry, alternate-IP selection or browser
impersonation. Do not point the gateway at the public site, which would loop.

The protected job preserves production approval, artifact checks and owner-version
comparison. Immediately before publication it runs
`python3 scripts/check-public-epg.py ./dist --upstream`. This validates the
stock's exact proxy routes, methods, upstreams and rate limits, then checks the
fixed new gateway and its additional CLI `/current` operation. The old public
route is allowed to be unhealthy during this repair; the new destination must
pass before the switch. Immediately after publication the job runs
`python3 scripts/check-public-epg.py ./dist` against
`https://player.ottplay.here.now` to prove that the replacement proxy is active.
Neither command accepts an arbitrary origin or falls back after a failure.

Both checks require matching generations, a current programme with a nonblank
title and a time span containing the check time, valid archive rows, and non-stale
data. At least one nonblank description must exist in the returned current/archive
window; future rows do not satisfy this check. XMLTV can legitimately omit the
current description, so the result reports `currentDescriptionAvailable` rather
than rejecting or fabricating that metadata. Complete description loss still fails.
The publication wrapper also rejects a generation at least as old as the service's two-hour refresh period, or more than five minutes in the
future. Requests ask caches to revalidate. HTTP failures stop the job without retry;
bounded diagnostics identify the request stage, status and recognized response
headers without logging queries, cookies or arbitrary response bodies.

The pre-cutover check exercises the fixed new gateway; it cannot prove
that the replacement manifest has been accepted. The mandatory post-publication
check covers the newly published client route. A failure there means the site may
already have changed: inspect authenticated owner state and publication receipts
before recovery, and do not claim that publication was skipped. Complete the
captured-browser and cache acceptance separately; none of these checks replaces
physical LG measurement.
