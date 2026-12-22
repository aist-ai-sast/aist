# Source File Access

This flow reads a single source file of a stored project version. Two consumers
use it: the file endpoint, which returns the file to an authorised AIST user,
and the deduplication backfill, an operator maintenance command that
fingerprints the source lines older findings point at, so a finding whose code
moved between versions can still be recognised as the same finding. Both go
through one reader, so a file is located, guarded, and fetched the same way for
either. An uploaded archive is read from its extracted project-version
directory; a Git version is fetched from its repository at the selected ref.

![Source file access flow](../assets/source-file-access.svg)

## Start with an authorised version

The file endpoint resolves the requested project version from an authorised
project-version queryset with product view permission. The requested path is
used only after that version is selected. A caller cannot choose a VPN tunnel,
repository binding, or organization by request parameter. The backfill reads
the version and path recorded in each finding's stored source link.

Source links are root-relative AIST API paths containing a project-version ID
and an encoded file path. The browser opens them on the current AIST origin, so
moving the installation does not send source requests back to its former host.
The deployment migration converts previously stored absolute links to this
format; there is no browser fallback to an old origin.

The standalone DefectDojo upload/enrichment command writes SCM links for external
DefectDojo installations. It refuses an AIST `/aist-admin` destination; AIST
imports must use the platform import flow so source metadata follows this contract.

## Refuse a path outside the source

Before any source is read, the reader refuses a path that is empty, absolute,
contains a parent-directory (`..`) segment, or contains a NUL character. The
check is the same for an archive and a repository, and a refused path is
reported as a missing file: the endpoint returns not found and the backfill
skips the finding.

## Read an uploaded archive

For a `FILE_HASH` version, AIST extracts the stored archive on first need and
reads the requested file from that extraction; the endpoint streams it rather
than loading it whole. A file that resolves outside the extraction root, for
example through a link, is treated as absent, and so is every file of an
archive that cannot be extracted. If the version has no archive or the
requested file is unavailable, the endpoint returns not found.

Whatever its source, the file comes back as an `application/octet-stream`
attachment with `X-Content-Type-Options: nosniff` and a
`Content-Security-Policy: sandbox; default-src 'none'` header, so a browser
downloads it instead of rendering it, and markup in a tenant's file (an HTML
page or an SVG with a script) cannot run on the AIST origin. The Findings view
reads the bytes as text and is unaffected.

## Fetch a Git version

For `GIT_BRANCH`, the reader uses the last resolved commit when present and
otherwise the configured branch. For `GIT_HASH`, it uses the stored version
value. The ref must be a valid Git ref name: a version whose ref is not, for
example one with a `..` component, is refused on creation, and a file request
against such a stored ref is reported as a missing file without contacting the
host. A pipeline workspace is never used because pipeline workspaces are
per-run and ephemeral.

A file is downloaded from the address of the integration the repository is
bound to, never from the repository address the SCM reported at import, which
serves only as the browser link. Each binding reads its own files: GitHub from
the contents API of the GitHub App installation's API, Gitea from the
integration's raw-file API, GitLab through the GitLab API client, and Gerrit
through its REST content endpoint, whose base64 body the binding decodes. Each
request carries the binding's credentials; GitHub, Gitea and Gerrit reads follow
no redirect, and GitLab reads stay on the integration's address. A repository
without a bound integration is read only when it is a github.com repository,
anonymously from github.com's raw-content host. Any other unbound repository,
and a bound one whose integration names no server, is reported as a repository
AIST cannot read (`502`, code `scm_source_unreadable`), not as a missing file;
an address the outbound policy refuses is reported with code
`scm_destination_refused`. A project without a repository has no Git source to
read.

The clone address a build or analysis uses is built the same way, from the
integration's address, or `github.com` for an unbound github.com repository;
there is no clone address otherwise. The clone runs as a `git` process, which
the outbound address policy does not check: only its origin is fixed.

## Route VPN-protected source access

For a repository whose source access resolves to an active VPN integration, the
fetch goes through a warm HTTP CONNECT proxy for that VPN, for both consumers. A
Celery worker starts or reuses one warm sidecar per VPN integration; the UI can
ask to prewarm it when findings become visible. If the endpoint's fetch reaches
a cold proxy, it queues a warm-up and returns `202` with a retry interval. The
backfill does not warm the proxy: a file it cannot reach is skipped and counted,
and a later run can annotate it. Public repositories use no proxy.

The warm egress pool is distinct from the short-lived VPN sidecar created for
a pipeline run. Idle warm sidecars are reaped, and the pool also enforces a
maximum count.
