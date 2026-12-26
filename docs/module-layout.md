# Command module layout

The console entrypoint remains `nsctl.cmds:main`. `nsctl/cmds.py` owns explicit
parser construction and dispatch; `build_parser()` creates a new parser without
parsing arguments or executing handlers.

Command responsibilities are grouped under `nsctl/commands/`:

| Module | Responsibility |
| --- | --- |
| `arguments.py` | Shared namespace-name, dry-run, and verbosity argument mixins |
| `lifecycle.py` | Create, show, list, and destroy namespace groups |
| `execution.py` | Namespace process inspection, `ps`, and `exec` |
| `networking.py` | Network initialization, DNS overlays, status, and removal |
| `interfaces.py` | Macvlan/veth argument models, handlers, and removal helpers |
| `forwarding.py` | Veth selection and TCP port-forwarding command generation |

Command-specific dataclasses stay with their handlers. The parser imports
modules directly rather than relying on a registry or re-export facade.
Lifecycle teardown calls network removal and process inspection; other command
modules do not depend on lifecycle or parser code.

Existing low-level boundaries are unchanged:

- `config.py`: persistent namespace models and storage.
- `processes.py`: subprocess wrapping, namespace entry, and escalation.
- `network.py`: route/interface extraction, sysctls, and route/firewall scrubbing.
- `utils.py`: capability and identity helpers.

## Compatibility and inherited limitations

This split preserves command names, option definitions, help, remainder-token
handling, exit statuses, and privilege decisions. The original parser's mixture
of dataclass conversion and argparse namespaces is retained: `list`, `net init`,
`net del macvlan`, and `net add port-forward` receive argparse namespaces.
Only the console entrypoint is preserved as a `cmds` API; handler imports and
test patch targets now belong to the modules above.

This is not a lifecycle or security redesign. In particular:

- Dry-run is not an end-to-end safety boundary, and several handlers still
  perform filesystem or network operations without propagating it.
- Teardown ordering, saved-PID validation limits, and broad substring-based
  route/firewall cleanup are unchanged.
- Execution identity and capability checks remain in their existing boundaries.
  The `nobody` exec default means no explicit account override.
- Existing addressing heuristics, DHCP behavior, and ignored legacy options
  remain unchanged; command-specific docstrings call out these limits.
- User namespaces, VPN/provider integration, packaging, dependencies, and
  helper-script retirement are separate follow-ups. Future goals in
  `target-behavior.md` are not implemented by this split.

## Safe local verification

Using the existing environment, without bytecode output:

```sh
PYTHONDONTWRITEBYTECODE=1 nsctl_venv/bin/python -m unittest discover -s tests -v
```

`test_cli.py` characterizes every supported dispatch path, all help pages at a
fixed width, version output, malformed arguments, exec token boundaries and exit
status, and the existing ExpressVPN helpers' command shapes. The helpers are read
as text, never executed. One integration test uses the real parser, dataclass
conversion, handler, and process wrapper with in-memory config and mocked host
lookups/subprocess execution.

`test_network_commands.py` checks mocked network command generation, interface
selection, and IP extraction. `test_processes.py` checks exact command wrapping
and passthrough. Unexpected subprocess execution fails closed. These tests do
not enter namespaces, invoke sudo, contact providers, or establish user-namespace
feasibility. Known dangerous behavior is documented as inherited, not endorsed
as a permanent test contract.
