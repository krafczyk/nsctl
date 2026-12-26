# nsctl target behavior

Status: agreed product direction; not a description of implemented or verified
behavior. Unprivileged entry is a feasibility goal pending testing. This document
does not select an implementation or introduce new command syntax.

## Purpose

nsctl manages the lifecycle of reusable Linux network namespaces and makes it
straightforward to find them, open shells, launch applications, and clean up.
It is a namespace manager, not a VPN manager or a full container sandbox.

The primary workflow is:

1. Prepare an isolated network namespace with the connectivity and explicit
   host-port access needed by the user.
2. Launch a VPN provider inside that namespace.
3. Open shells and launch applications in the same namespace.
4. Stop the applications and VPN, then remove the namespace and its resources.

The ExpressVPN helper scripts are the reference use case:
[create](../expressvpn_create.sh), [launch](../expressvpn_launch.sh), and
[shell](../expressvpn_shell.sh). Cisco endpoints accessed through OpenConnect
should use the same namespace workflow, with different provider commands.
Provider authentication methods do not need to become nsctl features.

## Scope and non-goals

nsctl owns namespace setup, discovery, entry, explicit port forwarding, and
cleanup of the resources it creates.

The VPN provider owns authentication, tunnel establishment, connection security,
and behavior when its connection fails. nsctl makes no kill-switch, leak
prevention, or fail-closed traffic guarantees. Traffic behavior after a VPN
disconnect depends on the VPN and the configured routes.

The initial cleanup does not add:

- VPN profiles, endpoint configuration, or credential/token storage.
- Provider-specific lifecycle commands or automatic VPN startup.
- VPN health monitoring, reconnect logic, or automatic provider selection.
- General container management or isolation guarantees beyond the namespaces
  actually configured.

ExpressVPN and Cisco/OpenConnect belong in usage documentation, not separate
network-management implementations.

## Required lifecycle behavior

### Create a usable environment

- Provide a straightforward, documented setup path for the reference workflow,
  without requiring users to rediscover the sequence of low-level operations.
- Preserve explicit control over network topology and forwarded ports. The
  current combination of macvlan and veth is a reference configuration, not an
  assumption that it works on every host.
- Establish connectivity that lets a user start their VPN inside the namespace.
  VPN route changes must apply to that network namespace, not the host's network
  namespace.
- Support the namespace-local DNS configuration needed by applications without
  replacing the host's DNS configuration.
- Validate namespace names and network arguments before creating resources.
- Reject duplicate managed names clearly; do not overwrite an existing
  environment or its saved state.
- Track created resources and retain enough information to explain and recover
  from interrupted or partially failed setup.
- Keep the namespace usable across separate invocations and terminals. Exiting
  one shell must not implicitly destroy it.

### Find and inspect

- List managed environments by stable, human-chosen names.
- Distinguish a live namespace from stale saved state and incomplete setup or
  cleanup. Saved configuration alone does not prove that a namespace exists.
- Show enough information to identify the owner, network configuration,
  forwarded ports, and entry availability.
- Do not trust a saved PID alone. Verify the identity of the managed environment
  before entering it, enumerating its processes, or sending signals.
- Keep state in the existing persistent per-user location,
  `${XDG_STATE_HOME:-$HOME/.local/state}/nsctl`. Persistence of metadata does not
  imply that kernel namespaces or processes survive reboot.

### Open shells and launch applications

- Make opening an interactive shell and running a command equally discoverable.
  Whether a dedicated shell command is necessary remains a CLI decision.
- Let multiple terminals and applications use the same named environment.
- Preserve command arguments without interpreting them through an extra shell.
- Support interactive terminal input/output, normal signal handling, and useful
  command exit statuses.
- Make execution identity predictable. Ordinary shells and applications must
  not silently run with host-root privileges.
- Allow explicitly requested privileged commands when needed by the VPN
  provider. A provider's need for privileges is separate from entering the
  namespace to run an ordinary application.

### Forward ports explicitly

