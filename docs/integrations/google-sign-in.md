# Google sign-in

Google authenticates a person's identity; AIST decides whether that person may
enter and what they may access. Each person uses their own AIST account. Google
Groups do not assign AIST roles. Organization and project permissions continue
to follow [AIST access control](../security/access-control-and-roles.md).

## Configure Google Cloud

Use **Google Cloud Console**, in a project your company manages. Existing Google
Workspace or Google Cloud subscriptions do not automatically register AIST as
an application.

1. Configure the application's branding, support contact and audience in
   **Google Auth Platform**. Choose an **External** audience if this deployment
   must support other Workspaces or personal Google accounts. An Internal
   audience limits the app to its own Google organization before AIST can
   evaluate its organization policies.
2. Create an OAuth client of type **Web application**.
3. Register the exact public HTTPS callback:
   `https://<aist-host>/auth/google/callback/`. The scheme, hostname and trailing
   slash must match the deployment. Use separate clients for different
   environments.
4. In the client portal, open **Integrations**, select the organization, and add
   **Google Auth**. Enter the client ID and client secret. Each organization has
   one Google Auth integration, including inactive integrations: edit the existing
   entry to rotate credentials. The secret uses AIST's encrypted integration
   storage, is never returned by the API, and a blank secret when editing keeps
   the stored value. Google Auth has no project override or VPN setting.
5. For applicants who have no organization client yet, optionally
   configure a separate instance client through `AIST_GOOGLE_CLIENT_ID` and
   `AIST_GOOGLE_CLIENT_SECRET` in deployment secret management (`.env.dev` for local
   development). This client must allow an External audience. Restart the web
   service after changing these environment variables. Organization credentials
   take effect when saved and do not require a restart.

The integration's **Validate** action checks credential format only. A complete
Google sign-in verifies the credentials, callback registration and audience.

The requested scopes are only `openid`, `email` and `profile`. AIST does not
request Gmail, Drive, directory management or domain-wide delegation. The
server uses django-allauth's authorization-code flow with PKCE and browser-bound
state. Google access and refresh tokens are not persisted.

For an External application, complete the publishing requirements shown by
Google Auth Platform. While testing, configure the permitted test users as
required by Google. See Google's [OpenID Connect setup](https://developers.google.com/identity/openid-connect/openid-connect).

### When Google Admin is needed

