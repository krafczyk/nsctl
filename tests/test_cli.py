"""Characterize CLI dispatch without executing commands or reading host state."""

import argparse
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from dataclasses import is_dataclass
import hashlib
import io
import os
from pathlib import Path
import shlex
import subprocess
import sys
import unittest
from unittest.mock import patch

from nsctl import VERSION, cmds
from nsctl.config import Namespaces, NSInfo


# Keep ownership explicit so the same assertions follow the handlers when moved.
HANDLERS = {
    name: f"nsctl.commands.{module}.{name}"
    for module, names in (
        ("lifecycle", ("list_namespaces", "create_namespace", "show_namespace", "destroy_namespace")),
        ("execution", ("ps", "exec_in_namespace")),
        ("networking", ("net_init", "net_status_namespace")),
        ("interfaces", ("net_add_macvlan", "net_add_veth", "net_del_macvlan", "net_del_veth")),
        ("forwarding", ("net_add_port_forward",)),
    )
    for name in names
}
EXEC_MODULE = "nsctl.commands.execution"
CASES = (
    (["list"], "list_namespaces", False, {}),
    (["create", "demo", "--net", "--mount", "--sudo"], "create_namespace",
     True, {"ns_name": "demo", "net": True, "mount": True, "sudo": True,
            "pid": False, "dry_run": False, "verbose": False}),
    (["show", "demo"], "show_namespace", True, {"ns_name": "demo"}),
    (["destroy", "demo", "--force", "--sudo"], "destroy_namespace", True,
     {"ns_name": "demo", "force": True, "sudo": True}),
    (["ps", "demo", "-o", "pid,args"], "ps", True,
     {"ns_name": "demo", "ps_args": ["-o", "pid,args"]}),
    (["exec", "--as-user", "alice", "--verbose", "demo", "printf", "%s", "a b", "--help"],
     "exec_in_namespace", True,
     {"ns_name": "demo", "as_user": "alice", "verbose": True,
      "command": ["printf", "%s", "a b", "--help"]}),
    (["net", "init", "demo", "--dry-run"], "net_init", False,
     {"ns_name": "demo", "dry_run": True}),
    (["net", "status"], "net_status_namespace", True, {"ns_name": []}),
    (["net", "status", "demo", "other", "--verbose"], "net_status_namespace",
     True, {"ns_name": ["demo", "other"], "verbose": True}),
    (["net", "add", "macvlan", "demo", "--dev", "mv0", "--host-if", "eth0",
      "--ip", "192.0.2.3"], "net_add_macvlan", True,
     {"ns_name": "demo", "dev": "mv0", "host_if": "eth0", "ip": "192.0.2.3"}),
    (["net", "add", "veth", "demo", "--host-ip", "192.0.2.3", "--host-if",
      "eth0", "--ns-subnet", "192.0.3.0"], "net_add_veth", True,
     {"ns_name": "demo", "host_ip": "192.0.2.3", "host_if": "eth0",
      "ns_subnet": "192.0.3.0"}),
    (["net", "add", "port-forward", "demo", "--host-veth", "demo0",
      "--ns-veth", "demo1", "--ports", "6000-6100"], "net_add_port_forward",
     False, {"ns_name": "demo", "host_veth": "demo0", "ns_veth": "demo1",
             "ports": "6000-6100"}),
    (["net", "del", "macvlan", "demo"], "net_del_macvlan", False,
     {"ns_name": "demo", "dev": "macvlan0"}),
    (["net", "del", "veth", "demo", "--host-dev", "demo0", "--ns-dev", "demo1"],
     "net_del_veth", True,
     {"ns_name": "demo", "host_dev": "demo0", "ns_dev": "demo1"}),
)
HELP_PATHS = (
    [], ["list"], ["create"], ["show"], ["destroy"], ["ps"], ["exec"],
    ["net"], ["net", "init"], ["net", "status"], ["net", "add"],
    ["net", "add", "macvlan"], ["net", "add", "veth"],
    ["net", "add", "port-forward"], ["net", "del"],
    ["net", "del", "macvlan"], ["net", "del", "veth"],
)


