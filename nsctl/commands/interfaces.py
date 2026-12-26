"""Macvlan and veth handlers and their command-specific argument models.

These retain DHCP, interface/subnet heuristics, broad route/firewall scrubbing,
privilege policy, and incomplete dry-run propagation from the original handlers.
Operations are not transactional and may leave partial host or namespace state.
"""

from dataclasses import dataclass
from typing import Annotated

from autoparser import Arg

from nsctl.commands.arguments import NSArgs, NSBasicArgs, VerboseArgs
from nsctl.config import (
    load_namespace_config, save_namespace_config, NSInfo, NetMacvlan, NetVeth,
)
from nsctl.network import (
    get_active_ip_iface, extract_ipv4_address, enable_ip_forwarding,
    scrub_routes_and_iptables,
)
from nsctl.processes import (
    RunCheckOutputArgs, run_check, run_check_output, run_code_output, Escalate,
)


@dataclass
class NetAddMacvlanArgs(NSArgs, VerboseArgs):
    """Arguments for adding a DHCP-configured macvlan.

    Args:
        ns_name (str): Managed group name.
        verbose (bool): Request command reporting.
        dev (str): Interface name, defaulting to macvlan0.
        host_if (str | None): Parent interface, or None for route-based detection.
        ip (str | None): Legacy parsed option; the handler still runs DHCP and
            does not use this value.
    """

    dev: Annotated[str, Arg("--dev", help="Name of device to use. Otherwise it will be macvlan0", default="macvlan0")]
    host_if: Annotated[str | None, Arg("--host-if", help="The host if to use, if not specified, a heuristic is used to find it instead.", required=False)]
    ip: Annotated[str | None, Arg("--ip", help="IP to assign, otherwise use dhclient (dhcp)", required=False, type=str)]


def net_add_macvlan(args: NetAddMacvlanArgs) -> None:
    """Create and move a macvlan, run DHCP, and save its extracted address.

    Args:
        args: Group, interface name, optional parent, and reporting switch.

    Returns:
        None after appending the interface to persistent group configuration.

    Raises:
        RuntimeError: If interface detection, execution, or address extraction fails.
        OSError: If configuration access or subprocess startup fails.
        ValueError: If saved configuration or route output is invalid.
        subprocess.CalledProcessError: If a checked command fails.

    Changes host and namespace links, starts dhclient, and writes group state.
    The optional static-IP argument is not applied.
    """
    ns_name = args.ns_name
    ns_config = load_namespace_config(ns_name)
    host_iface = args.host_if
    if host_iface is None:
        host_iface = get_active_ip_iface()[0]

    print(f"Host iface to use: {host_iface}")
    macvlan_name = args.dev
    run_check(
        f"ip link add link {host_iface} name {macvlan_name} type macvlan mode bridge",
        escalate="sudo",
        verbose=args.verbose)
    run_check(
        f"ip link set {macvlan_name} netns {ns_config.name}",
        escalate="sudo",
        verbose=args.verbose,
    )
    run_check(
        f"dhclient {macvlan_name}",
        escalate="sudo",
        ns=ns_config,
        verbose=args.verbose,
    )

    retval, ip_addr_output = run_code_output(
        f"ip addr show {macvlan_name}",
        verbose=args.verbose,
        ns=ns_config,)
    if retval != 0:
        print(f"WARNING: ip command indicates failure when getting address. {retval}")

    ipv4_result = extract_ipv4_address(ip_addr_output, macvlan_name)
    if ipv4_result is None:
        raise RuntimeError(f"Failed to extract IP address for {macvlan_name} in namespace {ns_config.name}")

    ns_config.net.append(NetMacvlan(
        kind="macvlan",
        host_if=host_iface,
        name=macvlan_name,
        ip=ipv4_result))
    save_namespace_config(ns_name, config=ns_config)


