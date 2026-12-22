# Access control, roles, object permissions, and API tokens

This page is the reader-facing description of the access-control model enforced
by the AIST API. It describes the current implementation, not a future design
and not a compliance certification. The effective decision is a hybrid of
role-based access control (RBAC) and resource attributes:

> **Allow only when the authenticated principal, organization scope, object
> path, named action, role permission, project override, and token scope all
> allow the request. An explicit project denial wins.**

![AIST effective authorization flow](../assets/access-control-and-roles.svg)

## Security properties

- Authorization is enforced by the server on every protected request. Client
  `PermissionGate` components only remove unavailable controls from the UI.
- Organization membership is the tenant boundary. A standalone project grant
  does not grant access outside an organization membership.
- Protected object lookup follows the ownership path from organization to
  project and then to versions, pipelines, tests, findings, launch settings,
  integrations, and work-item data. A guessed identifier outside the effective
  scope resolves as not found.
- AIST roles are hierarchical: `Reader < Writer < Maintainer < Owner`. Higher
  roles include the lower AIST capabilities listed on this page.
- Full organization access can be narrowed for one project without changing
  access to other projects. Restricted membership is an allow-list of projects.
- Platform administrators decide which repositories are imported, which build
  scripts build them, and which launches are configured; no organization role
  reaches those operations. GitHub pull requests from an imported repository's
  own branches and existing schedules also start builds. The repository's own
  content, which its contributors author, runs in the build as trusted code
  (see [security boundaries](threat-register.md)).
- An AIST personal access token (PAT) is bound to one organization and can only
  reduce the permissions of its current owner.
- Non-superuser DefectDojo global roles are rejected by a Django security check.
  They are not an alternative path around AIST organization membership.
- The DefectDojo foundation embedded in the application resolves findings
  through the same organization scope, so there is one definition of access
  rather than a second one behind the embedded views.

## Principals and authorization modes

| Principal or endpoint mode | Purpose | Authorization boundary |
|---|---|---|
| Human user with a session | Browser and interactive API use | Current organization/project role and object scope |
| Human user with an AIST PAT | Automation against the AIST API | Same current user permissions, intersected with one token organization and `read_only` or `read_write` scope |
| Superuser (platform administrator) | Platform administration and recovery | Global bypass for AIST object querysets; an AIST PAT still narrows a superuser to its token organization |
| Platform-administrator endpoint mode | Project lifecycle, build scripts, launching, repository import, and DAST operation | `PLATFORM_ADMIN`, or a resource policy with the platform-administrator audience: authenticated superuser via session or stock DRF token; every organization role and every AIST PAT is rejected. These endpoints are mounted only under `/aist-admin/api/v2/aist/` |
| Internal service principal | Pipeline and AI callbacks that are not tenant-user CRUD | `INTERNAL_SERVICE`: the same superuser check as platform-administrator endpoints; AIST PATs are rejected |
| `PUBLIC` endpoint mode | Login, self-scoped account/token operations, callbacks with their own validation, or non-tenant reference data | Does **not** mean every endpoint is anonymous; its explicit authentication and validation still apply |

Passwords are accepted by the sign-in endpoints (the AIST sign-in and the
administrator sign-in page) and by the embedded platform's token endpoint under
`/aist-admin/api/`, which only a signed-in platform administrator reaches; no API
accepts HTTP Basic credentials. Sign-in, password and token endpoints accept only a
browser session. After ten failed passwords for one account, counted across every
sign-in channel, every client address and every username or email spelling of the
account, it cannot sign in with a password for 30 minutes
(`DD_AIST_LOGIN_LOCKOUT_MINUTES`) or until an administrator resets the lockout.
AIST request throttles count in the cache shared by every web worker, keyed by the
client address nginx reports rather than by a client-supplied `X-Forwarded-For`;
the administrator sign-in page keeps the embedded platform's per-process rate
limit, which does not block by default.

