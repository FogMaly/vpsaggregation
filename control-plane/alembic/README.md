# Control-plane schema migrations

Alembic is the canonical schema history from revision `20260714_0001` onward.
The SQL files under `migrations/` are retained as prototype history and must not
be applied after an Alembic-managed database has been established.

Every command requires an explicit target URL:

```bash
export VPSAGG_MIGRATION_DATABASE_URL='postgresql+asyncpg://user:pass@host/db'
alembic upgrade head
```

For an existing deployment, take a backup and compare its schema with a fresh
`alembic upgrade head` database before stamping it. Do not run the baseline
upgrade on an existing prototype database:

```bash
python scripts/check_schema.py
alembic stamp 20260714_0001
alembic upgrade head
alembic check
```

The schema checker accepts the current metadata, the known prototype baseline,
or the `20260714_0002` predecessor whose only pending objects are the normalized
resource tables added by `20260714_0003`. Any other difference must be resolved
before stamping or upgrading.

Revision `20260714_0003` adds `resource_pools`, `resource_pool_members`, and
`node_capabilities`. It does not rewrite the compatibility columns
`nodes.roles`, `nodes.capabilities`, or `nodes.tags`. See
[`RESOURCE_POOLS.md`](../RESOURCE_POOLS.md) for the API and authentication
contract.

Revision `20260714_0004` adds the `storage_connectors` registry. Connector
credentials are stored only as Fernet ciphertext; the independent encryption
key remains outside the database in `CP_STORAGE_CREDENTIAL_KEY`.

Revision `20260714_0005` adds resumable transfer ranges, leases, and chunk
progress. Revision `20260714_0006` adds the singleton `admin_accounts` table
used by first-run console initialization and password login. It creates no
default account and never copies an API key into the database.

The current head is `20261016_0050`. Revision `20261016_0050` adds durable,
bounded source → per-task VPS → NAS distribution tasks and their audit triggers.
Downgrade refuses to delete nonempty task evidence. Revisions `20260719_0011` and
`20260719_0012` add enterprise network resources and the durable policy
deployment outbox/guard. Revision `20260719_0013` is an online credential data
migration: it replaces `nodes.access_token` with a keyed digest, encrypts
legacy material for controlled transfer-token recovery, and removes the old
plaintext column. Set a stable `CP_NODE_CREDENTIAL_HMAC_KEY` (or a strong
`CP_API_SECRET_KEY` fallback) before upgrading a database that contains node
tokens. A downgrade intentionally invalidates node tokens and never restores
plaintext secrets; reset/re-enroll nodes after a rollback.

Revision `20260719_0014` adds the shared atomic hourly budget for external
Agent intents. Revision `20260719_0015` adds the durable route mutation outbox
and per-route guard. Route state changes persist `pending` before a Provider
call, checkpoint exact publish/read-back independently, and retain a
`reconciliation_required` record when local completion fails.

Revision `20260719_0017` adds a durable identity/node lifecycle outbox. Node
disable, reject, and delete first commit a fail-closed local state and provider
target snapshot, then expire Headscale pre-auth keys and bound nodes with
authoritative read-back. Per-node guards and expiring replica leases serialize
workers; reconciliation reads back a recorded success instead of blindly
replaying a provider mutation. Revision `20260719_0018` adds the security audit
delivery chain. Revision `20260719_0019` adds non-null hostname/CIDR egress
policy arrays to storage connectors; existing connectors receive empty arrays
and therefore cannot use non-global probe destinations until an administrator
explicitly authorizes both the exact hostname and its CIDR.

Revision `20260719_0020` adds bounded active network probes and path-transition
evidence. Revision `20260719_0021` adds workload JWT/mTLS credentials, resource
allowlists, replay revocation, and shared Agent budgets. Revision `20260719_0022`
adds IdP-authoritative SCIM users/groups, device posture attestations, and
short-lived one-time Connector grants. Direct Overlay IP access must not bypass
the service-directory and posture/grant enforcement.

Revision `20260719_0023` is a PostgreSQL compatibility repair for environments
that ran pre-release forms of revisions 0011-0020. It widens the network
identity state, restores missing enterprise indexes/constraints and the Agent
operation table, and removes 19 redundant single-column UNIQUE constraints
only after verifying the corresponding unique indexes. It is a no-op on a
schema created by the corrected chain. Its downgrade removes only independently
marked indexes/constraints that 0023 itself created; the repaired Agent
operation table, safe VARCHAR widening, and redundant-constraint cleanup are
intentionally forward-only so rollback cannot discard data.

Revision `20260719_0024` adds database-level mutation staging. PostgreSQL
installs an `AFTER ROW` capture trigger on every public business table and a
fail-closed `BEFORE TRUNCATE` trigger on every public table except Alembic and
transient OIDC state. Trigger evidence is recursively bounded and redacted
before it enters `security_audit_database_mutations`; application identity
GUCs are retained only as claims while the canonical database actor is derived
from `session_user`. SQLite receives the same tables and indexes but continues
to rely on the ORM audit path and installs no row triggers.