**Google Admin Console** is separate from GCP. A Workspace administrator may
need to permit this OAuth client under **Security → Access and data control →
API controls** if company policy blocks unconfigured applications. Grant only
the sign-in scopes required here. No Google Group synchronization or SAML
application is needed for this integration. See
[Workspace application access controls](https://knowledge.workspace.google.com/admin/apps/control-which-third-party-and-internal-apps-access-google-workspace-data).

## Configure an organization in AIST

Open **Users → Sign-in policies** in `/aist-admin/` and select the
organization. Policy values belong to that Organization in the database; they
are not deployment-wide domain settings.

| Mode | Eligible Google identities |
|---|---|
| Disabled | None |
| Selected Google Workspaces | Accounts whose Google-verified Workspace domain is in the organization's domain list |
| Selected email addresses | Verified Google identities with an email in the organization's list |
| Any Google account | Any Google identity with a verified email |

**Accept requests** controls whether eligible new people may apply. It does
not grant access. Existing approved accounts can continue signing in when new
requests are closed, provided the organization's identity policy still allows
them. Workspace checks use Google's hosted-domain claim, not an email suffix.

**Manage Google Auth in Integrations** opens the selected organization in
the client portal. Choose **Edit** on the Google Auth entry or **Add** to
create one. Sign-in policies stay in Admin.

### Joining with an invitation

Open **Accept invitation** in the email and use the exact invited address.
A matching Google identity can join even when new requests are closed.
A pending request for that identity and email can be fulfilled when it is
unassigned or for the same organization. A previous decision or a conflicting
request requires administrator review before Google can be used.
On the general sign-in page, a verified Gmail or managed Workspace
identity can accept a single matching invitation automatically. For other
addresses or several pending invitations, open the intended email link.
A wrong Google account leaves the link usable. Google sign-in from an
invitation creates a new account; when an AIST account already uses the
invited address, its owner signs in as usual and joins from the invitation
page. See [organization membership](../product/organization.md#users-and-projects)
for roles, expiration and resending.

### How AIST selects an OAuth client

**Continue with Google** opens an email form before redirecting to Google:

1. Superusers and signed platform invitation links require the instance OAuth
   client. A signed organization invitation link selects that organization's
   client. A prepared or approved member uses their assigned sign-in organization.
2. Otherwise, an existing user's single enabled organization membership can select
   the organization. If this does not identify one organization, AIST matches the
   email domain against Organization Workspace domains. Exactly one match is
   required. Domain routing is available for new users without a membership.
3. If there is no organization client, AIST uses the instance client from the
   environment. This also covers corporate addresses without a Workspace mapping.
   Ambiguous domain matches fail closed. An inactive organization integration
   never falls back to the instance client.

Public email routing ignores pending invitations. After Google verifies
the identity, AIST can match a single pending invitation. If the invitation
requires a different OAuth client, AIST redirects to Google for that client
before granting access. The email link selects the correct client immediately.

A domain-routed login also requires the expected Google `hd` claim. Routing never
creates a user, membership or permission. When AIST cannot identify an organization,
an applicant using the instance client can submit an unassigned request. Approval
still requires an eligible organization, except for a superuser, who belongs to
none. After approval, the assigned
organization's client is used when configured, so it must permit that person's
Google account. AIST cannot bypass an Internal audience or Workspace app policy.

The callback client selector is part of allauth's random, browser-bound state.
Each tab retains its own selected client; changing the selector invalidates the
state. No client secret is stored in the browser or OAuth state. Allauth performs
the OAuth exchange and ID-token validation through its standard Google provider
and [adapter hooks](https://docs.allauth.org/en/latest/socialaccount/adapter.html).

## Review an access request

1. The person chooses **Continue with Google**, enters their email and completes
   Google sign-in with that account.
2. An eligible new applicant without an invitation receives a pending-request page. It has no authenticated
   AIST session, user account or organization membership. The page shares the
   client portal's public-page theme and offers **Check request status**.
3. Platform administrators see the request under **Users → Access requests**.
   AIST also attempts an email notification after saving a new request. The
   queue remains authoritative if email delivery fails. The list defaults to
   pending requests; email and status filters also expose decision history.
4. An administrator selects an eligible organization and an organization
   role or separate roles for selected projects. Linking an existing account
   requires explicit confirmation and can preserve its current permissions.
   Requests cannot grant platform administration. A request from an existing
   superuser asks for no organization: approving it prepares the account as
   described below and sends no email. Share the sign-in link; the request closes
   when that person signs in with Google, which opens `/aist-admin/`.
5. For everyone else, approval binds the Google identity and assigns access
   atomically. The person signs in again and enters the client portal.

Request and approval emails use the shared AIST email layout, with an action
button and a plain-text alternative. Approval links open Google sign-in; they
do not contain a password-reset token or grant access by themselves.

Email action links use the deployment's `PUBLIC_BASE_URL`, which defaults to
`DD_SITE_URL`. Set both to the instance's browser-facing origin, including its
published port (for example, `https://localhost:8443` for local development).
Each deployment has its own origin; an SSH connection address does not set it.
`AIST_EMAIL_LOGO_URL` optionally points to a shared, publicly reachable logo.
It changes only the image source, never sign-in, approval or password links.
When omitted, the logo is served from the instance itself. Recreate the web and
worker containers after changing these environment settings.

A rejected request remains rejected on subsequent sign-in attempts. Repeated
attempts do not create additional requests or notifications. The request record
retains the decision, its administrator and time.

Deleting an approved account removes its Google connection and permissions.
When the identity is eligible to apply again, the first new request reopens
a retained approval or creates a request and notifies administrators. A direct
invitation does not create a request. Earlier decisions remain in model history.
Deactivated accounts and rejected requests cannot use this path to regain access.

## Prepare a known user by email

For an existing password account, open **Users → Directory**, select the
account and choose **Set up Google sign-in**. Select a sign-in organization
for a regular member. Superusers use the instance client. Share the Google
sign-in link with the account owner.

Preparation leaves the password and sessions in place. A successful connection
disables password sign-in and ends previous browser sessions. The first matching
identity can connect during the approval window when Google verifies ownership
through a Gmail address or a managed Workspace identity. The default window is 24 hours
and is configurable with `AIST_GOOGLE_LINK_TTL` in seconds. After it expires,
another administrator can prepare the account again.

Matching an existing account's email is **not** a general linking mechanism.
Without preparation, an administrator must explicitly approve the request's
connection to that account. External addresses outside Gmail and managed
Workspace require manual identity verification for regular accounts.
Existing superusers can switch to Google only through preparation with
a Gmail or managed Workspace identity and the platform OAuth client.

Established connections use Google's stable subject identifier. A different
Google identity cannot inherit the connection by acquiring the same email.
Changing an account's email does not transfer its Google identity.

## Operate and recover access

Keep an individual local administrator account available for recovery. Preparing
your own account is refused; a second administrator must perform the change.
Google-managed accounts cannot use password sign-in or AIST password reset.
Connecting Google to an account revokes its personal API tokens; create new ones
for automation that used them. A platform administrator's stock API token stays
valid until it is reset separately.

Disable the AIST user to withdraw their access. Membership and project changes
continue to take effect through the existing RBAC rules. A Workspace suspension
prevents future Google authentication but is not an AIST deprovisioning feed:
disable the AIST account and revoke its API tokens as part of offboarding.

To change an approved user's access, open their existing account profile in
`/aist-admin/`. The **AIST access** section manages organization roles, individual
project grants and restrictions, and membership removal. These changes apply
immediately through the same membership controls as the client portal. The
account form above it controls active status and global superuser access; save
that form separately. A superuser has full platform access regardless of the
organization roles displayed below.

Google browser sessions default to eight hours, configurable through
`AIST_GOOGLE_SESSION_AGE` in seconds. Organization identity policies are
rechecked on Google sign-in; changing a policy does not itself terminate an
already established session. Use account deactivation when immediate withdrawal
is required.

If sign-in fails, check the exact callback registration, OAuth audience,
Workspace app policy, AIST organization's policy and account active status.
For a prepared account, also check the preparation expiry. For missing emails,
review the saved request in Users and check application mail delivery logs.
