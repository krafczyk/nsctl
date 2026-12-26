"""Create, display, list, and destroy persistent namespace groups.

Handlers retain the existing privilege decisions, sleeper discovery, teardown
ordering, and dry-run limitations. Saved process IDs are not identity-validated.
"""

import argparse
import os
from pprint import pprint
import shutil
import sys
import time
from dataclasses import dataclass
from typing import Annotated

from autoparser import Arg
import psutil

from nsctl.commands.arguments import NSArgs, NSBasicArgs
from nsctl.commands.execution import get_namespaced_pids
from nsctl.commands.networking import net_remove
from nsctl.config import (
    load_namespace_config, ns_config_base_path, save_namespace_config,
    Namespaces, NSInfo,
)
from nsctl.network import (
    is_ip_forwarding_enabled, disable_ip_forwarding, disable_route_localnet,
)
from nsctl.processes import (
    run_check, find_bottom_children, process_exists, detach_and_check,
)
from nsctl.utils import check_ops


@dataclass
class CreateNSArgs(NSBasicArgs):
    """Select namespace kinds for an unshare-backed group.

    Args:
        ns_name (str): Group name.
        dry_run (bool): Forwarded execution request; creation is not dry-run safe.
        verbose (bool): Request command reporting.
        net, mount, pid, ipc, uts, user, cgroup, time (bool): Namespace flags.
        all (bool): Enable every namespace flag.
        sudo (bool): Parsed legacy option; creation escalation is determined by
            ``check_ops``, not by this field.
    """

    net: Annotated[bool, Arg("--net", help="Create a network namespace")]
    mount: Annotated[bool, Arg("--mount", help="Create a mount namespace")]
    pid: Annotated[bool, Arg("--pid", help="Create a pid namespace")]
    ipc: Annotated[bool, Arg("--ipc", help="Create an ipc namespace")]
    uts: Annotated[bool, Arg("--uts", help="Create an uts namespace")]
    user: Annotated[bool, Arg("--user", help="Create an user namespace")]
    cgroup: Annotated[bool, Arg("--cgroup", help="Create an cgroup namespace")]
    time: Annotated[bool, Arg("--time", help="Create an time namespace")]
    all: Annotated[bool, Arg("--all", help="Create all namespaces")]
    sudo: Annotated[bool, Arg("--sudo", help="Use sudo to create the namespace")]


def create_namespace(args: CreateNSArgs) -> None:
    """Start an unshare sleeper and persist the discovered owner PID.

    Args:
        args: Group name, namespace flags, and execution switches.

    Returns:
        None after writing the group configuration and printing status.

    Raises:
        SystemExit: With status 1 if the group's state path already exists.
        RuntimeError: If execution or sleeper discovery fails.
        OSError: If subprocess startup or configuration storage fails.
        psutil.Error: If the discovered sleeper cannot be inspected.

    Starts a detached process, may escalate, and creates persistent directories.
    Failures do not roll back processes or state; dry-run is not end-to-end.
    """
    ns_name: str = args.ns_name
    net = args.net
    mount = args.mount
    pid = args.pid
    ipc = args.ipc
    uts = args.uts
    user = args.user
    cgroup = args.cgroup
    time_ns = args.time

    if args.all:
        net = True
        mount = True
        pid = True
        ipc = True
        uts = True
        user = True
        cgroup = True
        time_ns = True

    ns = Namespaces(
        net=net,
        mount=mount,
        pid=pid,
        ipc=ipc,
        uts=uts,
        user=user,
        cgroup=cgroup,
        time=time_ns,
    )

    if os.path.exists(f"{ns_config_base_path}/{ns_name}"):
        print(f"Namespace {ns_name} already exists.")
        sys.exit(1)

    cmd = ["unshare"]
    if net:
        cmd += ["--net"]
    if mount:
        cmd += ["--mount", "--propagation", "private"]
    if pid:
        cmd += ["--pid"]
    if ipc:
        cmd += ["--ipc"]
    if uts:
        cmd += ["--uts"]
    if user:
        cmd += ["--user"]
    if cgroup:
        cmd += ["--cgroup"]
    if time_ns:
        cmd += ["--time"]

    cmd += ["--fork", "sleep", "infinity"]
    process = detach_and_check(
        cmd,
        escalate="sudo" if not check_ops(ns) else None,
        dry_run=args.dry_run,
        verbose=args.verbose,
        wait_time=1,
    )

    unshare_pid = process.pid
    sleeper_pid = find_bottom_children(unshare_pid)
    if len(sleeper_pid) == 0:
        raise RuntimeError("Trying to find sleeper for pid {unshare_pid} but found none.")
    if len(sleeper_pid) > 1:
        raise RuntimeError("Found more than one sleeper for pid {unshare_pid}.")
    sleeper_pid = sleeper_pid[0].pid

    sleep_process = psutil.Process(sleeper_pid)
    if sleep_process.name() != "sleep":
        raise RuntimeError(f"Expected detected sleeper process at PID {sleeper_pid} to be 'sleep' but found {sleep_process.name()}. unshare PID was {unshare_pid}.")

    print(f"Namspaces created, Sleeper PID: {sleeper_pid}")
    config = NSInfo(
        name=ns_name,
        pid=sleeper_pid,
        namespaces=ns
    )

    ns_config_path = os.path.join(ns_config_base_path, ns_name)
    if not os.path.exists(ns_config_path):
        os.makedirs(ns_config_path)
    save_namespace_config(ns_name, config=config)

    print(f"Created namespace {ns_name} with PID {unshare_pid}")


