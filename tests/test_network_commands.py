"""Characterize network selection and generated commands using in-memory state."""

from contextlib import redirect_stdout
import io
import subprocess
import unittest
from unittest.mock import call, patch

from nsctl import network
from nsctl.commands import arguments, forwarding, interfaces, networking
from nsctl.config import Namespaces, NSInfo, NetMacvlan, NetVeth


INTERFACES_MODULE = "nsctl.commands.interfaces"
PORTS_MODULE = "nsctl.commands.forwarding"
NETWORK_MODULE = "nsctl.commands.networking"


def namespace_config(net=None):
    """Return isolated, in-memory state with network and mount namespaces."""
    return NSInfo(name="demo", pid=4321, namespaces=Namespaces(
        net=True, mount=True, pid=False, ipc=False, uts=False,
        user=False, cgroup=False, time=False,
    ), net=[] if net is None else net)


def veth(prefix):
    """Return a configured veth pair for interface-selection tests."""
    return NetVeth(
        kind="veth", host_veth=f"{prefix}0", ns_veth=f"{prefix}1",
        host_veth_ip="192.0.3.1", ns_veth_ip="192.0.3.2",
        host_if="eth0", host_ip="192.0.2.10", host_subnet="192.0.2.0",
        ns_subnet="192.0.3.0",
    )