- Make namespace-to-host service access straightforward to configure, including
  the X-server access illustrated by the ExpressVPN setup.
- Document the direction, protocol, addresses, and ports of each forwarding
  operation. Do not imply that enabling one direction enables the reverse.
- Track forwarding resources so inspection and cleanup can identify them
  precisely. Do not silently expose arbitrary host services.

### Clean up safely

- Check for user applications and VPN processes before making destructive
  changes. Ignore nsctl's own namespace-keeper processes when deciding whether
  the environment is busy.
- Without an explicit force option, refuse destruction of a busy environment
  and report what is still running. Refusal must leave its networking and saved
  configuration intact.
- With explicit force, stop only processes verified to belong to that managed
  environment, then remove its resources.
- Remove only interfaces, routes, forwarding rules, mounts, and state owned by
  that environment. Avoid substring-based deletion of unrelated rules.
- Do not disable host-wide forwarding or change other shared host settings
  merely because no nsctl configurations remain. Account for pre-existing
  settings and other consumers.
- Preserve actionable recovery information when cleanup fails. Missing or
  already-removed resources must not make recovery impossible.
- Honor dry-run consistently: no subprocess mutations, process signals,
  filesystem writes/deletions, or host setting changes. Explain operations that
  cannot be fully planned without live setup rather than pretending they ran.

## Privilege boundary

Privileged setup is acceptable. Creating/configuring host-side interfaces,
routes, firewall rules, or other host resources may require sudo. Cleanup of
those resources may also require elevation.

The additional goal is:

> After privileged setup, the creating user can discover the environment, open
> shells, and launch ordinary applications without sudo or a cached sudo
> authorization. Applications use that user's ordinary host identity by
> default, not host root.

Elevation during setup must not change the logical owner of the environment or
unexpectedly move its per-user state into root's home directory.

Entering a conventional root-owned network namespace is privileged on Linux.
Removing sudo from an `nsenter` command or changing permissions on a namespace
handle does not by itself grant permission to enter it.

The first approach to investigate is a network namespace owned by a user
namespace associated with the creating user. Host-side setup can remain
privileged while namespace entry uses that user-namespace relationship.
Namespace-local UID/GID mappings and capabilities must be checked explicitly;
UID 0 inside a user namespace is not necessarily host root.

Compatibility with host user-namespace policy, mount/DNS setup, and the actual
VPN providers is unverified. This approach is not yet selected.

A resident launcher already inside the namespace, running as the ordinary
owner and launching applications by inheritance, is an alternative if the
user-namespace approach proves unsuitable. It would add lifecycle and
communication complexity and is not yet selected either. It is not permission
to introduce a general privileged command service or a setuid entry wrapper.

If unprivileged entry is unsupported, report the limitation clearly. Do not
silently elevate applications or claim the goal is met because sudo happens
to have cached credentials.

## Next step: user-space feasibility testing

Testing follows this documentation work; none of the checks below are claimed
as completed.

Start with disposable, unprivileged user/network-namespace experiments. These
initial checks must not modify host interfaces, routes, firewall rules, DNS,
existing namespaces, or VPN sessions, and must not require VPN credentials.

Check whether:

1. The host permits the required user-namespace operations.
2. A namespace can outlive the creating terminal or command and be found again.
3. Another process owned by the same ordinary user can enter the intended user
   and network namespaces without sudo or elevated host capabilities.
4. The entered process has the expected namespace identity, host UID/GID
   mappings, and capabilities.
5. Interactive shells, argument boundaries, signals, working directories, and
   exit statuses behave as expected.
6. Missing owners, exited keepers, stale identities, and failed entry produce
   clear errors without entering an unrelated environment.
7. Experiment processes and handles can be cleaned up without leftover state.

After this feasibility pass, separately validate the chosen approach with
privileged host networking, namespace-local DNS, ExpressVPN, and an available
Cisco/OpenConnect endpoint. Those are explicit integration tests, not part of
the initial credential-free user-space pass.

Use the results to select an entry mechanism and define the supported platform
constraints before implementing the simplified lifecycle.