def remove_macvlan(dev: NetMacvlan, ns: NSInfo, verbose: bool = False, escalate: Escalate = "sudo") -> None:
    """Scrub matching routes/firewall entries and delete a macvlan link.

    Args:
        dev: Saved interface and address.
        ns: Group configuration used for namespace commands.
        verbose: Report scrubbing commands where supported.
        escalate: Scrubbing escalation helper; link deletion still uses sudo.

    Returns:
        None; saved configuration is not changed by this helper.

    Raises:
        RuntimeError: If execution preparation fails.
        OSError: If subprocess startup fails.
        subprocess.CalledProcessError: If scrubbing or link deletion fails.

    Scrubbing uses substring matches, not ownership tracking, on both the host
    and namespace. No dry-run argument is supported.
    """
    cmd_opts: RunCheckOutputArgs = {
        'ns': ns,
        'verbose': verbose,
        'escalate': escalate
    }
    scrub_routes_and_iptables(dev.name, cmd_opts=cmd_opts)
    scrub_routes_and_iptables(dev.ip, cmd_opts=cmd_opts)
    cmd_opts = {
        'verbose': verbose,
        'escalate': escalate
    }
    scrub_routes_and_iptables(dev.ip, cmd_opts=cmd_opts)
    run_check(
        f"ip netns exec {ns.name} ip link del {dev.name}",
        escalate="sudo")


@dataclass
class NetDelMacvlanArgs(NSBasicArgs):
    """Select a saved macvlan for removal.

    Args:
        ns_name (str): Managed group name.
        dry_run (bool): Parsed legacy switch, not honored by removal.
        verbose (bool): Request supported command reporting.
        dev (str): Interface name, defaulting to macvlan0.
    """

    dev: Annotated[str, Arg("--dev", help="Name of device to use. Otherwise it will be macvlan0", default="macvlan0")]


def net_del_macvlan(args: NetDelMacvlanArgs) -> None:
    """Remove the first saved macvlan with a matching name and save the result.

    Args:
        args: Group, device name, and reporting switches; the CLI supplies an
            argparse namespace with these attributes.

    Returns:
        None, also if no matching interface is configured.

    Raises:
        OSError: If configuration access or subprocess startup fails.
        ValueError: If saved configuration is invalid.
        RuntimeError: If execution preparation fails.
        subprocess.CalledProcessError: If cleanup fails.

    Changes links, routes, firewall rules, and saved state. Dry-run is not
    forwarded to the removal helper.
    """
    ns_name = args.ns_name
    ns_config = load_namespace_config(ns_name)
    i_found: int | None = None
    macvlan: NetMacvlan | None = None
    for i in range(len(ns_config.net)):
        net_item = ns_config.net[i]
        if type(net_item) is NetMacvlan:
            if args.dev == net_item.name:
                i_found = i
                macvlan = net_item
                break

    if i_found is None or macvlan is None:
        print(f"Macvlan interface {args.dev} not found in namespace {ns_name}.")
        return

    remove_macvlan(macvlan, ns=ns_config, verbose=args.verbose)
    _ = ns_config.net.pop(i_found)
    save_namespace_config(ns_name, config=ns_config)


@dataclass
class NetAddVethArgs(NSBasicArgs):
    """Select host addressing and namespace subnet for a veth pair.

    Args:
        ns_name (str): Group name, also used to derive interface names.
        dry_run (bool): Forwarded inconsistently by the legacy handler.
        verbose (bool): Request command reporting.
        host_ip (str | None): Host IPv4 address or None for route-based detection.
        host_if (str | None): Host uplink or None for route-based detection.
        ns_subnet (str | None): Namespace subnet or None for the legacy
            third-octet heuristic. Addressing is fixed to /24.
    """

    host_ip: Annotated[str | None, Arg("--host-ip", help="The host if to use, if not specified, a heuristic is used to find it instead.", required=False)]
    host_if: Annotated[str | None, Arg("--host-if", help="The host if to use, if not specified, a heuristic is used to find it instead.", required=False)]
    ns_subnet: Annotated[str | None, Arg("--ns-subnet", help="The subnet to use, if not specified a heuristic is used to find it instead.", required=False)]


