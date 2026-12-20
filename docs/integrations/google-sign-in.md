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

Open **Users → Organization sign-in** in `/aist-admin/` and select the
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

The admin page can also edit the same Google Auth integration stored through the
client portal. It does not create a second credential store. Its sign-in link
opens the general entry page; applicants do not select an organization.

### How AIST selects an OAuth client

**Continue with Google** opens an email form before redirecting to Google:

1. For a prepared or approved account, AIST uses its assigned sign-in organization.
2. Otherwise, an existing user's single enabled organization membership can select
   the organization. If this does not identify one organization, AIST matches the
   email domain against Organization Workspace domains. Exactly one match is
   required. Domain routing is available for new users without a membership.
3. If there is no organization client, AIST uses the instance client from the
   environment. This also covers corporate addresses without a Workspace mapping.
   Ambiguous domain matches fail closed. An inactive organization integration
   never falls back to the instance client.

The typed email only chooses credentials. Google must verify the identity; a
domain-routed login also requires the expected Google `hd` claim. Routing never
creates a user, membership or permission. When AIST cannot identify an organization,
an applicant using the instance client can submit an unassigned request. Approval
still requires an eligible organization. After approval, the assigned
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
2. An unknown identity receives a pending-request page. It has no authenticated
   AIST session, user account or organization membership. The page shares the
   client portal's public-page theme and offers **Check request status**.
3. Platform administrators see the request under **Users → Access requests**.
   AIST also attempts an email notification after saving a new request. The
   queue remains authoritative if email delivery fails. The list defaults to
   pending requests; email and status filters also expose decision history.
4. An administrator selects an eligible organization and one access level:
   organization membership with a role, selected projects with a role, full
   platform administration, or preservation of an existing account's rights.
   Organization and access-level changes update the relevant fields through
   HTMX; project selection uses the platform's existing searchable Chosen
   widget. **Update available fields** provides a regular form fallback.
5. Approval binds the Google identity and assigns access atomically. The person
   signs in again. Ordinary members enter the client portal; platform
   administrators enter `/aist-admin/`.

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

A full platform administrator can access every organization and all
administration. Assign this only through the explicit platform-administrator
choice. It is not inferred from the user's domain, email or Google Groups.

A rejected request remains rejected on subsequent sign-in attempts. Repeated
attempts do not create additional requests or notifications. The request record
retains the decision, its administrator and time.

Deleting an approved AIST user removes their Google connection. When that Google
identity signs in again, AIST reopens the retained request for fresh administrator
approval and sends one notification. Previous permissions are not restored; the
administrator assigns access again. Earlier decisions remain in model history.
Deactivated accounts and rejected requests cannot use this path to regain access.

## Prepare a known user by email

For security-team onboarding, create an individual user through the existing
**Users → New User** form and assign the intended administrator flags. From the
user's details, select **Set up Google sign-in**, choose the organization's
identity policy, and confirm the switch to Google. Share the Google sign-in
link with that person.

Preparation preserves the user ID and permissions, disables password sign-in
and revokes existing browser sessions. The first matching Google identity can
connect during the approval window when Google is authoritative for the email:
a Gmail address or a managed Workspace identity. The default window is 24 hours
and is configurable with `AIST_GOOGLE_LINK_TTL` in seconds. After it expires,
another administrator can prepare the account again.

Matching an existing account's email is **not** a general linking mechanism.
Without preparation, an administrator must explicitly approve the request's
connection to that account. For a Google account using an external email
address outside Workspace, preparation still requires this manual identity
review. Independently confirm ownership before connecting an existing account,
especially one with administrator privileges.

Established connections use Google's stable subject identifier. A different
Google identity cannot inherit the connection by acquiring the same email.
Changing an account's email does not transfer its Google identity.

## Operate and recover access

Keep an individual local administrator account available for recovery. Preparing
your own account is refused; a second administrator must perform the change.
Google-managed accounts cannot use password sign-in or AIST password reset.
Existing API tokens retain their existing scopes and lifecycle; switching the
browser sign-in method does not revoke automation credentials.

Disable the AIST user to withdraw their access. Membership and project changes
continue to take effect through the existing RBAC rules. A Workspace suspension
prevents future Google authentication but is not an AIST deprovisioning feed:
disable the AIST account and revoke its API tokens as part of offboarding.

To change an approved user's access, open their existing **Edit User** page in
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
