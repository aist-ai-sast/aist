# GitHub integration

GitHub can provide source repositories and GitHub Issues. These are separate
capabilities: repository access uses a GitHub App installation, while issue
synchronization uses a work-item provider.

## Source repositories

### Authentication

AIST uses a GitHub App installation rather than storing a long-lived repository
token on the organization integration. The user installing the App selects the
repositories AIST may access. AIST obtains short-lived installation tokens when
it needs repository metadata or source access.

GitHub Enterprise Server can use a configured API base URL. GitHub Enterprise
Server instances reachable only through an organization VPN are not currently
supported for the GitHub App SCM path.

### Import a repository

Repository import is a
[platform-administrator operation](../security/access-control-and-roles.md#platform-administrator-operations).

1. On the administrative AIST projects page, select **Connect GitHub**.
2. Install or update the AIST GitHub App and select the repositories to expose.
3. Return to AIST and list repositories from the installation.
4. Select one or more repositories and import them.

GitHub returns the administrator to AIST through the App's **Setup URL**, which
must point to `/aist-admin/api/v2/aist/github/import/connect/callback/` on the
AIST host. The address `/api/v2/aist/github/import/connect/callback/`
redirects there with its query string, so an App whose Setup URL names it
keeps working. The connection's signed state carries only the administrator, a
one-time nonce, and the target organization; the return is accepted only for
the administrator who started the connection.

AIST records the repository identity, its actual default branch, and detected
languages for analyzer selection.

### Pull requests

When a pull request is opened or updated in an imported repository, AIST
records its head commit as a source version of the project and queues a SAST
run for it, unless that commit already has an unfinished run. A version created
this way builds with the project's newest script revision, or with a project
copy of the shared default when the project has none. A pull request whose head branch lives in a fork starts nothing:
its code comes from outside the repository, and a build would run that code on
a worker host.

## GitHub Issues

Create a GitHub work-item provider for the organization. A dedicated personal
or fine-grained token may be supplied. When no provider token is present and
the provider names no address, AIST can reuse an available GitHub App
installation owned by the same organization; the installation token is sent
only to that installation's API, never to an address configured on the
provider. The GitHub API address of a GitHub integration cannot change after
it is created.

The repository is normally derived from each issue URL. GitHub issue state is
normalized as follows:

| GitHub issue | AIST category |
|---|---|
| Open | Open |
| Closed | Done |
| Closed as not planned | Cancelled |

GitHub Issues synchronization can use the VPN attached to the work-item
provider, independently of the SCM limitation above.

See [work-item links](../product/work-item-links.md) for refresh behavior and
the effect of ticket status on findings.
