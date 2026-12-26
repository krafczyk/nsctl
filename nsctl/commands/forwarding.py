"""TCP port-forwarding selection and firewall command generation.

This retains the legacy rule scope, port syntax, sudo calls, and incomplete
dry-run propagation. Rules are neither ownership-tracked nor persisted here.
"""

import re
from dataclasses import dataclass
from typing import Annotated

from autoparser import Arg

from nsctl.commands.arguments import NSBasicArgs
from nsctl.config import load_namespace_config, NSInfo, NetVeth
from nsctl.network import enable_route_localnet
from nsctl.processes import run_check


def add_port_forward(ns: NSInfo, ports: str, host_veth_ip_addr: str, ns_veth_ip_addr: str, host_veth: str, ns_veth: str, verbose: bool = False, dry_run: bool = False) -> None:
    """Add legacy TCP NAT/forwarding rules and enable endpoint route_localnet.

    Args:
        ns: Target namespace group.
        ports: Decimal port or hyphen-separated range, converted to iptables
            colon notation; numeric limits and range order are not checked.
        host_veth_ip_addr: Host veth address used as the namespace destination.
        ns_veth_ip_addr: Namespace veth address used as a source.
        host_veth: Host interface name.
        ns_veth: Namespace interface name.
        verbose: Request firewall command reporting.
        dry_run: Forwarded to firewall calls, but not to route_localnet helpers.

    Returns:
        None after requesting five rules and two sysctl changes.

    Raises:
        ValueError: If ports does not match the legacy numeric/range syntax.
        RuntimeError: If command preparation fails.
        OSError: If subprocess startup fails.
        subprocess.CalledProcessError: If a checked firewall/sysctl command fails.

    Changes host and namespace firewall rules and sysctls without rollback or
    duplicate detection. Dry-run is not an end-to-end safety boundary.
    """
    ports_re = re.compile(r"^(\d+)(?:-(\d+))?$")
    if not ports_re.match(ports):
        raise ValueError(f"Invalid port range: {ports}")

    ports_1 = ports.replace('-', ':')
    run_check(
        f"ip netns exec {ns.name} iptables -t nat -A OUTPUT -p tcp -d 127.0.0.1 --dport {ports_1} -j DNAT --to-destination {host_veth_ip_addr}",
        verbose=verbose,
        dry_run=dry_run,
        escalate="sudo")
    run_check(
        f"ip netns exec {ns.name} iptables -t nat -A POSTROUTING -o {ns_veth} -s 127.0.0.1 -d {host_veth_ip_addr} -p tcp --dport {ports_1} -j SNAT --to-source {ns_veth_ip_addr}",
        verbose=verbose,
        dry_run=dry_run,
        escalate="sudo")
    run_check(
        f"iptables -A FORWARD -i {host_veth} -o lo -p tcp  -d 127.0.0.1 --dport {ports_1} -j ACCEPT",
        verbose=verbose,
        dry_run=dry_run,
        escalate="sudo")
    run_check(
        f"iptables -t nat -A PREROUTING -i {host_veth} -p tcp --dport {ports_1} -j DNAT --to-destination 127.0.0.1",
        verbose=verbose,
        dry_run=dry_run,
        escalate="sudo")
    run_check(
        f"iptables -t nat -A POSTROUTING -o lo -p tcp -d 127.0.0.1 --dport {ports_1} -s {ns_veth_ip_addr} -j SNAT --to-source 127.0.0.1",
        verbose=verbose,
        dry_run=dry_run,
        escalate="sudo")
    print("Port forwarding rules added.")
    enable_route_localnet(host_veth)
    enable_route_localnet(ns_veth, ns_name=ns.name)
    print(f"Enabled route_localnet for host interface {host_veth} and namespace interface {ns_veth}.")


@dataclass
class PortForwardAddArgs(NSBasicArgs):
    """Choose a saved veth pair and ports for forwarding.

    Args:
        ns_name (str): Managed group name.
        dry_run (bool): Request firewall dry-run, not sysctl dry-run.
        verbose (bool): Request firewall command reporting.
        host_veth (str | None): Host endpoint filter or None.
        ns_veth (str | None): Namespace endpoint filter or None.
        ports (str): Single decimal port or hyphen-separated range, default 8080.
    """

    host_veth: Annotated[str | None, Arg("--host-veth", help="The veth interface to use on the host side for port forwarding.", required=False)]
    ns_veth: Annotated[str | None, Arg("--ns-veth", help="The veth interface to use on the ns side for port forwarding.", required=False)]
    ports: Annotated[str, Arg("--ports", help="The ports to forward. Can be a single port or a range (e.g. 8080-8090).", default="8080")]


def net_add_port_forward(args: PortForwardAddArgs) -> None:
    """Select the first saved veth matching supplied endpoint filters and forward.

    Args:
        args: Group, optional endpoint filters, ports, and execution switches;
            the CLI supplies an argparse namespace with these attributes.

    Returns:
        None after requesting firewall/sysctl updates; no state is saved.

    Raises:
        RuntimeError: If no matching veth is configured or execution setup fails.
        OSError: If configuration access or subprocess startup fails.
        ValueError: If configuration or port syntax is invalid.
        subprocess.CalledProcessError: If a checked firewall/sysctl command fails.

    With neither endpoint supplied, the first configured veth is used. A single
    filter matches that endpoint; two filters must match the same pair.
    """
    ns_config = load_namespace_config(args.ns_name)
    veth: NetVeth | None = None
    if args.host_veth is None and args.ns_veth is None:
        for i in range(len(ns_config.net)):
            net_item = ns_config.net[i]
            if type(net_item) is NetVeth:
                veth = net_item
                break
    elif args.host_veth is None or args.ns_veth is None:
        if args.host_veth is None:
            ns_veth = args.ns_veth
            for i in range(len(ns_config.net)):
                net_item = ns_config.net[i]
                if type(net_item) is NetVeth and net_item.ns_veth == ns_veth:
                    veth = net_item
                    break
        else:
            host_veth = args.host_veth
            for i in range(len(ns_config.net)):
                net_item = ns_config.net[i]
                if type(net_item) is NetVeth and net_item.host_veth == host_veth:
                    veth = net_item
                    break
    else:
        for i in range(len(ns_config.net)):
            net_item = ns_config.net[i]
            if type(net_item) is NetVeth and net_item.host_veth == args.host_veth and net_item.ns_veth == args.ns_veth:
                veth = net_item
                break

    if veth is None:
        raise RuntimeError(f"No veth interface found in namespace {ns_config.name}.")

    add_port_forward(
        ns_config,
        args.ports,
        veth.host_veth_ip,
        veth.ns_veth_ip,
        veth.host_veth,
        veth.ns_veth,
        verbose=args.verbose,
        dry_run=args.dry_run
    )
