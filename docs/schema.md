# Audit schema review — deployed in Stage 3

The PostgreSQL definition is in [001_foundation.sql](../sql/001_foundation.sql).
It was deployed on 8 October 2026, together with [002_permissions.sql](../sql/002_permissions.sql).
Forced row-level security and restricted roles/private Storage policies are active.
See [Stage 3 operations](stage-3-storage.md) for setup, evidence and remaining boundaries.

| Storage | Purpose and important fields |
| --- | --- |
| `audit.participants` | Stable pseudonyms such as `p01`, `p02`; no names, emails or vendor account IDs |
| `audit.records` | Stable provider/dataset record key, complete normalized/vendor context, content hash and original-response reference; parent context can be shared losslessly across metric JSON |
| `audit.measurements` | Participant/provider/dataset/metric, standardized value/unit, vendor value/unit, point time or interval, vendor time, collection time, resolution, classification and source pointer; vendor metric paths also remain in record JSON |
| `audit.series` (sql/009) | Lossless compact copy of dense measurement rows: one row per participant/provider/dense dataset/metric/original response, shared fields once, per-reading fields as parallel arrays. `audit.series_rows` re-expands it column-for-column. Derived; rebuildable only while per-field source rows remain. Direct compact writes can split a response into bounded batches; see [storage-plan.md](storage-plan.md#implementation-status-46) |
| `audit.sessions` | Sleep/workout/cycle record keys, interval, score state and provisional flag; join `records` for complete vendor fields, provider IDs and source reference |
| `audit.raw_response_manifest` | Endpoint, requested range/resolution, collection time, private object location, hash of unchanged response bytes and compressed size |
| `audit.collection_runs` | Participant/provider run status and full durable local context: requested/stored intervals, counts, sanitized failures and local storage statistics |
| `audit.connection_state` | Authorization status plus successful stored progress, continuation cursor and coverage separately for every dataset |
| `collector_private.provider_credentials` | Reserved encrypted token storage, inaccessible to the viewer; **empty in Stage 3**, with provider authorization remaining local until Stage 4 |

Values carry an explicit `value_kind`: measurement, vendor calculation, vendor
summary, vendor score, Sentra calculation or unknown. Choosing a category needs
provider documentation/evidence. A heart-rate API point is not automatically a
physical sensor signal. A future derived value needs a calculation/version
reference. Stage 2 normalizes selected fields, preserving vendor paths and units;
there are no derived indicators or health scores.

Standardized values can be null when a value is not numeric or conversion is not
established. Preserve vendor values/units and retain unknown fields in original
responses/session JSON. Never infer a zero from a missing value.

Measurements may have an instant, a positive interval, a civil date or explicitly unknown time. UTC timestamps retain
the original vendor time/offset/civil date separately; a calendar day must use
its actual timezone boundaries. Unknown resolution remains explicitly unknown.
WHOOP cycles are intervals, not midnight-to-midnight daily records.

The unique measurement key combines participant/provider/dataset/metric with a
stable vendor source-record key and sample key. Sessions use the vendor session
ID within participant/provider/dataset. Atomic upserts replace the record and its
metric/session projections, including removal of obsolete metrics. Do not use collection time or random UUIDs as deduplication keys.
When a source has no ID, Stage 2 documents a deterministic identity based on
the dataset's semantics, excluding mutable values.

Manifest entries describe each fetch, even if unchanged content reuses the same
object by hash. Equal content from different participants must not be shared
across access boundaries. A changed payload receives another object/hash; the
normalized row then points to its new source. Original responses are API output,
including vendor summaries/scores, not unprocessed sensor signals.

Availability labels preserve missing, unsupported, unscored, provisional,
failed-to-fetch and unknown states where evidence supports them. Missing records
cannot be materialized as timestamped measurements without a justified expected
interval; use collection/coverage evidence instead. A successful fetch does not
establish complete coverage.

Covered intervals advance only after objects, manifests and normalized data are durably saved. They are neither
the newest measurement timestamp nor proof of completeness. Recent data stays
provisional. Provider failures do not advance another dataset's progress.

Stage 3 enforces viewer roles, private object policies, usage reservations and quota
guards, and health-data restoration. `collector_private.storage_members` stores the
private service-account allowlist; `egress_budget` stores verified monthly baselines
and conservative transfer reservations; `schema_versions` tracks applied SQL hashes.
The viewer can read audit data/private originals, but cannot write either, read
provider credentials or assume the collector role. Dashboard administrators retain
privileged access and should be limited to authorized operators.
`last_success_at` reflects underlying successful collection, not present authorization
or complete measurement availability. Cloud OAuth renewal/scheduling and teammate
browser authentication remain Stages 4/5.

## Organization access (`sql/007_organization_access.sql`, not yet applied)

Schema `org` records who may see which participants, following
[participation permissions](participation-permissions.md). It is read-only for
`sentra_viewer`; the collector, `anon` and `authenticated` have no access, and writes
are admin-only until enrollment tooling exists.

| Table / view | Contents |
| --- | --- |
| `org.organizations` | Organization ID (`acme-ltd` style) and display name |
| `org.org_users` | Lower-case Google sign-in e-mail per organization, role `officer` or `reviewer`, active flag |
| `org.memberships` | Membership episodes: participant, organization, optional team for k-anonymous group views, `joined_on`/`left_on`; at most one open episode per participant |
| `org.consents` | Append-only consent history per episode: version, `sharing` (`group_only` default or `individual`), demonstration consent, withdrawal. Triggers reject `UPDATE`, `DELETE` and `TRUNCATE`, including from the admin path |
| `org.current_consent` | Latest consent row per participant with `membership_open` (`security_invoker`, so the caller's permissions apply) |

No participant names, contact details, location or routes are stored. A consent
change or withdrawal adds a row; earlier rows are never updated. Moving to another
organization closes the old episode (`left_on`) and opens a new one with fresh
consent; the old episode's participant, organization and dates cannot be rewritten.
Behaviour tests in `tests/test_organization_access_db.py` run when
`SENTRA_TEST_DATABASE_URL` points at a throwaway PostgreSQL 15+ server. Applying
this migration to the shared database is a separate owner step, after review.

`sentra.access.resolve()` turns these rows into a deny-by-default decision for the
signed-in e-mail. Team operators on the viewer allowlist keep operator access. An
organization user sees only their own organization: individual details need a current,
non-withdrawn `individual` consent in an open episode, and group statistics count
only current, non-withdrawn consents in open episodes, published with at least
`cohort_k_anonymity` contributors. The viewer enforces it at sign-in, on every
participant read and on the wellness board; source fields, original responses and
downloads stay team-only. The read API remains a team operator credential (see
[read API](read-api.md)).

## Self-service enrollment (`sql/008_self_service_enrollment.sql`, not yet applied)

After 007, a dedicated `sentra_enrollment` role can append consent and create/close
membership episodes, allocate pseudonyms and store encrypted provider credentials.
The existing viewer/API remain read-only. This role has no access to wearable
measurement/record tables, collector controls or organization-user accounts.

Private tables hold bounded invitations, encrypted expiring sessions, keyed hashes
of provider identities and short-lived hashed request-rate buckets. RLS is forced;
`anon`, `authenticated` and `sentra_viewer` cannot access them. No names, email
addresses or provider account IDs are retained. Consent remains append-only.

`enrollment_private.participation_status(pid)` returns only latest received time,
latest usable measurement day, collection pause state and explicit unavailable
assessment status. Only the trusted enrollment backend may call it.
`collector_private.enrolled_connections()` returns at most 101 pseudonymous
participant/provider pairs to the collector; runtime refuses more than 100. It
excludes withdrawn or closed episodes. Withdrawal marks credentials `withdrawn`
transactionally, preventing subsequent provider requests without deleting history.
Collection discovery is opt-in and does not change existing activation controls.

Migration [011](../sql/011_fitbit_link_invites.sql) adds a separate private table
for single-use Fitbit links. Each link carries a hashed invitation, its target
participant and organization, a keyed digest of the expected Gmail address and
an expiry. Only the enrollment role can use it. Separating it from signup
invitations also makes a link invalid on a deployment predating migration 011.
A `fitbit-link:` tag on the keyed identity digest distinguishes a hosted login
for a legacy Fitbit from a credential managed by hosted enrollment. The enrollment
role cannot insert or replace the legacy credential's encrypted bundle, including
on a service rollback. It can still record withdrawal. Tagged accounts need the
updated service to sign in. Apply 011 to a recovery
target before restoring an archive that includes tagged identities. Older identity
archives have the same columns and can still be restored.
Pending Fitbit link invitations are short-lived and can be reissued after recovery.
Redemption removes the link in the transaction that adds hosted membership and
consent to the existing participant. Issue new links after recovery as needed.

Migration [016](../sql/016_fitbit_self_service.sql), after 011, adds an enrollment-only
function to promote an exact tagged Google identity after a verified same-account
reconnect or accepted re-enrollment. It requires current active participation and
an existing credential. The service calls it in the credential replacement
transaction, so failed writes roll back the promotion too. Ordinary sign-in never
calls it. The 011 guard still protects unpromoted credentials, including service
rollback; promoted accounts behave like ordinary web-enrolled accounts. No table
or archive column changes. Apply 016 before deploying the self-service reconnect
code, including on a recovery target that will run that code.

See [self-service enrollment](self-service-enrollment.md) for configuration,
deployment, participant behavior and the isolated PostgreSQL verification fixture.

## Follow-ups (`sql/010_follow_ups.sql`, applied November 17, 2026)

After 007, `org.follow_ups` and `org.follow_up_events` hold brief follow-up notes, an assignee
and open/ongoing/resolved history. Both are append-only with forced RLS; `sentra_viewer` can
only read them. Writes go through two security-definer functions, executable only by a separate
`sentra_followups` role with no table privileges, which re-check the officer, assignee and
`individual` consent rules. See [follow-ups](follow-ups.md). Migration
[021](../sql/021_team_follow_ups.sql) adds `org.open_follow_up_by_team`, the same checks without the
officer-author rule, so a team operator can open one from Wellbeing Insights (additive).
[022](../sql/022_follow_up_stages.sql) adds a nullable `stage` to `org.follow_up_events` (flagged, recheck,
talk, physician, resolved) and `org.set_follow_up_stage`, which records a move as a new event (additive).

## Egress attribution (sql/013)

`collector_private.egress_purposes` stores monthly reserved-byte totals by purpose.
Only security-definer reservation functions write it, atomically with the existing
budget update. Runtime roles cannot read/write its rows directly; aggregate usage
includes its current-month breakdown. Historical reservations become `prior_unattributed`;
baselines, ceilings and seven-day freshness checks remain unchanged. Existing function
signatures and privileges stay compatible. Viewer calls retain their role check,
100 MB call cap. Migration 015 raises only the permitted monthly ceiling from
3.5 GB to the owner-approved 4.5 GB; purpose is an accounting label, not authorization.

## Approved backup headroom (sql/015)

After 013, replace the viewer reservation function with the 4.5 GB ceiling approved
November 18, 2026. Existing two-argument callers delegate to the same function.
No ledger row is modified: baselines, reservations, purpose totals, freshness,
role checks and per-call limits remain intact. Deploy matching viewer and
enrollment code and update the private viewer/operator limits before the backup;
see [rollout order](storage-plan.md#november-18-approved-backup-headroom).

## Compact writer control (sql/012)

`collector_private.compact_control` is a singleton, disabled by default. Only the admin
can enable compact writes; the collector can read it. It is independent of collection
authorization. The migration also makes the bounded enrollment recency function read
current compact-only measurements without granting enrollment access to health tables.
See [storage rollout](storage-plan.md#implementation-status-46).

## Enrollment assessment eligibility (sql/014)

Two private derived tables hold one publication watermark/digest and at most 100
participant/day/completeness rows. The collector can publish through a bounded
security-definer function; enrollment can read a single participant's dated eligibility
through another. Neither role gets direct table access. Unknown/stale/incompatible
results stay unknown. See [eligibility feed](self-service-enrollment.md#published-eligibility-feed-sql014).

Migration [017](../sql/017_whoop_link_invites.sql) stores one expiring WHOOP setup link per historical participant. The private table binds the invitation digest to an organization, participant and keyed provider subject. Redemption consumes the link in the same transaction as enrollment. Pending links are ephemeral.

## Expired hosted-viewer grant (sql/018, sql/019)

Migration [018](../sql/018_november_hosted_viewer.sql) added a temporary November 2026
grant for the hosted viewer: `collector_private.november_viewer_grant` and
`public.sentra_reserve_november_hosted_viewer`. It ends on December 1, 2026 at 00:00 UTC; apply 019 on or after that time.
Migration [019](../sql/019_retire_november_viewer_grant.sql) drops both objects and is safe to
rerun or to apply where 018 never ran. The grant's charges remain in
`collector_private.egress_budget` and `collector_private.egress_purposes`. Viewer reads reserve
through `public.sentra_reserve_viewer_egress` against the ordinary monthly allowance.

## Pro plan ceilings (sql/020)

Migration [020](../sql/020_pro_plan_ceilings.sql) changes only the ceiling bounds of
`collector_private.reserve_egress(bigint,bigint,text)` (now below 250 GB, Pro's included egress)
and `public.sentra_reserve_viewer_egress(bigint,bigint,text)` (at most the owner-approved 50 GB).
Baselines, reservations, the seven-day freshness check, purposes, the 100 MB per-call viewer cap
and role checks are unchanged. Apply it before releasing code whose ceilings exceed 4.5 GB.
