# Security guidance

MarketPilot AI is a private prototype. Keep the development stack on loopback.
A restricted pilot requires a separate deployment review. The Compose file and
local account provisioning command are intended for workstation development.
The [private-pilot ingress template](deploy/pilot/README.md) uses separate
services and has no published ports. Keep registration and live Gemini
disabled. The checked-in mail worker uses fake delivery.

## Sessions and tenant access

- Passwords use Argon2id and are rehashed on login when needed. Opaque session
  tokens are stored as digests. The browser receives a host-only `Secure`,
  `HttpOnly`, `SameSite=Lax` cookie. The server enforces idle and absolute
  expiration and revocation. The UI hides expired or revalidating workspaces
  and discards stale private reads.
- Authenticated writes require the exact trusted HTTPS Origin and a
  session-bound CSRF proof. Login and pre-session account actions require their
  own trusted-Origin and request checks. The proof stays in browser memory.
  Revalidation does not replay failed writes.
- Membership authorizes data access. Viewers read. Editors also create and edit
  campaigns, generate content, and edit drafts. Owners also manage business
  details, delete campaigns, and change approval or rejection state. Editing
  content returns it to draft. Review does not publish content.
- Campaigns are business-scoped and generated content inherits that scope.
  Requests naming a business still require verified membership. Unassigned
  historical campaigns remain quarantined.

## Account lifecycle and generation

- Registration defaults to closed. An enabled pilot requires an explicit,
  validated mailbox allowlist and reviewed delivery configuration. Verification
  and recovery use short-lived, purpose-bound, single-use tokens stored as
  digests. The transactional outbox stores a short-lived authenticated-encrypted
  delivery envelope using a separate external keyring. Password reset revokes
  existing sessions and sibling links. Public responses stay generic. Differences
  in database work can still create timing side channels.
- Shared PostgreSQL rate limits protect login and account actions. Loopback
  Vite strips forwarded headers. A deployed proxy needs explicit trust and
  client-identity handling before relying on per-IP controls.
- Generation reserves capacity and cumulative spend durably before dispatch.
  Quotas cover user, business, and global usage. Ambiguous outcomes retain
  their slots and spend. Live Gemini fails closed until a full-request,
  model-specific billing ceiling has been independently validated.
- Credential screening checks provider input and output for recognizable
  patterns. It can miss secrets and personal information. Keep sensitive
  material out of prompts and snapshots. Review drafts before use.

## Handling secrets and reporting vulnerabilities

Keep credentials in local ignored files or an approved secret manager.
Frontend values are public. Keep session cookies, CSRF proofs, account links,
provider credentials, private campaign data, certificates with private keys,
and database exports out of source, logs, screenshots, and public issues.

Use the repository's private vulnerability reporting if enabled, or contact a
maintainer privately. Include the affected revision, impact, and a reproduction
using synthetic data. If a credential was exposed, revoke or rotate it and
coordinate repository history or snapshot cleanup with the maintainer.

See the [configuration and isolated verification guide](README.md#configuration-reference).