def show_namespace(args: NSArgs) -> None:
    """Print a saved namespace configuration without entering its namespaces.

    Args:
        args: Managed namespace name.

    Returns:
        None after printing the model as a dictionary.

    Raises:
        OSError: If saved configuration cannot be read.
        ValueError: If saved configuration is invalid.
    """
    ns_name: str = args.ns_name
    ns_config = load_namespace_config(ns_name)
    print(f"Namespace {ns_name}:")
    pprint(ns_config.model_dump())


@dataclass
class DestroyNSArgs(NSBasicArgs):
    """Arguments for the existing group teardown sequence.

    Args:
        ns_name (str): Managed group name.
        dry_run (bool): Request execution reporting without execution where
            supported; does not suppress all teardown side effects.
        verbose (bool): Request command reporting.
        force (bool): Permit signaling other matching processes.
        sudo (bool): Request sudo for process signals.
    """

    force: Annotated[bool, Arg(help="Force kill running processes in the namespace")]
    sudo: Annotated[bool, Arg(help="Use sudo to kill processes.")]


def destroy_namespace(args: DestroyNSArgs) -> None:
    """Remove group networking, signal matching processes, and delete saved state.

    Args:
        args: Group name, force permission, signal escalation, and reporting.

    Returns:
        None after teardown and any legacy host forwarding cleanup.

    Raises:
        SystemExit: With status 1 for a missing group or unforced active processes.
        RuntimeError: If inspection, signaling, or process termination fails.
        OSError: If state access or command startup fails.
        ValueError: If saved configuration is invalid.
        subprocess.CalledProcessError: If a checked cleanup command fails.

    May kill processes, sleep between signals, delete persistent state, and
    change host sysctls. Network removal precedes process checks, and failures
    are not rolled back. Saved PID identity and firewall ownership are not
    validated; dry-run does not make this sequence side-effect-free.
    """
    ns_name = args.ns_name
    force = args.force
    escalate: str | None
    if args.sudo:
        escalate = "sudo"
    else:
        escalate = None

    try:
        ns_config = load_namespace_config(ns_name)
    except FileNotFoundError:
        print(f"Namespace {ns_name} doesn't exist.")
        sys.exit(1)
    print(f"Destroying network namespace {ns_name}")

    if ns_config.namespaces.net:
        net_remove(NSBasicArgs(ns_name=ns_config.name, dry_run=args.dry_run, verbose=args.verbose))

    if ns_config.namespaces.is_nonhost():
        print(f"Seeing if there are still processes in the namespace {ns_name}")
        owner_pid = ns_config.pid
        namespaced_pids = get_namespaced_pids(owner_pid)
        pids = [p for p in namespaced_pids if p != owner_pid]

        def prune_processes(pids: list[int]) -> list[int]:
            """Return only PIDs still reported as running by process_exists."""
            return [p for p in pids if process_exists(p)]

        if pids and not force:
            print("The following processes are still running in the namespace:")
            for pid in pids:
                print(pid)
            print("Use --force to kill these processes and proceed with destroying the namespace.")
            sys.exit(1)
        elif pids and force:
            print("Killing processes in the namespace:")
            run_check(["kill", "-TERM"] + list(map(str, pids)), escalate=escalate, dry_run=args.dry_run, verbose=args.verbose)
            time.sleep(5)
            pids = prune_processes(pids)
            if pids:
                run_check(["kill", "-KILL"] + list(map(str, pids)), escalate=escalate, dry_run=args.dry_run, verbose=args.verbose)
            time.sleep(5)
            pids = prune_processes(pids)
            if pids:
                raise RuntimeError(f"Failed to kill processes in namespace {ns_name}. Some processes are still running: {pids}")

        if process_exists(owner_pid):
            run_check(["kill", "-TERM", str(owner_pid)], escalate=escalate, dry_run=args.dry_run, verbose=args.verbose)
            time.sleep(5)
            if process_exists(owner_pid):
                run_check(["kill", "-KILL", str(owner_pid)], escalate=escalate, dry_run=args.dry_run, verbose=args.verbose)
            time.sleep(5)
            if process_exists(owner_pid):
                raise RuntimeError(f"Failed to kill the namespace process {owner_pid}. It is still running.")
            print(f"Namespace {ns_name} destroyed.")
    else:
        print(f"This namespace is not different from the host. Not pruning processes")

    config_dir = f"{ns_config_base_path}/{ns_name}"
    if os.path.exists(config_dir):
        shutil.rmtree(config_dir, ignore_errors=True)
        print(f"Configuration directory {config_dir} removed.")

    if os.path.exists(ns_config_base_path):
        remaining_namespaces = os.listdir(ns_config_base_path)
        if not remaining_namespaces:
            if is_ip_forwarding_enabled():
                disable_ip_forwarding()
                print("IP forwarding disabled as no other namespaces exist.")
            disable_route_localnet("lo")


def list_namespaces(_: argparse.Namespace) -> None:
    """Print state-directory entries as managed groups.

    Args:
        _: Parsed CLI namespace, unused.

    Returns:
        None, including when no state directory or entries exist.

    Raises:
        OSError: If the existing state directory cannot be listed.

    Reads directory names only; entries and saved processes are not validated.
    """
    if os.path.exists(ns_config_base_path):
        namespaces = os.listdir(ns_config_base_path)
        if namespaces:
            print("Listing Namespace groups managed by nsctl:")
            for ns in namespaces:
                print(ns)
            return
    print("No namespaces groups found.")