def namespace_config():
    """Return an in-memory namespace configuration for execution tests."""
    return NSInfo(name="demo", pid=4321, namespaces=Namespaces(
        net=True, mount=True, pid=False, ipc=False, uts=False,
        user=False, cgroup=False, time=False,
    ))


class CLITests(unittest.TestCase):
    def setUp(self):
        # Any unexpected subprocess call fails closed, including malformed input.
        for name in ("run", "Popen", "check_output"):
            self.enterContext(patch(
                f"subprocess.{name}",
                side_effect=AssertionError("Unexpected subprocess execution"),
            ))

    def invoke(self, argv):
        with patch.object(sys, "argv", ["nsctl", *argv]):
            return cmds.main()

    def test_every_supported_dispatch_and_argument_conversion(self):
        for argv, name, dataclass_expected, expected in CASES:
            with self.subTest(argv=argv), ExitStack() as stack:
                handlers = {
                    key: stack.enter_context(patch(path))
                    for key, path in HANDLERS.items()
                }
                self.invoke(argv)
                handlers[name].assert_called_once()
                for other in handlers.keys() - {name}:
                    handlers[other].assert_not_called()
                args, = handlers[name].call_args.args
                self.assertEqual(is_dataclass(args), dataclass_expected)
                if not dataclass_expected:
                    self.assertIsInstance(args, argparse.Namespace)
                for key, value in expected.items():
                    self.assertEqual(getattr(args, key), value)

    def test_help_and_version(self):
        outputs = []
        with patch.dict(os.environ, {"COLUMNS": "80"}):
            for path in HELP_PATHS:
                output = io.StringIO()
                with self.subTest(path=path), redirect_stdout(output):
                    with self.assertRaises(SystemExit) as raised:
                        self.invoke([*path, "--help"])
                    self.assertEqual(raised.exception.code, 0)
                self.assertIn("usage: nsctl", output.getvalue())
                outputs.append(output.getvalue())
        digest = hashlib.sha256("\0".join(outputs).encode()).hexdigest()
        # Snapshot of every help page before splitting cmds.py, at 80 columns.
        self.assertEqual(digest, "a31de21b8b0b469b6a965c3ea85e5a75b70be713952d3742a5bdfe491971bd94")
        output = io.StringIO()
        with redirect_stdout(output), self.assertRaises(SystemExit) as raised:
            self.invoke(["--version"])
        self.assertEqual(raised.exception.code, 0)
        self.assertEqual(output.getvalue(), f"nsctl {VERSION}\n")

    def test_malformed_or_missing_arguments_never_dispatch(self):
        invalid = (
            [], ["create"], ["show"], ["destroy"], ["ps"], ["exec"],
            ["net"], ["net", "init"], ["net", "add"], ["net", "del"],
            ["net", "add", "macvlan"], ["net", "add", "veth"],
            ["net", "add", "port-forward"], ["net", "del", "macvlan"],
            ["net", "del", "veth", "demo", "--host-dev"],
            ["net", "add", "macvlan", "demo", "--dry-run"],
            ["exec", "--as-user"], ["create", "demo", "--unknown"],
            ["status"], ["net", "del", "port-forward", "demo"],
        )
        for argv in invalid:
            with self.subTest(argv=argv), ExitStack() as stack:
                handlers = [stack.enter_context(patch(path))
                            for path in HANDLERS.values()]
                stack.enter_context(redirect_stderr(io.StringIO()))
                with self.assertRaises(SystemExit) as raised:
                    self.invoke(argv)
                self.assertEqual(raised.exception.code, 2)
                for handler in handlers:
                    handler.assert_not_called()

    def test_expressvpn_helper_command_shapes(self):
        root = Path(__file__).resolve().parents[1]
        expected = {
            "expressvpn_create.sh": [
                ["create", "expressvpn", "--net", "--mount", "--sudo"],
                ["net", "init", "expressvpn"],
                ["net", "add", "macvlan", "expressvpn"],
                ["net", "add", "veth", "expressvpn"],
                ["net", "add", "port-forward", "expressvpn", "--ports", "6000-6100"],
            ],
            "expressvpn_launch.sh": [
                ["exec", "expressvpn", "/opt/expressvpn/bin/expressvpn-daemon"],
            ],
            "expressvpn_shell.sh": [
                ["exec", "expressvpn", "bash", "-c", "sudo -u matthew -i"],
            ],
        }
        for filename, commands in expected.items():
            parsed = [shlex.split(line)[1:] for line in
                      (root / filename).read_text().splitlines()
                      if line.startswith("nsctl ")]
            self.assertEqual(parsed, commands)
            for argv in parsed:
                with self.subTest(filename=filename, argv=argv), ExitStack() as stack:
                    handlers = [stack.enter_context(patch(path))
                                for path in HANDLERS.values()]
                    self.invoke(argv)
                    self.assertEqual(sum(h.call_count for h in handlers), 1)

    def test_exec_passthrough_options_and_exit_status(self):
        cases = (
            (["exec", "demo", "printf", "a b", "--as-user", "bob"],
             ["printf", "a b", "--as-user", "bob"], None, False, False),
            (["exec", "--as-user", "alice", "--verbose", "--dry-run", "demo",
              "bash", "-c", "echo hello"],
             ["bash", "-c", "echo hello"], "alice", True, True),
            (["exec", "--as-user", "nobody", "demo", "--", "echo", "--help"],
             ["echo", "--help"], None, False, False),
        )
        for argv, command, user, verbose, dry_run in cases:
            with self.subTest(argv=argv), patch(
                f"{EXEC_MODULE}.load_namespace_config", return_value=namespace_config()
            ) as load, patch(
                f"{EXEC_MODULE}.run_code_passthrough", return_value=37
            ) as run:
                with self.assertRaises(SystemExit) as raised:
                    self.invoke(argv)
                self.assertEqual(raised.exception.code, 37)
                load.assert_called_once_with("demo")
                run.assert_called_once_with(
                    command, ns=load.return_value, as_user=user,
                    dry_run=dry_run, verbose=verbose,
                )

    def test_exec_missing_command_rejected_before_config_or_execution(self):
        with patch(f"{EXEC_MODULE}.load_namespace_config") as load, patch(
            f"{EXEC_MODULE}.run_code_passthrough"
        ) as run, redirect_stdout(io.StringIO()) as output:
            with self.assertRaises(SystemExit) as raised:
                self.invoke(["exec", "demo"])
            self.assertEqual(raised.exception.code, 1)
            self.assertEqual(output.getvalue(), "No command specified for exec.\n")
            load.assert_not_called()
            run.assert_not_called()

    def test_parser_to_exec_handler_to_subprocess_in_memory(self):
        with patch(
            f"{EXEC_MODULE}.load_namespace_config", return_value=namespace_config()
        ), patch("nsctl.processes.check_ops", return_value=False), patch(
            "nsctl.processes.shutil.which", return_value="/mock/sudo"
        ), patch("nsctl.processes.get_uid", return_value=1001), patch(
            "nsctl.processes.get_gid", return_value=1002
        ), patch("nsctl.processes.os.getcwd", return_value="/work"), patch(
            "subprocess.run", return_value=subprocess.CompletedProcess([], 23)
        ) as run:
            with self.assertRaises(SystemExit) as raised:
                self.invoke(["exec", "--as-user", "alice", "demo", "printf", "%s", "a b"])
            self.assertEqual(raised.exception.code, 23)
            run.assert_called_once_with(
                ["/mock/sudo", "-n", "nsenter", "-t", "4321", "--all", "--wd=/work",
                 "--setuid=1001", "--setgid=1002", "--", "printf", "%s", "a b"],
                text=True, stdin=None, stdout=None, stderr=None,
                capture_output=False, env=None, check=False,
            )


if __name__ == "__main__":
    unittest.main()
