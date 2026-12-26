"""Process inspection and command execution for managed namespace groups.

Inspection reads host ``/proc`` and may invoke sudo on permission failures.
Execution delegates namespace entry and privilege policy to ``processes``;
these handlers do not validate the saved PID's identity.
"""

import argparse
import os
import subprocess
import sys
from dataclasses import dataclass
from typing import Annotated

from autoparser import Arg

from nsctl.commands.arguments import NSArgs, NSBasicArgs
from nsctl.config import load_namespace_config
from nsctl.processes import run_code_passthrough


def stat_ns(path: str) -> tuple[int, int]:
    """Return the device and inode numbers for a namespace path.

    Args:
        path: Namespace entry to stat.

    Returns:
        ``(st_dev, st_ino)`` from stat or the permission-denied sudo fallback.

    Raises:
        RuntimeError: If ``sudo stat`` exits unsuccessfully.
        OSError: If ordinary stat fails for a reason other than permission.
        ValueError: If fallback output cannot be parsed.
    """
    try:
        st = os.stat(path)
        return (st.st_dev, st.st_ino)
    except PermissionError:
        try:
            out = subprocess.check_output(
                ["sudo", "stat", "-Lc", "%d %i", path],
                text=True,
                stderr=subprocess.DEVNULL
            ).strip()
            dev_str, ino_str = out.split()
            return (int(dev_str), int(ino_str))
        except subprocess.CalledProcessError as e:
            raise RuntimeError(f"Failed to sudo‑stat {path}: {e}") from e


def list_ns_entries(ns_dir: str) -> list[str]:
    """List namespace entry names, using ``sudo ls`` on permission denial.

    Args:
        ns_dir: Directory containing namespace entries.

    Returns:
        Entry names in the directory or nonempty lines from fallback output.

    Raises:
        OSError: If directory access or starting the fallback fails.
        subprocess.CalledProcessError: If ``sudo ls`` exits unsuccessfully.
    """
    try:
        return os.listdir(ns_dir)
    except PermissionError:
        out = subprocess.check_output(
            ["sudo", "ls", "-1", ns_dir],
            text=True,
            stderr=subprocess.DEVNULL
        )
        return [line for line in out.splitlines() if line]


def get_namespaced_pids(owner_pid: int) -> list[int]:
    """Find host PIDs matching the readable namespaces of a saved owner PID.

    Args:
        owner_pid: Host PID whose namespace entries define the comparison.

    Returns:
        Sorted matching PIDs, or an empty list if the owner's namespace
        directory is absent. ``for_children`` entries and unreadable owner
        entries are skipped; this is not a stale-PID or process-identity check.

    Raises:
        RuntimeError: If no owner namespace entries can be read.
        OSError: If listing proc directories fails, including sudo fallbacks.
        subprocess.CalledProcessError: If a directory-listing fallback fails.
    """
    owner_ns_dir = f'/proc/{owner_pid}/ns'
    if not os.path.isdir(owner_ns_dir):
        return []

    owner_ns: dict[str, tuple[int, int]] = {}
    for ns_name in list_ns_entries(owner_ns_dir):
        if 'children' in ns_name:
            continue
        path = os.path.join(owner_ns_dir, ns_name)
        try:
            owner_ns[ns_name] = stat_ns(path)
        except Exception:
            continue

    if not owner_ns:
        raise RuntimeError(f"Could not read namespace info for PID {owner_pid}")

    matching_pids: list[int] = []
    for entry in os.listdir('/proc'):
        if not entry.isdigit():
            continue
        pid = entry
        ns_dir = f'/proc/{pid}/ns'
        if not os.path.isdir(ns_dir):
            continue

        for ns_name, (dev, ino) in owner_ns.items():
            other_path = os.path.join(ns_dir, ns_name)
            try:
                if stat_ns(other_path) != (dev, ino):
                    break
            except Exception:
                break
        else:
            matching_pids.append(int(pid))

    return sorted(matching_pids)


@dataclass
class PSArgs(NSArgs):
    """Arguments for process listing; construction does not inspect processes.

    Args:
        ns_name (str): Managed namespace group name.
        ps_args (list[str]): Remaining arguments passed unchanged to ``ps``.
    """

    ps_args: Annotated[list[str], Arg(nargs=argparse.REMAINDER, help="Other arguments to pass to ps")]


def ps(args: PSArgs) -> None:
    """Run host ``ps`` with the group's matching PIDs and extra arguments.

    Args:
        args: Namespace name and remaining ps arguments.

    Returns:
        None, including when no matching processes are found. The subprocess
        return code is not propagated.

    Raises:
        FileNotFoundError: If saved configuration or the ps executable is absent.
        RuntimeError: If owner namespace information cannot be read.
        OSError: If configuration, process inspection, or ps startup fails.
        ValueError: If saved configuration is invalid.

    Prints status or allows ps to write directly to the terminal. Inspection
    may invoke sudo through the namespace-entry helpers.
    """
    ns_name: str = args.ns_name
    ps_args: list[str] = args.ps_args

    ns_config = load_namespace_config(ns_name)
    namespaced_pids = get_namespaced_pids(ns_config.pid)

    if not namespaced_pids:
        print("No processes found in namespace group {ns_name}.")
        return

    pid_list = ",".join(str(pid) for pid in namespaced_pids)
    cmd = ["ps", "-f"]
    if ps_args:
        cmd.extend(ps_args)
    cmd.extend(["-p", pid_list])

    _ = subprocess.run(cmd)


@dataclass
class ExecArgs(NSBasicArgs):
    """Arguments for namespace execution; construction executes nothing.

    Args:
        ns_name (str): Managed namespace group name.
        dry_run (bool): Forwarded to the executor, with its legacy limitations.
        verbose (bool): Request execution reporting.
        as_user (str): Requested account; the ``nobody`` default is a sentinel
            for no explicit account override, not a privilege drop.
        command (list[str]): Remaining command tokens, including program options.
    """

    as_user: Annotated[str, Arg("--as-user", help="Use sudo -u to execute the command as your user inside the namespace", default="nobody")]
    command: Annotated[list[str], Arg(nargs=argparse.REMAINDER, help="Command to execute")]


def exec_in_namespace(args: ExecArgs) -> None:
    """Execute remaining tokens using saved namespace state and exit with status.

    Args:
        args: Namespace, reporting switches, optional account, and command tokens.

    Returns:
        Does not return normally.

    Raises:
        SystemExit: With status 1 for an empty command, otherwise the child status.
        FileNotFoundError: If configuration or an executable is absent.
        ValueError: If saved configuration is invalid.
        KeyError: If the requested account cannot be resolved.
        RuntimeError: On executor errors, including unsupported dry-run results.
        OSError: If configuration access or subprocess startup fails.

    The child inherits terminal streams; privilege decisions remain in
    ``processes``. No saved-PID validation is added here.
    """
    if not args.command:
        print("No command specified for exec.")
        sys.exit(1)

    as_user = None if args.as_user == "nobody" else args.as_user
    ns_config = load_namespace_config(args.ns_name)

    sys.exit(run_code_passthrough(
        args.command,
        ns=ns_config,
        as_user=as_user,
        dry_run=args.dry_run,
        verbose=args.verbose))
