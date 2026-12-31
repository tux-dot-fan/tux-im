"""Inter-process interfaces exposed by tux-im.

``dbus_service`` implements the session-D-Bus contract that lets tux-asr
commit recognised speech straight through this IME (protocol v1).
"""

from __future__ import annotations

from tux_im.ipc.dbusservice import (
    TUXIM_API_VERSION,
    TUXIM_BUS_NAME,
    TUXIM_IFACE,
    TUXIM_OBJECT_PATH,
    DbusService,
    TuxImService,
)

__all__ = [
    "TUXIM_API_VERSION",
    "TUXIM_BUS_NAME",
    "TUXIM_IFACE",
    "TUXIM_OBJECT_PATH",
    "DbusService",
    "TuxImService",
]
