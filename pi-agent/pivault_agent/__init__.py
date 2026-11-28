"""pi-agent: the host-side control service for PiVault.

Runs as root on the Raspberry Pi, listens only on a Unix socket, and can do nothing except a
fixed allowlist of actions. See README.md for the threat model.
"""

__version__ = "0.1.0"