`aist-service` is the provisioned internal-service account. Internal-service
authorization checks the authenticated account's `is_superuser` property; it
does not require that exact username. See
[Current limitations](#current-limitations).

## Role capability matrix

Google sign-in verifies identity. A pending request grants no access.
Existing password users keep their memberships and other sessions while a
request is pending. Starting Google sign-in logs out the current browser. A platform administrator handles these requests and manages
superuser privileges. Organization identity restrictions and account
linking are described in [Google sign-in](../integrations/google-sign-in.md).

Every check mark assumes that the target object is inside the user's effective
organization and project scope. A role never makes an object from another
organization visible.

| AIST capability | Reader | Writer | Maintainer | Owner |
|---|:---:|:---:|:---:|:---:|
| View permitted projects, source versions/files, pipelines, logs, tests, findings, and finding exports | ✓ | ✓ | ✓ | ✓ |
| View own account and visible organization memberships | ✓ | ✓ | ✓ | ✓ |
| View the non-secret work-item provider list for a permitted organization | ✓ | ✓ | ✓ | ✓ |
| Edit finding fields, severity, status, notes, duplicate state, and bulk status | — | ✓ | ✓ | ✓ |
| Close/reopen findings and approve risk acceptance | — | ✓ | ✓ | ✓ |
| Create, update, or remove finding work-item links | — | ✓ | ✓ | ✓ |
| Preview or import a report into a project | — | — | ✓ | ✓ |
| Delete a finished pipeline | — | — | ✓ | ✓ |
| Edit project tags | — | — | ✓ | ✓ |
| Manage project integration overrides, except for platform-administered integration types | — | — | ✓ | ✓ |
| View membership/integration management data; manage members, work-item providers, and integrations other than platform-administered ones | — | — | ✓ | ✓ |
| Assign Reader, Writer, or Maintainer membership/project roles | — | — | ✓ | ✓ |
| Assign, edit, or remove an Owner role | — | — | — | ✓ |
| Create a `read_only` AIST PAT for a visible organization | ✓ | ✓ | ✓ | ✓ |
| Create a `read_write` AIST PAT | — | ✓* | ✓* | ✓* |
| Create a new organization | — | — | — | — |

\* Non-administrators need `Finding_Edit` on at least one product in the selected
organization to create a `read_write` PAT. A superuser may create one in an
empty organization. Each request still requires the owner's current permission
for the specific resource and stays within the selected organization.
Creating an organization requires platform administrator access. A personal
access token is bound to a single existing organization, even for a superuser.

The server returns `allowed_actions` for the account, each organization,
each project, member, invitation and organization integration. The account also
lists the integration types it may create, and each project in the project list
names the integration types the caller may override for it. Global navigation uses the account actions.
Organization controls use the current organization’s actions. Finding and
project controls use the selected project’s actions. A read-only token receives
no mutation actions. Role names and icons describe the membership. They confer no authority in the browser.

The membership options endpoint supplies the default role, available role
choices and manageable projects. With a member selected, it also returns the
current project roles and the choices for each project. AIST Admin and Client UI
display these decisions. AIST checks the same policy again when saving changes
and when activating an invitation. The project query and the editor both
resolve direct membership, group access, restrictions, overrides and denials
through `ProductAccess`.

Role management has two additional guards:

- an actor cannot assign a full organization role higher than their own;
- editing/removing an Owner, assigning an Owner at organization or project
  level, and replacing an existing project Owner require the owner-grant
  permission; the last organization Owner cannot be demoted or removed.

The upstream `API_Importer` enum still exists for DefectDojo compatibility, but
it is intentionally excluded from AIST's assignable roles and management UI. It
must not be treated as an AIST role between Reader and Writer.

### Platform-administrator operations

A project's build script, base image, source, and launch decide what code runs
on a worker host, with that host's Docker trust (see
[security boundaries](threat-register.md)). These operations therefore belong
to platform administrators, not to any organization role:

- creating and deleting projects, adding source versions, and importing
  repositories from GitHub, GitLab, Gerrit, or Gitea;
- editing build scripts and builder base images, and regenerating a script;
- starting and stopping pipelines; managing launch configurations, their
  actions, schedules, and the launch queue;
- requesting AI triage for selected findings and removing an AI result;
- importing, replacing, synchronizing, and disabling a DAST integration,
  onboarding and binding DAST targets, and reading DAST token accounting and
  work queues.

Platform administrators perform them on the administrative pages under
`/aist-admin/aist/` or through the platform-administrator API under
`/aist-admin/api/v2/aist/`. An endpoint declares this audience in its
authorization policy, and the base view then admits only a superuser
authenticated by session or stock DRF token, before any object lookup. An
organization Owner receives a denial even for a project of its own
organization, and a PAT is refused even when its owner is a superuser.

