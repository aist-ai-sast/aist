# Organization

An AIST organization represents one client. It is the tenant that owns that
client's users, projects, findings, integrations, work-item providers, and
configuration.

![What an AIST organization owns](../assets/organization.svg)

## Tenant contents

An organization owns its product type and AIST projects. Each project owns
source versions, pipeline runs, findings, launch configuration, and review
history. Organization configuration holds Google Auth, SCM, VPN, AI, DAST, Slack, email, and
build environment integrations, plus work-item providers. Credentials remain with the
organization configuration rather than being copied to projects. DAST and build
environment integrations are visible to organization managers but managed by a
platform administrator; see
[platform-administered integrations](../security/access-control-and-roles.md#platform-administered-integrations).

## Users and projects

In **Users → Add user**, choose the organization role or set a role for each
selected project. Every address receives an invitation, and the answer is the
same whether or not an AIST account already uses it; access starts only when
the recipient accepts.

| Account | How the recipient accepts |
|---|---|
| New | Accepts the invitation with Google or creates an AIST password for the invited email |
| Existing | Signs in as the invited email, then chooses **Join** or **Decline** on the invitation page |
| Already a member | Refused; edit the member's existing access |
| Disabled | Cannot sign in to accept; a platform administrator must restore the account first |
| Platform administrator | Cannot become an organization member by any path; promotion to platform administrator ends the account's memberships, and organizations never list an administrator as a member |

The invitation page asks a visitor signed in with another account to sign out
first, and sends a signed-out visitor whose address already has an account to
sign in and back to the invitation.

**Invitations** shows delivery and acceptance separately. A sent message means
the mail backend accepted it. A pending invitation grants no access. Links
expire after seven days by default, configurable with `AIST_INVITATION_DAYS`.
Resending replaces the link. Revoke a pending invitation to cancel it.
After acceptance, manage the membership directly. Invitations from other
organizations to the same address stay open; the account accepts each one
separately.

Only a superuser can invite a new superuser or promote an existing user in
**AIST Admin → Users**. The account profile in Admin also controls email
changes. The client portal displays the address as read-only.
When removing platform access from an active Google account that has no
organization policy, select one of its memberships for future sign-ins.

An organization defines Google sign-in eligibility separately from its policy
for accepting unsolicited requests. See [Google sign-in](../integrations/google-sign-in.md)
for setup, routing and approval.

Users enter an organization through membership in its product type. Full
members receive their organization role across that client's projects;
restricted members receive only explicitly granted projects. Project-specific
rules for full members can reduce or deny access. Restricted members use their
explicit project grants as their actual capability, so a grant may be higher
than the baseline Reader membership; Owner grants retain the separate Owner gate.

The assignable AIST organization roles are Reader, Writer, Maintainer, and Owner.
To move a restricted member to an organization role, choose **Reset to full access**.
This clears project restrictions. Then choose the organization role.
An actor cannot change their own role or assign a role above their own effective
organization role. A manager cannot reset their own project restrictions.
If a group also grants membership in this organization, remove that inherited
access before removing the direct membership. This prevents a group role from
restoring project access when restrictions are cleared.

Removing a member clears that organization's project grants,
denials, and access-mode row and revokes the member's active personal tokens for
that organization. Tokens for other organizations are unaffected. An account
whose last membership is removed stays active and sees nothing until it accepts
another invitation.

Projects resolve project-capable organization configuration by integration type. Google
Auth is organization-only and cannot be overridden by a project. A project can
select a particular integration, override non-secret settings, or disable that
type. Members whose effective role on the project is Maintainer or Owner,
including a restricted member through an explicit project grant, set overrides
for every type except the platform-administered ones; DAST and build
environment overrides are set by a platform administrator. Selecting a particular organization integration also
needs access to the organization's integrations (Maintainer or Owner of the
organization). See [tenant isolation and access](../security/tenant-isolation-and-access.md)
and [project and source onboarding](project-and-source-onboarding.md).
