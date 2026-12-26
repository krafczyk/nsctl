"""Build and dispatch the nsctl CLI.

The installed console entrypoint remains ``nsctl.cmds:main``. Parser creation
does not inspect host state or execute commands; handlers live in ``commands``.
"""

import argparse
from typing import cast

from autoparser import AddDataclassArguments, NamespaceToDataclass, DataclassType, Handler

from nsctl import VERSION
from nsctl.commands import arguments, execution, forwarding, interfaces, lifecycle, networking


def build_parser() -> argparse.ArgumentParser:
    """Construct the CLI without parsing arguments or running handlers.

    Returns:
        A new parser with the existing command names, help, options, and handler
        defaults. Handler argument conversion is requested only where the
        original CLI set ``arg_cls``; other handlers receive argparse namespaces.

    Invalid command lines are rejected by ``parse_args`` with ``SystemExit``.
    Building the parser performs no namespace, subprocess, or state operations.
    """
    parser: argparse.ArgumentParser = argparse.ArgumentParser(prog="nsctl", description="Namespace group control tool")
    _ = parser.add_argument("--version", action="version", version=f"nsctl {VERSION}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    parser_list = subparsers.add_parser("list", help="List namespace groups managed by nsctl")
    parser_list.set_defaults(func=lifecycle.list_namespaces)

    parser_create = subparsers.add_parser("create", help="Create a new namespace group")
    AddDataclassArguments(parser_create, lifecycle.CreateNSArgs)
    parser_create.set_defaults(func=lifecycle.create_namespace, arg_cls=lifecycle.CreateNSArgs)

    parser_show = subparsers.add_parser("show", help="Show information about a particular namespace group")
    AddDataclassArguments(parser_show, arguments.NSArgs)
    parser_show.set_defaults(func=lifecycle.show_namespace, arg_cls=arguments.NSArgs)

    parser_destroy = subparsers.add_parser("destroy", help="Destroy a namespace group")
    AddDataclassArguments(parser_destroy, lifecycle.DestroyNSArgs)
    parser_destroy.set_defaults(func=lifecycle.destroy_namespace, arg_cls=lifecycle.DestroyNSArgs)

    parser_ps = subparsers.add_parser("ps", help="Perform a ps on programs in a specific namespace")
    AddDataclassArguments(parser_ps, execution.PSArgs)
    parser_ps.set_defaults(func=execution.ps, arg_cls=execution.PSArgs)

    parser_exec = subparsers.add_parser("exec", help="Execute a command inside a grouped namespace")
    AddDataclassArguments(parser_exec, execution.ExecArgs)
    parser_exec.set_defaults(func=execution.exec_in_namespace, arg_cls=execution.ExecArgs)

    parser_net = subparsers.add_parser("net", help="Execute a network namespace operation")
    subparsers_net = parser_net.add_subparsers(dest="subcommand", required=True)

    parser_net_init = subparsers_net.add_parser("init", help="Initialize networking component")
    AddDataclassArguments(parser_net_init, arguments.NSBasicArgs)
    parser_net_init.set_defaults(func=networking.net_init)

    parser_net_status = subparsers_net.add_parser("status", help="Show network status")
    AddDataclassArguments(parser_net_status, networking.NetStatusArgs)
    parser_net_status.set_defaults(func=networking.net_status_namespace, arg_cls=networking.NetStatusArgs)

    parser_net_add = subparsers_net.add_parser("add", help="Add a networking component")
    subparsers_net_add = parser_net_add.add_subparsers(dest="subsubcommand", required=True)

    parser_net_add_macvlan = subparsers_net_add.add_parser("macvlan", help="Add a macvlan component to the network namespace.")
    AddDataclassArguments(parser_net_add_macvlan, interfaces.NetAddMacvlanArgs)
    parser_net_add_macvlan.set_defaults(func=interfaces.net_add_macvlan, arg_cls=interfaces.NetAddMacvlanArgs)

    parser_net_add_veth = subparsers_net_add.add_parser("veth", help="Add a veth component to the network namespace.")
    AddDataclassArguments(parser_net_add_veth, interfaces.NetAddVethArgs)
    parser_net_add_veth.set_defaults(func=interfaces.net_add_veth, arg_cls=interfaces.NetAddVethArgs)

    parser_net_add_port_forward = subparsers_net_add.add_parser("port-forward", help="Add port forwarding for a particular port or set of ports")
    AddDataclassArguments(parser_net_add_port_forward, forwarding.PortForwardAddArgs)
    parser_net_add_port_forward.set_defaults(func=forwarding.net_add_port_forward)

    parser_net_del = subparsers_net.add_parser("del", help="Remove a networking component")
    subparsers_net_del = parser_net_del.add_subparsers(dest="subsubcommand", required=True)

    parser_net_del_macvlan = subparsers_net_del.add_parser("macvlan", help="Remove a macvlan component from the network namespace.")
    AddDataclassArguments(parser_net_del_macvlan, interfaces.NetDelMacvlanArgs)
    parser_net_del_macvlan.set_defaults(func=interfaces.net_del_macvlan)

    parser_net_del_veth = subparsers_net_del.add_parser("veth", help="Remove a veth component from the network namespace.")
    AddDataclassArguments(parser_net_del_veth, interfaces.NetDelVethArgs)
    parser_net_del_veth.set_defaults(func=interfaces.net_del_veth, arg_cls=interfaces.NetDelVethArgs)

    return parser


def main() -> None:
    """Parse process arguments and invoke the selected handler.

    Returns:
        None if the handler returns normally.

    Raises:
        SystemExit: For help/version, invalid arguments, or handler exit statuses.
        Exception: Handler failures propagate without translation, preserving
            existing command behavior and partial-operation failure semantics.

    Dispatch may perform privileged namespace, network, process, or filesystem
    operations according to the selected handler's existing policy.
    """
    parser = build_parser()
    args: argparse.Namespace = parser.parse_args()
    if hasattr(args, 'arg_cls'):
        cls = cast(type[DataclassType], args.arg_cls)
        func = cast(Handler[DataclassType], args.func)
        func(NamespaceToDataclass(args, cls))
    else:
        args.func(args)  # pyright: ignore[reportAny]