Alembic autogenerate does not compare PostgreSQL functions or triggers. Every
future migration that adds a public table must call
`public.security_audit_install_triggers()` on PostgreSQL and the catalog
coverage test must verify both trigger classes. Downgrade from 0024 is rejected
while any staged mutation has not been linked into the hash chain.

Revision `20260719_0025` idempotently removes the ten legacy `idx_*`
compatibility indexes that older bootstrap code could recreate after revision
0002. Their canonical `ix_*` equivalents remain in place. The downgrade is a
no-op so rolling back the revision marker never recreates duplicate indexes.

Revision `20260719_0026` adds persistent local-account failure windows and
temporary lockout, versioned encrypted TOTP credentials with a separate
two-phase enrollment row, HMAC-only one-time recovery codes, and password-change
timestamps. PostgreSQL reruns the revision 0024 trigger installer so every new
durable MFA table receives row-capture and fail-closed TRUNCATE guards. Its
downgrade is rejected while any MFA, recovery-code, failed-login, or lockout
state exists so rollback cannot silently remove a factor or unlock an account.

Revision `20260719_0027` repairs PostgreSQL owned sequences for
`admin_accounts.id` and `iam_bootstrap_state.id` after snapshot imports with
explicit primary keys. It locks both tables, resolves their actual owned
sequences through `pg_get_serial_sequence`, and aligns every non-empty table to
`max(id)` with `is_called=true`. SQLite and downgrade are no-ops; neither path
can recreate sequence drift.

Revision `20260721_0033` adds the device bootstrap PAK creation outbox and its
provider-wide guard. It stores only the exact non-secret request parameters and
the pre-POST Provider inventory baseline, allowing a leased multi-replica
worker to identify and verified-revoke a unique orphan after process death.
Ambiguous or unreadable Provider state remains fail-closed. PostgreSQL reruns
the database audit trigger installer for both new tables, and downgrade is
rejected once any bootstrap mutation history exists.

Revision `20260721_0034` adds claim-bound encrypted bootstrap delivery,
explicit receipt acknowledgement, leased expiry cleanup, and safe same-claim
retry without persisting plaintext PAK or identity-binding credentials.

Revision `20260721_0035` records whether an exact high-risk mutation used
independent four-eyes approval or explicit single-owner confirmation. Existing
requests remain `independent`; downgrades refuse to discard single-owner audit
evidence.

Revision `20260721_0036` adds five-minute, one-time server-side login
challenges. A password proof for an MFA-enabled administrator creates no
browser session; only a valid TOTP or recovery code may consume the challenge
and issue a revocable administrator session.

Revision `20260722_0037` widens remote-execution actor IDs to 128 characters,
then adds indexed expiry for hashed claim binding and deterministic result
digests to the Alembic-managed task table. Existing tasks remain compatible
because all three claim/result fields are nullable; downgrade is rejected after
any claim/result evidence or an actor ID longer than the old limit is recorded.

Revision `20260722_0038` adds owner, trust-domain, explicit sharing-principal,
and required-posture policy to file manifests. Historical and newly created
manifests are owner-only by default. Transfer request creation, plan creation,
and claim refresh all re-evaluate the consumer's eligible node state, bound
Overlay identity, effective node/SCIM principals, and posture. Provider tokens
are withheld until a successful claim, and downgrade is rejected while any
manifest exists because it would discard the access policy.

Revisions `20260722_0039` through `20260722_0044` add replica-safe route
reconciliation leases, a retry outbox for failed device revocation, approved
site-gateway route intent, checkpointed network-domain activation,
authoritative data-plane generation latches, and explicit Owner acceptance of
site routes.

Revision `20260722_0045` replaces short-lived browser-only administrator state
with rotating database Refresh families. Access cookies remain short-lived;
device sessions have an absolute lifetime, reuse detection, per-account active
and issuance budgets, and explicit single-device/all-other-device revocation.

Revision `20260723_0046` adds purpose-separated key IDs, AAL/AMR and
phishing-resistant session evidence, strict WebAuthn credential/challenge
tables, and PostgreSQL audit triggers on both new tables. Existing session and
password/Refresh digests are not rewritten. Password migration from scrypt to
Argon2id happens only after a successful application login. Downgrade refuses
to discard WebAuthn or non-legacy key-rotation evidence.

Revision `20260724_0047` lets an already authenticated Agent claim an
Owner-approved enrollment for its existing node. It never creates a duplicate
node and never returns or rotates that node's credential. Managed rows use no
ticket secret, remain bound to one active node, and still require the normal
post-claim Owner confirmation before Overlay bootstrap.

For a new migration, first upgrade a disposable database to `head`, then run:

```bash
alembic revision --autogenerate -m describe_the_change
alembic check
```
