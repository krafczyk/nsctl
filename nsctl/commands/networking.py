"""Namespace network setup, DNS overlays, removal, and status handlers.

Commands retain the existing sudo policy and dry-run limitations. DNS setup
creates directories directly; removal and status are not transactional.
"""

import os
import subprocess
import sys
from dataclasses import dataclass
from typing import Annotated

from autoparser import Arg

from nsctl.commands.arguments import NSBasicArgs, VerboseArgs
from nsctl.config import load_namespace_config, ns_config_base_path
from nsctl.processes import run, run_check, run_check_output


def net_init_dns_config(args: NSBasicArgs) -> None:
    """Create overlay directories and mount an /etc overlay inside the group.

    Args:
        args: Namespace name, dry-run request, and reporting switch.

    Returns:
        None after requesting the mount.

    Raises:
        RuntimeError: If no mount namespace is configured or execution fails.
        OSError: If configuration access, directory creation, or startup fails.
        ValueError: If saved configuration is invalid.
        subprocess.CalledProcessError: If mounting fails.

    Directory creation is unconditional, including during dry-run; existing
    directories are not tolerated. No resolver file is written by this handler.
    """
    ns_config = load_namespace_config(args.ns_name)
    if not ns_config.namespaces.mount:
        raise RuntimeError("No mount namespace found, it is required for custom dns conf.")

    print("Configuring DNS for the namespace with overlay")
    ns_config_dir = os.path.join(ns_config_base_path, ns_config.name)
    upper_dir = os.path.join(ns_config_dir, "upper")
    work_dir = os.path.join(ns_config_dir, "work")
    os.makedirs(upper_dir)
    os.makedirs(work_dir)
    run_check(
        [
            "mount", "-t", "overlay", "none", "-o",
            f"lowerdir=/etc,upperdir={upper_dir},workdir={work_dir}",
            "/etc"
        ],
        dry_run=args.dry_run,
        verbose=args.verbose,
        escalate="sudo",
        ns=ns_config,
    )


def net_init(args: NSBasicArgs) -> None:
    """Activate loopback, attach a named net namespace, and optionally mount DNS.

    Args:
        args: Namespace name and reporting/dry-run switches; the CLI currently
            supplies an argparse namespace with these same attributes.

    Returns:
        None after setup. Partial setup is not rolled back on failure.

    Raises:
        RuntimeError: If no net namespace exists or command execution fails.
        OSError: If configuration, DNS directories, or subprocess startup fails.
        ValueError: If configuration is invalid.
        subprocess.CalledProcessError: If the optional overlay mount fails.
    """
    ns_config = load_namespace_config(args.ns_name)
    if not ns_config.namespaces.net:
        raise RuntimeError("No network namespace found, it is required for net init.")

    try:
        run_check(
            "ip link set dev lo up",
            ns=ns_config,
            dry_run=args.dry_run,
            verbose=args.verbose,
        )
    except subprocess.CalledProcessError as e:
        raise RuntimeError(f"Failed to set up loopback device: {e}")

    try:
        run_check(
            f"ip netns attach {ns_config.name} {ns_config.pid}",
            escalate="sudo",
            dry_run=args.dry_run,
            verbose=args.verbose,
        )
    except subprocess.CalledProcessError as e:
        raise RuntimeError(f"Failed to create network namespace: {e}")

    if ns_config.namespaces.mount:
        net_init_dns_config(args)


def net_remove_dns_config(args: NSBasicArgs) -> None:
    """Request unmount of /etc and deletion of the group's state directory.

    Args:
        args: Namespace name and execution reporting/dry-run switches.

    Returns:
        None; command exit statuses are not checked.

    Raises:
        OSError: If configuration access or subprocess startup fails.
        ValueError: If saved configuration is invalid.
        RuntimeError: If the execution boundary cannot prepare a command.

    This retains the legacy removal scope and ordering, including deletion of
    the entire group directory rather than only overlay directories.
    """
    ns_config = load_namespace_config(args.ns_name)
    run(
        f"umount /etc",
        dry_run=args.dry_run,
        verbose=args.verbose,
        escalate="sudo",
        ns=ns_config,
    )
    run(
        f"rm -rf {os.path.join(ns_config_base_path, ns_config.name)}",
        dry_run=args.dry_run,
        verbose=args.verbose,
        escalate="sudo",
    )


def net_remove(args: NSBasicArgs) -> None:
    """Remove DNS state if configured, then remove the named net namespace.

    Args:
        args: Managed namespace name and reporting/dry-run switches.

    Returns:
        None, also when the name is absent from ``ip netns list`` output.

    Raises:
        OSError: If configuration access or command startup fails.
        ValueError: If saved configuration is invalid.
        RuntimeError: If an execution boundary fails.
        subprocess.CalledProcessError: If listing named namespaces fails.

    Listing uses the existing substring check, not an exact parsed match.
    Mutations retain the existing order and unchecked deletion status.
    """
    ns_config = load_namespace_config(args.ns_name)
    if ns_config.namespaces.mount:
        net_remove_dns_config(args)

    netns_list = run_check_output(
        "ip netns list",
        verbose=args.verbose,
    )
    if ns_config.name not in netns_list:
        print(f"Namespace {ns_config.name} already removed.")
        return

    run(
        f"ip netns del {ns_config.name}",
        escalate="sudo",
        dry_run=args.dry_run,
        verbose=args.verbose,
    )


@dataclass
class NetStatusArgs(VerboseArgs):
    """Select host status or the first supplied namespace group.

    Args:
        verbose (bool): Request host command reporting.
        ns_name (list[str]): Namespace names; empty means host, and only the
            first name is used otherwise.
    """

    ns_name: Annotated[list[str], Arg(help="The name of the namespace. If not specified, show host status.", nargs='*')]


def net_status_namespace(args: NetStatusArgs) -> None:
    """Print address, routing, and firewall status using the existing sudo calls.

    Args:
        args: Namespace names and host reporting switch.

    Returns:
        None for namespace status; command exit statuses are ignored.

    Raises:
        SystemExit: With status 0 after host status.
        OSError: If configuration access or subprocess startup fails.
        ValueError: If saved configuration is invalid.
        RuntimeError: If the execution boundary fails to prepare a command.

    Executes read-oriented commands and prints their output; this is not a
    privilege-free status API.
    """
    ns_name = args.ns_name
    print(ns_name)

    if len(ns_name) == 0:
        print("Host Status:")
        print("IP Addresses")
        run("ip addr show", escalate="sudo", verbose=args.verbose)
        print("Routes")
        run("ip route show", escalate="sudo", verbose=args.verbose)
        print("IPTables")
        run("iptables -S", escalate="sudo", verbose=args.verbose)
        print("IPTables NAT")
        run("iptables -t nat -S", escalate="sudo", verbose=args.verbose)
        sys.exit(0)

    ns_config = load_namespace_config(ns_name[0])
    print(f"Namespace {ns_config.name}:")
    print("IP Addresses")
    run(f"ip netns exec {ns_config.name} ip addr show", escalate="sudo")
    print("Routes")
    run(f"ip netns exec {ns_config.name} ip route show", escalate="sudo")
    print("IPTables")
    run(f"ip netns exec {ns_config.name} iptables -S", escalate="sudo")
    print("IPTables NAT")
    run(f"ip netns exec {ns_config.name} iptables -t nat -S", escalate="sudo")