### Platform-administered integrations

DAST and build environment integrations belong to an organization but are
platform-administered. Maintainers and Owners see them in the organization's
integration list, with an empty `allowed_actions`, and cannot create, change,
validate, or delete them or override them for a project. A change to an
existing one is answered as not found; creating one or overriding it for a
project is refused. Every other integration type, including VPN, remains
manageable by Maintainer and Owner, together with its secrets and project
overrides.

For a manual result import, organization roles select a prepared DAST target
through the scoped launch-options API, which returns selection labels and the source-repository
requirement, without provider schemas, binding parameters, or operator
diagnostics.

## Named actions and underlying permissions

Every AIST API class declares its authorization mode. Resource policies govern
tenant operations; a policy with the platform-administrator audience still
scopes objects through its actions but first admits platform administrators
only. `PLATFORM_ADMIN` covers administrator endpoints with no tenant object,
and `INTERNAL_SERVICE` restricts service endpoints. `PUBLIC` also
covers authenticated operations such as organization creation, which requires
an explicit administrator check. For resource policies, safe HTTP methods use
the declared read action and mutating methods use the declared write action,
unless the endpoint explicitly declares a non-mutating POST. The central action
map is:

| Named AIST action | Underlying DefectDojo permission | Minimum AIST role | Typical protected objects/operations |
|---|---|---|---|
| `PRODUCT_READ` | `Product_View` | Reader | Product, AIST project, version, pipeline, source file, launch data |
| `FINDING_READ` | `Finding_View` | Reader | Finding lists, details, notes, work-item links |
| `TEST_READ` | `Test_View` | Reader | Test detail |
| `ENGAGEMENT_READ` | `Engagement_View` | Reader | Engagement detail |
| `ORG_READ` | `Product_Type_View` | Reader | Organization lookups for work-item providers |
| `ORG_MANAGE_READ` | `Product_Type_Manage_Members` | Maintainer | Membership and sensitive organization configuration reads |
| `FINDING_EDIT` | `Finding_Edit` | Writer | Finding mutations and work-item-link mutations |
| `RISK_ACCEPT` | `Risk_Acceptance` | Writer | Risk-acceptance approval |
| `PROJECT_OPERATE` | `Product_Edit` | Maintainer | Report import, pipeline deletion, project tags, project integration overrides; object scope of platform-administrator project endpoints |
| `PROJECT_CREATE` | `Product_Type_Add_Product` | Maintainer | Object scope of platform-administrator repository import |
| `ORG_MANAGE` | `Product_Type_Manage_Members` | Maintainer | Members, integrations other than platform-administered ones, work-item providers |
| `PROJECT_OWNER_GRANT` | `Product_Member_Add_Owner` | Owner | Project Owner assignment, replacement and removal |
| `OWNER_GRANT` | `Product_Type_Member_Add_Owner` | Owner | Organization Owner assignment |

The "Minimum AIST role" column is enforced by AIST itself, in
`aist/roles.py` (`MINIMUM_ROLE_FOR_PERMISSION`), not inherited from DefectDojo.
DefectDojo 3.x releases role-based authorization to its paid plugin, where
`get_roles_for_permission` returns no roles at all; a platform whose tenant
isolation read that table at runtime would scope every non-superuser to nothing.
The permission column remains the shared vocabulary that
`aist/authz/policy.py` maps each action onto. A permission that reaches tenant
scoping without a declared minimum role raises rather than resolving to an empty
role set, so a missing row fails where it was introduced instead of silently
denying every request.

The role is only the permission source. The object still has to be returned by
the corresponding organization-scoped queryset. Fine-grained membership code
also checks `Product_Member_Add_Owner` when a per-project Owner grant is touched.

### Embedded foundation surfaces

Parts of the embedded DefectDojo foundation — risk acceptance, report
rendering, metrics — authorize their own finding queries instead of going
through an AIST endpoint. AIST supplies the organization scope those queries
use, so they return exactly the findings the AIST API would return for the same
user, with project overrides, denials, and token organization already applied.

A foundation read intent resolves to the Reader tier of the table above and an
edit intent to the Writer tier. An intent with no equivalent on the AIST ladder,
including deletion and staff-only operations, resolves to no access rather than
borrowing a nearby tier.

## Object scope and project-level permissions

The canonical protected ownership paths are:

