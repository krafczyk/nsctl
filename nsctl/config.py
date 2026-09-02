"""Persistent namespace configuration models and storage helpers."""

import os
from pydantic import BaseModel, Field
from typing import Literal, Annotated


def get_ns_config_base_path() -> str:
    """Return the persistent per-user directory used for namespace state.

    The path honors ``XDG_STATE_HOME`` when set and otherwise uses
    ``~/.local/state``. The function does not create the directory.

    Returns:
        The absolute or user-configured path to nsctl's state directory.
    """
    state_home = os.environ.get("XDG_STATE_HOME")
    if not state_home:
        state_home = os.path.join(os.path.expanduser("~"), ".local", "state")
    return os.path.join(state_home, "nsctl")


ns_config_base_path = get_ns_config_base_path()


# Grouped Namespace information for serialization
class Namespaces(BaseModel):
    net: bool
    mount: bool
    pid: bool
    ipc: bool
    uts: bool
    user: bool
    cgroup: bool
    time: bool

    def is_nonhost(self):
        return any([
            self.net,
            self.mount,
            self.pid,
            self.ipc,
            self.uts,
            self.user,
            self.cgroup,
            self.time])


class NetMacvlan(BaseModel):
    kind: Literal["macvlan"]
    host_if: str
    name: str
    ip: str


class NetVeth(BaseModel):
    kind: Literal["veth"]
    host_veth: str
    ns_veth: str
    host_veth_ip: str
    ns_veth_ip: str
    host_if: str
    host_ip: str
    host_subnet: str
    ns_subnet: str

class NetHostForward(BaseModel):
    kind: Literal["host_forward"]
    host_ip: str
    ns_ip: str
    port: str # Can be a range as well


NetItem = Annotated[
    NetMacvlan | NetHostForward | NetVeth,
    Field(discriminator="kind")
]


class NSInfo(BaseModel):
    name: str
    pid: int
    namespaces: Namespaces
    net: list[NetItem] = Field(default_factory=list)


def load_namespace_config(ns_name: str) -> NSInfo:
    """Load and validate a namespace configuration from persistent state.

    Args:
        ns_name: Name of the managed namespace.

    Returns:
        The validated namespace configuration.

    Raises:
        FileNotFoundError: If the namespace configuration does not exist.
        pydantic.ValidationError: If the stored JSON does not match ``NSInfo``.
    """
    config_path = os.path.join(
        ns_config_base_path,
        ns_name,
        "configuration.conf"
    )

    if not os.path.exists(config_path):
        raise FileNotFoundError(f"Configuration file for namespace {ns_name} not found at {config_path}")
    with open(config_path) as f:
        return NSInfo.model_validate_json(f.read())


def save_namespace_config(ns_name: str, config: NSInfo):
    """Serialize a namespace configuration to its persistent state file.

    Args:
        ns_name: Name of the managed namespace.
        config: Validated configuration to serialize.

    Raises:
        OSError: If the configuration file cannot be written.
    """
    config_path = os.path.join(
        ns_config_base_path,
        ns_name,
        "configuration.conf"
    )
    with open(config_path, "w") as f:
        _ = f.write(config.model_dump_json(indent=2))