class NetworkBoundaryTests(unittest.TestCase):
    def setUp(self):
        for name in ("run", "Popen", "check_output"):
            self.enterContext(patch(
                f"subprocess.{name}", side_effect=AssertionError("Unexpected subprocess"),
            ))
        self.enterContext(redirect_stdout(io.StringIO()))

    def test_primary_interface_route_selection_and_failure(self):
        with patch("nsctl.network.run_check_output", return_value=(
            "8.8.8.8 via 192.0.2.1 dev eth0 src 192.0.2.10 uid 1000\n"
        )) as run:
            self.assertEqual(network.get_active_ip_iface(), ("eth0", "192.0.2.10"))
            run.assert_called_once_with("ip route get 8.8.8.8")
        with patch("nsctl.network.run_check_output", side_effect=subprocess.CalledProcessError(1, "ip")):
            with self.assertRaisesRegex(RuntimeError, "No active non-loopback interface"):
                network.get_active_ip_iface()

    def test_ipv4_extraction_requires_requested_global_interface(self):
        output = (
            "    inet 127.0.0.1/8 scope host lo\n"
            "    inet 192.0.2.5/24 brd 192.0.2.255 scope global eth0\n"
            "    inet 198.51.100.8/24 scope global mv.0\n"
            "    inet6 2001:db8::1/64 scope global\n"
        )
        self.assertEqual(network.extract_ipv4_address(output, "mv.0"), "198.51.100.8")
        self.assertEqual(network.extract_ipv4_address(output, "eth0"), "192.0.2.5")
        for name in ("lo", "mvX0", "absent"):
            self.assertIsNone(network.extract_ipv4_address(output, name))
        self.assertIsNone(network.extract_ipv4_address("", "eth0"))

    def test_macvlan_command_generation_and_saved_address(self):
        config = namespace_config()
        args = interfaces.NetAddMacvlanArgs(
            ns_name="demo", verbose=True, dev="mv0", host_if=None, ip=None,
        )
        with patch(f"{INTERFACES_MODULE}.load_namespace_config", return_value=config), patch(
            f"{INTERFACES_MODULE}.get_active_ip_iface", return_value=("eth0", "192.0.2.10")
        ) as detect, patch(f"{INTERFACES_MODULE}.run_check") as run, patch(
            f"{INTERFACES_MODULE}.run_code_output",
            return_value=(0, "    inet 192.0.2.5/24 scope global mv0\n"),
        ) as output, patch(f"{INTERFACES_MODULE}.save_namespace_config") as save:
            interfaces.net_add_macvlan(args)
            detect.assert_called_once_with()
            self.assertEqual(run.call_args_list, [
                call("ip link add link eth0 name mv0 type macvlan mode bridge", escalate="sudo", verbose=True),
                call("ip link set mv0 netns demo", escalate="sudo", verbose=True),
                call("dhclient mv0", escalate="sudo", ns=config, verbose=True),
            ])
            output.assert_called_once_with("ip addr show mv0", verbose=True, ns=config)
            self.assertEqual(config.net, [
                NetMacvlan(kind="macvlan", host_if="eth0", name="mv0", ip="192.0.2.5"),
            ])
            save.assert_called_once_with("demo", config=config)

    def test_port_forward_selects_first_or_matching_pair(self):
        first, second = veth("a"), veth("b")
        macvlan = NetMacvlan(kind="macvlan", host_if="eth0", name="mv0", ip="192.0.2.5")
        config = namespace_config([macvlan, first, second])
        for host, ns, selected in (
            (None, None, first), ("b0", None, second),
            (None, "b1", second), ("b0", "b1", second),
        ):
            with self.subTest(host=host, ns=ns), patch(
                f"{PORTS_MODULE}.load_namespace_config", return_value=config
            ), patch(f"{PORTS_MODULE}.add_port_forward") as add:
                forwarding.net_add_port_forward(forwarding.PortForwardAddArgs(
                    ns_name="demo", verbose=True, dry_run=False,
                    host_veth=host, ns_veth=ns, ports="6000-6100",
                ))
                add.assert_called_once_with(
                    config, "6000-6100", selected.host_veth_ip, selected.ns_veth_ip,
                    selected.host_veth, selected.ns_veth, verbose=True, dry_run=False,
                )
        with patch(f"{PORTS_MODULE}.load_namespace_config", return_value=config), patch(
            f"{PORTS_MODULE}.add_port_forward"
        ) as add:
            with self.assertRaisesRegex(RuntimeError, "No veth interface"):
                forwarding.net_add_port_forward(forwarding.PortForwardAddArgs(
                    ns_name="demo", verbose=False, dry_run=False,
                    host_veth="a0", ns_veth="b1", ports="8080",
                ))
            add.assert_not_called()

    def test_port_forward_rule_shapes_and_invalid_range_boundary(self):
        config = namespace_config()
        with patch(f"{PORTS_MODULE}.run_check") as run, patch(
            f"{PORTS_MODULE}.enable_route_localnet"
        ) as enable:
            forwarding.add_port_forward(
                config, "6000-6100", "192.0.3.1", "192.0.3.2", "demo0", "demo1",
                verbose=True,
            )
            commands = [
                "ip netns exec demo iptables -t nat -A OUTPUT -p tcp -d 127.0.0.1 --dport 6000:6100 -j DNAT --to-destination 192.0.3.1",
                "ip netns exec demo iptables -t nat -A POSTROUTING -o demo1 -s 127.0.0.1 -d 192.0.3.1 -p tcp --dport 6000:6100 -j SNAT --to-source 192.0.3.2",
                "iptables -A FORWARD -i demo0 -o lo -p tcp  -d 127.0.0.1 --dport 6000:6100 -j ACCEPT",
                "iptables -t nat -A PREROUTING -i demo0 -p tcp --dport 6000:6100 -j DNAT --to-destination 127.0.0.1",
                "iptables -t nat -A POSTROUTING -o lo -p tcp -d 127.0.0.1 --dport 6000:6100 -s 192.0.3.2 -j SNAT --to-source 127.0.0.1",
            ]
            self.assertEqual(run.call_args_list, [
                call(command, verbose=True, dry_run=False, escalate="sudo")
                for command in commands
            ])
            self.assertEqual(enable.call_args_list, [
                call("demo0"), call("demo1", ns_name="demo"),
            ])
            run.reset_mock()
            enable.reset_mock()
            with self.assertRaisesRegex(ValueError, "Invalid port range"):
                forwarding.add_port_forward(config, "80,443", "a", "b", "c", "d")
            run.assert_not_called()
            enable.assert_not_called()

    def test_network_init_commands_and_mount_requirement(self):
        config = namespace_config()
        args = arguments.NSBasicArgs(ns_name="demo", dry_run=False, verbose=True)
        with patch(f"{NETWORK_MODULE}.load_namespace_config", return_value=config), patch(
            f"{NETWORK_MODULE}.run_check"
        ) as run, patch(f"{NETWORK_MODULE}.net_init_dns_config") as dns:
            networking.net_init(args)
            self.assertEqual(run.call_args_list, [
                call("ip link set dev lo up", ns=config, dry_run=False, verbose=True),
                call("ip netns attach demo 4321", escalate="sudo", dry_run=False, verbose=True),
            ])
            dns.assert_called_once_with(args)
            config.namespaces.net = False
            run.reset_mock()
            with self.assertRaisesRegex(RuntimeError, "No network namespace"):
                networking.net_init(args)
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