![AIST protected object hierarchy](../assets/access-control-object-hierarchy.svg)

Solid arrows show ownership and the authorization path. Dashed arrows show an
optional association: a pipeline can reference a project version, and a
provider-backed work-item link can reference an organization provider. Manual
work-item links have no provider.

`AISTProject` does not carry a second organization field. Its organization is
derived from `project.product.prod_type`, avoiding two tenant identifiers that
could disagree.

### Full member

A full member receives the organization role on every project, with two local
ways to narrow it:

1. `ProjectAccessDenial` removes all access to that project.
2. A per-project `Product_Member` role replaces the organization role for that
   project and may only be equal or lower.

The downgrade cap is checked when a grant is written and again when objects are
read. A rogue higher project-role row created outside the AIST membership service
is ignored as an elevation and the full member falls back to the organization
role.

### Restricted member

A restricted member has a baseline organization membership but receives no
project access from it. Each explicit `Product_Member` grant is an allow-list
entry and defines that project's effective role; zero grants means zero visible
projects. Because the baseline Reader record is not an effective project role,
a restricted project's Writer or Maintainer grant is intentional role
assignment, not an override above Reader. Owner grants still require an Owner
actor.

Grant and revoke operations lock the target project row, so concurrent changes
cannot leave both an allow grant and denial as the accidental outcome. Resetting
a member to full access deliberately clears project grants and denials; only a
member who manages every project carrying one of those overrides may reset it.
An open pipeline log stream that is about to send a line more than 30 seconds
after it last checked asks again whether its reader may still read the
pipeline, and ends instead of sending once the answer is no.

### Group-derived roles

Organization roles may also come from a DefectDojo product-type group. The
highest qualifying direct or group role supplies the permission, while the same
organization, object, restriction, denial, and token filters continue to apply.

## AIST personal access tokens

An AIST PAT has the wire prefix `aistpat_` and belongs to exactly one user and
one organization.

| Token property | `read_only` | `read_write` |
|---|---|---|
| Who can create it | Any authenticated user for a visible organization | Superuser or user with current `Finding_Edit` on a product in that organization |
| Read requests | Allowed when the owner's current role and object scope allow | Allowed when the owner's current role and object scope allow |
| Mutating requests | Denied, except endpoints explicitly classified as non-mutating POST reads | Evaluated against the owner's current named-action permission and object scope |
| Tenant reach | Exactly the token's organization | Exactly the token's organization |
| Platform-administrator API and vendor API under `/aist-admin/` | Rejected | Rejected |
| Internal-service endpoints | Rejected | Rejected |

Token lifecycle and storage controls:

- the plaintext token is returned exactly once at creation;
- only a Django password-hasher digest, a public lookup identifier, and the last
  four secret characters are stored;
- every token expires: at most 365 days after creation, and a token created
  without an expiry gets the full 365 days; a token that had no expiry before the
  upgrade expires 365 days after the upgrade; expiry is checked on every
  authentication;
- tokens are listed, created and deleted only from a browser session, so a PAT
  cannot create, delete or outlive another token; changing or resetting the
  password, signing out everywhere and switching to Google sign-in revoke every
  token of the account;
- the owner can delete their token; removing the owner from an organization
  revokes every still-active PAT for that organization; signing out of all
  sessions, setting a password from a reset link, and switching the account to
  Google sign-in revoke all of the owner's PATs and end the owner's sessions;
- a disabled account, expired token, or revoked token cannot authenticate;
- authentication refreshes `last_used_at` on a best-effort one-minute interval.
  Concurrent requests may refresh it together.
- roles and project scope are queried again for each request, so a PAT does not
  retain rights removed from its owner.

A PAT is a bearer credential. `read_write` means that the token may attempt
unsafe HTTP methods; it is **not** a grant of every write action. Effective
access remains the intersection:

```text
owner's current role permissions
AND token organization
AND full/restricted project scope
AND object ownership path
AND token read/write scope
```

## Enforcement points

- [`aist/authz/policy.py`](../../aist/authz/policy.py) is the single named
  action-to-permission and resource-to-queryset map, and declares which rows
  of a tenant resource only a platform administrator may change.
- [`aist/authz/base.py`](../../aist/authz/base.py) requires every concrete AIST
  API class to declare `ResourcePolicy`, `PUBLIC`, `INTERNAL_SERVICE`, or
  `PLATFORM_ADMIN` at import time, enforces the administrator check for
  platform-administrator and internal-service declarations so that a subclass
  cannot weaken it, and supplies the tenant-scoped object resolver.