def net_add_veth(args: NetAddVethArgs) -> None:
    """Configure a veth pair, forwarding and NAT, then persist its addresses.

    Args:
        args: Group name, optional host/subnet selection, and execution switches.

    Returns:
        None after appending the pair to saved configuration.

    Raises:
        RuntimeError: If detection or command execution preparation fails.
        OSError: If configuration access or subprocess startup fails.
        ValueError: If configuration, detected routing, or subnet parsing fails.
        subprocess.CalledProcessError: If a checked network command fails.

    Changes host and namespace links, addresses, routes, firewall rules and
    host IP forwarding. No collision checks or rollback are provided, and
    dry-run is not propagated to every operation.
    """
    ns_name = args.ns_name
    host_ip = args.host_ip
    host_if = args.host_if
    ns_subnet = args.ns_subnet
    dry_run = args.dry_run
    ns_config = load_namespace_config(ns_name)

    if not host_if or not host_ip:
        detected_if, detected_ip = get_active_ip_iface()
        if not host_if:
            host_if = detected_if
        if not host_ip:
            host_ip = detected_ip

    host_subnet = ".".join(host_ip.split('.')[:3]) + ".0"
    if not ns_subnet:
        parts = host_subnet.split('.')
        it = int(parts[-2])
        it = (it + 1) % 255
        parts[-2] = str(it)
        ns_subnet = ".".join(parts)

    ns_subnet_triplet = '.'.join(ns_subnet.split('.')[:3])
    host_veth = f"{ns_name}0"
    ns_veth = f"{ns_name}1"
    host_veth_ip_addr = f"{ns_subnet_triplet}.1"
    ns_veth_ip_addr = f"{ns_subnet_triplet}.2"

    print(f"Creating veth pair {host_veth} <-> {ns_veth}")
    run_check(
        f"ip link add {host_veth} type veth peer name {ns_veth}",
        dry_run=dry_run,
        verbose=args.verbose,
        escalate="sudo")
    print(f"Moving {ns_veth} into namespace {ns_name}")
    run_check(
        f"ip link set {ns_veth} netns {ns_name}",
        dry_run=dry_run,
        verbose=args.verbose,
        escalate="sudo")

    print("Configuring IP addresses and interfaces")
    run_check(
        f"ip addr add {host_veth_ip_addr}/24 dev {host_veth}",
        dry_run=dry_run,
        verbose=args.verbose,
        escalate="sudo")
    run_check(
        f"ip netns exec {ns_name} ip addr add {ns_veth_ip_addr}/24 dev {ns_veth}",
        dry_run=dry_run,
        verbose=args.verbose,
        escalate="sudo")
    run_check(
        f"ip link set {host_veth} up",
        dry_run=dry_run,
        verbose=args.verbose,
        escalate="sudo")
    run_check(
        f"ip netns exec {ns_name} ip link set {ns_veth} up",
        dry_run=dry_run,
        verbose=args.verbose,
        escalate="sudo")

    routes = run_check_output(
        f"ip netns exec {ns_name} ip route show",
        dry_run=dry_run,
        verbose=args.verbose,
        escalate="sudo")
    no_default = True
    for line in routes.splitlines():
        if line.startswith("default"):
            print(f"Default route already exists in namespace {ns_name}.")
            no_default = False
            break

    if no_default:
        run_check(
            f"ip netns exec {ns_name} ip route add default via {host_veth_ip_addr}",
            dry_run=dry_run,
            verbose=args.verbose,
            escalate="sudo")

    print("Enabling IP forwarding")
    enable_ip_forwarding(dry_run=dry_run)

    print("Setting iptables routing rules")
    run_check(
        f"iptables -I FORWARD -i {host_veth} -o {host_if} -j ACCEPT",
        verbose=args.verbose,
        escalate="sudo")
    run_check(
        f"iptables -I FORWARD -i {host_if} -o {host_veth} -m state --state RELATED,ESTABLISHED -j ACCEPT",
        verbose=args.verbose,
        escalate="sudo")
    run_check(
        f"iptables -t nat -A POSTROUTING -s {ns_subnet}/24 -o {host_if} -j MASQUERADE",
        dry_run=dry_run,
        verbose=args.verbose,
        escalate="sudo")
    run_check(
        f"iptables -A FORWARD -i lo -o {host_veth} -m state --state RELATED,ESTABLISHED -j ACCEPT",
        dry_run=dry_run,
        verbose=args.verbose,
        escalate="sudo")

    veth_config = NetVeth(
        kind="veth",
        host_veth=host_veth,
        ns_veth=ns_veth,
        host_veth_ip=host_veth_ip_addr,
        ns_veth_ip=ns_veth_ip_addr,
        host_if=host_if,
        host_ip=host_ip,
        host_subnet=host_subnet,
        ns_subnet=ns_subnet
    )
    ns_config.net.append(veth_config)
    save_namespace_config(ns_name, config=ns_config)


