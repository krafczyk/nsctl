"""Command handlers grouped by responsibility.

Each module owns its command-specific argument dataclasses and handlers.
``nsctl.cmds`` constructs the CLI; low-level operations remain in ``config``,
``network``, ``processes``, and ``utils``. Importing this package performs no
namespace or network operations.
"""
