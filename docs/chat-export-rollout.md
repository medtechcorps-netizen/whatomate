# Chat transcript export rollout

The reader, archive and UI require `chat:read` and the dedicated `chat:export`
permission. Native provider-neutral conversations additionally require
`conversations:read` and the active `omnichannel.enabled` product entitlement. A legacy WhatsApp message mirrored into the inbox is one
message, not a second export record. Assignment, active-transfer, organization,
account and current-conversation boundaries apply to every record.
Every endpoint requires the exact selected workspace header, with no fallback
to the user's default workspace after a switch or membership revocation.

## Permission gate

The compiled permission catalog includes `chat:export`. A workspace role
receives this permission only through an explicit grant. System-role creation
and repair preserve this rule. An existing explicit grant survives repair.

The fallback server keeps the export audience closed. Installing a key or
granting a role cannot open that audience. A future rollout must review the
effect on all active platform administrators before any key installation.
Keep existing permission identities and role grants intact. Stop on any
soft-deleted conflict. After a separately approved rollout, an authorized
workspace owner can grant the permission to the reviewed role. Verify a
complete export with that role before closing acceptance.

The four HTTP routes enforce their own read-only tenant admission. The
compiled permission changes the generated seed manifest and the source used
to derive migration and data-step registries. Qualify those registries and
rollback compatibility before delivering the new catalog.

## Check a role before granting export

Before changing traffic, check the existing workspace with the independently
verified signed web image and an owner connection. Run
`rereply chat-export-readiness` with no further arguments. Keep the HTTP
listener off and leave the hosted migration job unchanged.

Start with an ordinary member and their existing role. A shared system Agent
returns `reconcile`. Preserve that role. Confirm the permission state and
unexpected links independently. Stop on an archived key or existing usage
that would be disrupted. Older serving or fallback versions can expose
exports if a global key is added. Keep setup and grants separate.

Use a fresh random version 4 UUID for each run. Keep identifiers and
the roster in the private request record. Never copy the database URL into
that record, the report or a ticket.

1. Supply `WHATOMATE_DATABASE__URL` through the job's credential mechanism.
   Separately confirm the target and supply `HOST`, `PORT`, `DATABASE`, `OWNER`,
   `ORGANIZATION`, `ROLE`, `STAFF` and `RUN` with the
   `REREPLY_EXPORT_CHECK__` prefix. Use distinct canonical lowercase UUIDs
   for the workspace, role, staff member and run. The URL must explicitly
   identify the same owner, host, port and database and specify `sslmode`.
   Only a loopback test target may use `sslmode=disable`.
2. Independently review the global list of active, nondeleted platform
   administrators. Sort their unique canonical UUID strings in ascending
   order. Encode a JSON string array beginning with
   `"rereply.chat-export-admins.v1"` and the run UUID, followed by one
   element per administrator. An empty roster still has the first two
   elements. Use compact UTF-8 JSON without a trailing newline. Supply its
   lowercase hexadecimal SHA-256 as `REREPLY_EXPORT_CHECK__ADMIN_ROSTER_SHA256`.
3. Compute the expected `request_sha256` over a compact, newline-free UTF-8
   JSON array of ten strings using Go's `encoding/json.Marshal` encoding.
   In order, use `"rereply.chat-export-check.v3"`, run UUID, host, port,
   database, owner, workspace UUID, role UUID, staff UUID and the roster digest.
4. Require exit zero, empty stderr and a single newline-terminated JSON
   report of at most 2,048 bytes. Check `version` is 3, `purpose` is
   `chat_export_readiness` and `request_sha256` matches the private request.
   Require explicit true values for `session_before_after_match`,
   `session_disposed`, `diagnostic_only` and `admin_roster_match`. Require
   `writes` to be false. Discard older or incomplete reports. A changed
   roster requires fresh review even if the count is unchanged. Confirm
   the reported administrator count independently. Reject v2 reports.

The command checks the compiled set of 142 keys, including exactly one
`chat:export`. It compares the seed inventory, role links, membership and
administrator identities in one read-only repeatable-read snapshot. The
database may still lack the Export key. Reconcile an archived key, missing
or conflicting unrelated permissions, unexpected role links, additional
members, or any `reconcile` result before proceeding.