def remove_veth(dev: NetVeth, ns: NSInfo, verbose: bool = False, escalate: Escalate = "sudo") -> None:
    """Scrub matching network state and delete both saved veth endpoints.

    Args:
        dev: Saved veth pair and addresses.
        ns: Namespace group used for namespace-side scrubbing.
        verbose: Request command reporting.
        escalate: Scrubbing escalation helper; link deletion still uses sudo.

    Returns:
        None; persistent configuration is not changed here.

    Raises:
        RuntimeError: If command preparation fails.
        OSError: If subprocess startup fails.
        subprocess.CalledProcessError: If checked scrubbing or link deletion fails.

    Uses broad substring-based route/firewall cleanup and retains both endpoint
    deletion attempts even though deleting one endpoint may remove its peer.
    No dry-run argument is supported.
    """
    ns_cmd_opts: RunCheckOutputArgs = {
        'ns': ns,
        'verbose': verbose,
        'escalate': escalate
    }
    scrub_routes_and_iptables(dev.ns_veth, cmd_opts=ns_cmd_opts)
    scrub_routes_and_iptables(dev.ns_veth_ip, cmd_opts=ns_cmd_opts)
    host_cmd_opts: RunCheckOutputArgs = {
        'verbose': verbose,
        'escalate': escalate
    }
    scrub_routes_and_iptables(dev.host_veth_ip, cmd_opts=host_cmd_opts)

    run_check(
        f"ip netns exec {ns.name} ip link del {dev.ns_veth}",
        verbose=verbose,
        escalate="sudo")
    run_check(
        f"ip link del {dev.host_veth}",
        verbose=verbose,
        escalate="sudo")


@dataclass
class NetDelVethArgs(NSBasicArgs):
    """Select a saved veth pair by both endpoint names.

    Args:
        ns_name (str): Managed group name.
        dry_run (bool): Parsed legacy switch, not forwarded to removal.
        verbose (bool): Request command reporting.
        host_dev (str): Host endpoint name.
        ns_dev (str): Namespace endpoint name.
    """

    host_dev: Annotated[str, Arg("--host-dev", help="Name of host device to use.")]
    ns_dev: Annotated[str, Arg("--ns-dev", help="Name of namespace device to use.")]


def net_del_veth(args: NetDelVethArgs) -> None:
    """Remove the first exact endpoint-pair match and persist the remaining state.

    Args:
        args: Group, endpoint names, and reporting switches.

    Returns:
        None, also when no pair matches.

    Raises:
        OSError: If configuration access or subprocess startup fails.
        ValueError: If configuration is invalid.
        RuntimeError: If command preparation fails.
        subprocess.CalledProcessError: If checked removal commands fail.

    Mutates links, routes, firewall rules, and saved configuration. Dry-run is
    not forwarded to the removal helper.
    """
    ns_name = args.ns_name
    ns_config = load_namespace_config(ns_name)
    i_found: int | None = None
    veth: NetVeth | None = None
    for i in range(len(ns_config.net)):
        net_item = ns_config.net[i]
        if type(net_item) is NetVeth:
            if args.host_dev == net_item.host_veth and args.ns_dev == net_item.ns_veth:
                i_found = i
                veth = net_item
                break

    if i_found is None or veth is None:
        print(f"Veth interface {args.host_dev} (host) <-> {args.ns_dev} (ns) not found.")
        return

    remove_veth(veth, ns=ns_config, verbose=args.verbose)
    _ = ns_config.net.pop(i_found)
    save_namespace_config(ns_name, config=ns_config)