- [`aist/admin_api_urls.py`](../../aist/admin_api_urls.py) is the only mount
  point for platform-administrator endpoints.
- [`aist/queries.py`](../../aist/queries.py) computes effective organization,
  project, nested-object, group, superuser, and token scope.
- [`aist/authz/vendor_filters.py`](../../aist/authz/vendor_filters.py) answers
  the embedded foundation's own finding authorization with that same scope.
- [`aist/members/service.py`](../../aist/members/service.py) owns membership,
  role assignment, project grants/denials, last-Owner safety, and membership
  removal.
- [`aist/authentication.py`](../../aist/authentication.py),
  [`aist/api/tokens.py`](../../aist/api/tokens.py), and
  [`aist_site/middleware.py`](../../aist_site/middleware.py) implement PAT
  authentication, lifecycle, one-organization binding, and method scope.
- [`aist/checks.py`](../../aist/checks.py) rejects non-superuser global roles.

## Standards alignment

This mapping explains design alignment; it is not evidence of certification.

| Standard or guidance | AIST implementation alignment |
|---|---|
| [OWASP ASVS 5.0, V8 Authorization](https://github.com/OWASP/ASVS/blob/v5.0.0_release/5.0/en/0x17-V8-Authorization.md) | Named function permissions, data-specific object queries, server-side enforcement, and explicit cross-tenant controls address V8.1.1, V8.2.1, V8.2.2, V8.3.1, and V8.4.1. |
| [OWASP Authorization Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html) | Least privilege, deny-by-default endpoint declarations, validation on every request, object-level checks, and authorization test coverage are explicit design goals. |
| [OWASP API1:2023 Broken Object Level Authorization](https://owasp.org/API-Security/editions/2023/en/0xa1-broken-object-level-authorization/) | IDs are resolved through permission-filtered, tenant-scoped querysets instead of unrestricted model lookup. |
| [OWASP API5:2023 Broken Function Level Authorization](https://owasp.org/API-Security/editions/2023/en/0xa5-broken-function-level-authorization/) | Each endpoint declares a named read/write action; role and action checks are server-side. |
| [NIST RBAC](https://csrc.nist.gov/Projects/Role-Based-Access-Control) / INCITS 359-2012 | Reader, Writer, Maintainer, and Owner form a role hierarchy that assigns permissions over operations and objects. |
| [NIST SP 800-162, Attribute Based Access Control](https://csrc.nist.gov/pubs/sp/800/162/upd2/final) | The RBAC result is intersected with subject attributes (membership, group, superuser), object attributes (ownership path), action, project scope, denial, and token organization. |
| [NIST SP 800-207, Zero Trust Architecture](https://csrc.nist.gov/pubs/sp/800/207/final) | Network location does not grant tenant access; the principal, action, and resource are authenticated/authorized for each request. |
| [IETF RFC 9700 section 2.3, Access Token Privilege Restriction](https://www.rfc-editor.org/rfc/rfc9700.html#section-2.3) | AIST PATs apply minimum-privilege ideas through organization and read/write restriction. They are proprietary PATs, not OAuth access tokens, so this is principle alignment rather than OAuth conformance. |

## Current limitations

- `INTERNAL_SERVICE` and platform-administrator endpoints authorize any
  authenticated superuser using a session or stock DRF token. The deployment
  intends `aist-service` for service calls, but the authorization barrier is not
  cryptographically bound to that service identity.
- AIST PATs are bearer tokens: they are not sender-constrained, do not carry an
  OAuth audience, and can be replayed if stolen until expiry, deletion, account
  disablement, or membership removal.
- PATs live at most 365 days. Rotation is replace-and-delete rather than an
  automatic rotation protocol.
- PAT scopes are deliberately coarse (`read_only` or `read_write`). They do not
  select individual actions, projects, source IPs, devices, or time windows;
  role and object authorization provide the finer boundary.
- Superuser is an intentionally broad break-glass/platform-administration
  bypass. Separation of duties, approval workflow, and just-in-time elevation
  for superuser access are operational controls outside this role model.
- The server re-evaluates current authorization on each request, but the model
  does not make contextual risk (device posture, request origin, or behavioral
  signals) part of the decision.
