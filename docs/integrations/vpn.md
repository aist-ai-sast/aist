# VPN integration

A VPN integration lets AIST reach services that an organization exposes only
on a private network. It is an outbound route for selected integrations and
source operations; it does not place the AIST web application itself on the
client network.

The [VPN-routed operations](../data-flows/vpn-routed-operations.md) page shows
the two sidecar lifecycles and the runtime security boundary.

## Where the route is used

| Operation | Route selection |
|---|---|
| SCM validation, discovery, and import | VPN attached to the SCM integration, when configured |
| SAST and Claude-analysis source acquisition, builder access | VPN attached to the SCM integration that owns the repository, otherwise the project or organization VPN |
| Work-item status synchronization | VPN attached to the work-item provider |
| Interactive source-file fetch | Warm egress for the same VPN, resolved from the authorized project version |
| Deduplication backfill source read | The same warm egress, used only when it is already warm |
| DAST validation and execution | Only the VPN explicitly attached to the DAST integration |

AI-triage webhooks and Slack delivery do not currently use this route. Local AI
triage communicates with the local bridge rather than a client-owned system.

## Two sidecar lifecycles

Most worker operations use a short-lived sidecar. The worker starts it before
the outbound operation, passes either a proxy address or a shared container
network to the consumer, and removes it when the operation finishes.

Interactive source browsing uses warm egress because the web process neither
controls Docker nor waits for a VPN cold start. A worker starts or reuses one
warm sidecar for the selected VPN integration. A cold request returns a retry
response while warming is queued; idle sidecars are reaped and the pool is
bounded.

The two pools are independent. Browsing source files cannot reuse or block the
sidecar owned by a pipeline execution.

## Configure a VPN

1. In **Organization → Integrations**, create a VPN integration.
2. Upload the OpenVPN configuration and any credentials not embedded in it.
3. Save the integration and verify that it is active.
4. On the SCM integration, work-item provider, or DAST integration that needs
   private access, select this VPN.
5. Validate the consuming integration through the normal integration action.

Validating the VPN integration itself checks that its profile names a VPN
server; it sends nothing over the network, so it cannot be used to learn
whether an address answers. The tunnel is tested by the operation that uses
it. A new profile, CA certificate, client certificate, client key, TLS key, or
TLS key type is accepted only with every stored credential (password, client
key, TLS key) entered again in the same request, so a stored credential is
never presented to a server, proxy, or CA the change introduces. Changing only
the username or password keeps the rest.

The selected route must be an active VPN integration of the consumer's own
organization. AIST rejects any other choice when the consumer is saved, and it
checks the same rule again before using the route: a route that was disabled or
stopped being a VPN of that organization after it was selected is never used,
and a DAST integration whose route breaks the rule is not ready and does not run.
An SCM integration's route that breaks the rule is ignored, and the project or
organization VPN applies instead. A project can also resolve an organization VPN through
its integration configuration, but DAST deliberately does not use that
fallback: its private gateway requires the route attached directly to the DAST
integration.

VPN integrations are managed by organization Maintainers and Owners: the
profile and its credentials are the organization's own secret.

## What a profile may contain

AIST does not judge whether a profile is correct; OpenVPN does. What keeps a
profile from running code in the sidecar is the way the sidecar runs OpenVPN,
not a list of forbidden directives, so the rule does not need to follow new
OpenVPN options or server settings. The sidecar image is
`aist-vpn-sidecar:v3`.

- **OpenVPN runs unprivileged.** The sidecar starts OpenVPN as its own
  unprivileged user holding only the capabilities to manage the tunnel and to
  bind a local port below 1024. A file a profile directive makes OpenVPN write,
  such as `log`, `status`, or `writepid`, is written as that user and can never
  replace anything root runs in the sidecar. The container keeps those two
  capabilities plus the four its root entrypoint needs to start OpenVPN as
  that user (`CHOWN`, `SETUID`, `SETGID`, `SETPCAP`), drops every other one,
  and runs without privilege escalation.
