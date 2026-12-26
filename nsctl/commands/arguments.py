"""Shared CLI argument dataclasses; construction has no external side effects."""

from dataclasses import dataclass
from typing import Annotated

from autoparser import Arg


@dataclass
class NSArgs:
    """Identify a managed namespace.

    Args:
        ns_name (str): Namespace group name, without existence validation.
    """

    ns_name: Annotated[str, Arg(help="The name of the namespace")]


@dataclass
class DryRunArgs:
    """Carry the existing dry-run switch without enforcing it.

    Args:
        dry_run (bool): Request command reporting; handlers retain their legacy
            limits and do not consistently suppress all side effects.
    """

    dry_run: Annotated[bool, Arg("--dry-run", help="If passed report the commands that would be run but not execute them", action="store_true")]


@dataclass
class VerboseArgs:
    """Carry the command-reporting switch.

    Args:
        verbose (bool): Request reporting at execution boundaries that support it.
    """

    verbose: Annotated[bool, Arg("--verbose", help="If passed report the commands that are being run", action="store_true")]


@dataclass
class NSBasicArgs(NSArgs, DryRunArgs, VerboseArgs):
    """Combine namespace name, dry-run request, and command reporting.

    Args:
        ns_name (str): Managed namespace name.
        dry_run (bool): Request dry-run behavior, subject to handler limitations.
        verbose (bool): Request command reporting.
    """

    pass