Require explicit booleans for `contacts_read` and `conversations_read`.
If either is true, review the wider scope. A role with `conversations:read`
may reach assigned native Inbox history when `omnichannel.enabled` is active,
even without `contacts:read`. The command checks role links only. Review
the entitlement and permitted channels separately. The report identifies
the next review and grants no access.

## Reader and operational contract

Preview is time-stamped. Download takes a fresh PostgreSQL READ ONLY REPEATABLE
READ snapshot; records arriving after that snapshot are excluded. A dedicated
handler owns tenant binding and purpose admission instead of nesting inside
the ordinary transaction wrapper. It reads bounded keyset batches, never calls
the message-list handler, and never acknowledges messages or creates bridge
records. All matching pages are included. Selected scope uses server-issued
conversation keys, not the currently loaded contacts page.

ZIP construction finishes before any archive bytes are sent. A private temporary
archive and JSONL spool are removed on success, error or response close. There
are at most two builders and two retained archives per process, with one export
per user/organization across replicas. Preparation is limited to two minutes;
streaming expires after three minutes. The user lease and archive permit remain
held until response close, including client abort or expiry. The explicit limits
are 100,000 messages, 64 MiB of transcript/JSONL content and 64 MiB of final ZIP,
2,000 explicitly selected conversations, and a 4 MiB single text field. The
preview's conservative size estimate can require a smaller scope sooner. Oversized requests must use a smaller
date/account scope; no successful partial archive or silent truncation is
returned. Cancellation is owner-bound in Redis so another replica can receive
it. An atomic transition from preparation to delivery prevents a cancellation
accepted before delivery from returning a ZIP. After delivery starts, the API
truthfully reports preparation finished and the browser aborts its transfer.
Nothing is retained for asynchronous later download.

The snapshot transaction is released before a fresh uncached permission,
membership, account, assignment and history-boundary check of every exported
message. Loss of access fails the whole download. No second database connection
is acquired while the snapshot is held. A completed ZIP contains manifest.json,
messages.jsonl and readable UTF-8 conversation transcripts; attachment binaries,
object paths, signed URLs, raw metadata and provider credentials are excluded.
Delivery labels retain pending/failed/uncertain states and never assert a send
succeeded because an outgoing row exists.
The v1 JSONL field `provider_timestamp` contains the stored message creation
time. Its `provider_timestamp_source` is `message_created_at`. Native WhatsApp
messages can acquire this timestamp when ReReply saves them. The transcript
displays the stored creation time and includes a separate `Saved by ReReply`
line when the database recorded `ingested_at`. Older rows with no ingestion
time retain their ordering-fallback label in JSONL. Legacy bridge rows must
agree on organization, contact, channel, immutable source account ID, external
ID and current account name.

## Required acceptance

Focused tests cover serialization, archive integrity, limits, request validation,
selection and keyset contracts. `TestChatExportPostgres*` and
`TestChatExportRedis*` use the existing disposable PostgreSQL/Redis fixtures;
they skip when their explicit test URLs are absent and start no containers.
They cover 45 contacts/225 messages, tied ingestion timestamps, concurrent
arrivals, assignment/active-transfer/session cutoffs, cross-org/account denial,
bridge deduplication and mismatches, unchanged unread state, fresh grant,
membership, assignment and entitlement revocation, exact workspace binding,
read-only tenant snapshots, cancellation and retained-stream bounds. They must
pass in scheduled CI before merge. Restricted runtime-role RLS and final
non-admin end-to-end rollout acceptance remain additional release gates. Frontend tests
cover stale/org/session changes, pagination, explicit failure and no-download
after cancellation. Root owns full integration, catalog/registry classification,
protected release and live fixture acceptance.

In the disposable loopback PostgreSQL 17 environment, run
`go test ./cmd/whatomate -run '^TestChatExportRoleImpactPG17$' -count=1`.
The fixture creates and drops its own database and owner. Verify the test
ran and covered roster changes with an unchanged administrator count.

Run focused backend checks with `go test ./internal/handlers -run '^TestChatExportPure'`.
In the scheduled disposable PostgreSQL/Redis environment, run
`go test ./internal/handlers -run '^TestChatExport' -count=1` with the existing
test URLs. A skipped integration test does not satisfy acceptance.