- **OpenVPN cannot reach the platform.** OpenVPN's own connections may not go
  to the platform's container network, to loopback, or to link-local
  addresses, apart from Docker's DNS resolver, so a profile cannot point
  OpenVPN's proxy or remote options at a platform service. From the platform
  network only the proxy port accepts new connections, so a management
  listener a profile opens is unreachable. The proxy accepts no connection
  arriving through the tunnel, and nothing is routed between the tunnel and
  the platform network, so the organization's VPN server cannot reach the
  platform through the sidecar. The same rules apply over IPv6 when the
  platform network has IPv6; a sidecar that cannot apply them does not start.
  Build or DAST containers that share the sidecar's network are not OpenVPN's
  connections and are not affected.
- **The proxy cannot reach the platform.** The sidecar's HTTP proxy, which
  AIST uses for VPN-routed requests, runs as its own unprivileged user. It
  cannot open a connection to the platform's container network, loopback, or
  link-local addresses, so a name the organization's VPN DNS resolves to a
  platform address is refused there; its replies to the platform worker pass.
- **Script hooks never run.** The sidecar starts OpenVPN with script execution
  limited to its own built-in commands, and its command-line options override
  the profile's. OpenVPN refuses every user script hook, such as `up`, `down`,
  `route-up`, or `tls-verify`: depending on the hook, OpenVPN skips it, fails
  the TLS handshake, or exits. A hook fails closed; it is never run.
- **No plugin loads.** The image contains no OpenVPN plugins, so a `plugin`
  directive, however it is written, makes OpenVPN exit. The command OpenVPN
  uses to configure interfaces and routes is fixed by the sidecar and overrides
  a profile's `iproute`.
- **The sidecar receives the runtime form of the profile.** Before it starts
  the sidecar, AIST removes the directives the runtime cannot honour: script
  hooks, `script-security`, `plugin`, `iproute`, `config`, `user`, `group`,
  and `management` directives. An ordinary exported profile with DNS `up` and
  `down` hooks therefore keeps working, and the sidecar applies the DNS servers
  the VPN pushes itself. This removal is compatibility; the runtime limits
  above are the control.

A profile may carry its keys and certificates inline or have them entered
separately. AIST stores the CA certificate, client certificate, client key,
TLS key, and credentials in their own encrypted fields and writes them back
into the profile when the sidecar starts. For `tls-auth` it adds a
`key-direction` when the profile has none; for `tls-crypt` and `tls-crypt-v2`
it drops one. Every other directive, including OpenSSL `providers`, reaches
OpenVPN as uploaded. Key text is not checked: whatever a key field turns into
inside the profile is bounded like any directive the organization could write
into the profile itself.

Directives are not refused when a profile is saved; AIST refuses only a TLS key
type other than `tls-auth`, `tls-crypt`, or `tls-crypt-v2`. A profile that
OpenVPN cannot use, such as one with a `chroot` directive, stops that
organization's tunnel and no other. The sidecar container keeps root for its
own entrypoint and sits on the platform's container network; behavior that a
future OpenVPN option or an OpenVPN defect introduces in the OpenVPN process is
bounded by its unprivileged user, its two capabilities, and its network limits.
The platform host's own published ports remain reachable at the host's address,
as they are from any network the host can reach.

## Credentials and failure behavior

VPN configuration and credential fields are encrypted at rest and are not
returned to ordinary readers. A worker decrypts them only when it starts a
sidecar. Container-runtime administrators remain privileged because the Docker
daemon receives the runtime configuration.

When a VPN is optional and no active route is selected, the operation proceeds
directly. When a private destination requires the selected route, missing or
invalid VPN configuration fails the operation instead of silently bypassing the
route.

## Operational limits

- A VPN route controls reachability, not AIST authorization. Organization and
  project permissions are evaluated independently.
- The warm egress pool is intended for interactive source-file access, not as a
  general organization proxy.
- GitHub App source access does not currently support a VPN-routed GitHub
  Enterprise Server connection. GitHub Issues synchronization can use a VPN
  through its work-item provider.

Use [tenant isolation and access](../security/tenant-isolation-and-access.md)
for ownership rules and [runtime deployment](../architecture/runtime-deployment.md)
for the worker and Docker boundaries.
