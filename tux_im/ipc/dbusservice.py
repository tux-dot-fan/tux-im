"""Session-D-Bus service that lets tux-asr commit text through tux-im.

This module implements the tux-im half of the *tux-asr × tux-im integration
protocol v1*: tux-asr recognizes speech and, instead of synthesizing a paste
with wl-copy + ydotool, asks this engine to commit the text straight into the
focused input context.

The two projects stay independent.  Nothing here imports, reads or starts
anything belonging to tux-asr; tux-im simply offers a small versioned D-Bus
interface that is inert when nobody calls it.

Wire surface (see the protocol document for the full contract)::

    bus name    org.tuxdotfan.TuxIm          (session bus)
    object      /org/tuxdotfan/TuxIm
    interface   org.tuxdotfan.TuxIm.v1
    methods     GetStatus() -> a{sv}
                CommitText(s) -> b

Two layers, so the logic is testable without a bus:

* :class:`TuxImService` — pure state and the commit itself.  No D-Bus types in
  its public API; a mock client is enough to exercise every branch.
* :class:`DbusService` — owns the name and exports the object, forwarding the
  two methods into a :class:`TuxImService`.
"""

from __future__ import annotations

import logging
import threading
from typing import TYPE_CHECKING, Any, Protocol

import gi

gi.require_version("GLib", "2.0")
gi.require_version("Gio", "2.0")
gi.require_version("IBus", "1.0")

from gi.repository import Gio, GLib, IBus

if TYPE_CHECKING:
    pass

log = logging.getLogger(__name__)

#: Well-known session-bus name tux-im answers on.
TUXIM_BUS_NAME = "org.tuxdotfan.TuxIm"
#: Object path the v1 interface is exported at.
TUXIM_OBJECT_PATH = "/org/tuxdotfan/TuxIm"
#: Versioned interface name.  Breakages go to ``.v2``; ``.v1`` only grows.
TUXIM_IFACE = "org.tuxdotfan.TuxIm.v1"
#: Protocol version reported in :meth:`TuxImService.get_status`.
TUXIM_API_VERSION = 1

ENGINE_NAME = "tux-im"

#: v1 declares no optional capabilities; clients must tolerate new entries.
CAPABILITIES: tuple[str, ...] = ()

INTROSPECTION_XML = """<node>
  <interface name="org.tuxdotfan.TuxIm.v1">
    <method name="GetStatus">
      <arg name="status" type="a{sv}" direction="out"/>
    </method>
    <method name="CommitText">
      <arg name="text" type="s" direction="in"/>
      <arg name="accepted" type="b" direction="out"/>
    </method>
  </interface>
</node>
"""


class CommitClient(Protocol):
    """What the service commits through — the engine, or a test double.

    ``IBus.Engine.commit_text(text)`` delivers the text to whichever input
    context is focused right now; the engine is the object that owns that
    connection, so it *is* the client as far as protocol v1 is concerned.
    """

    def commit_text(self, text: IBus.Text) -> None: ...


class TuxImService:
    """State behind ``org.tuxdotfan.TuxIm.v1`` plus the commit it performs.

    The IBus lifecycle hooks drive it: :meth:`enable` from ``do_enable``,
    :meth:`disable` from ``do_disable``, :meth:`set_focus` from
    ``do_focus_in`` / ``do_focus_out``.  Every method is safe to call in any
    order and never raises — a broken caller must not be able to take the
    input method down with it.
    """

    def __init__(self, engine_name: str = ENGINE_NAME) -> None:
        self._engine_name = engine_name
        self._enabled = False
        self._has_focus = False
        self._client: CommitClient | None = None

    # ---- state, driven by the engine's IBus hooks ------------------------

    def enable(self, client: CommitClient | None) -> None:
        """``do_enable``: the engine is active and can carry a commit."""
        self._client = client
        self._enabled = client is not None

    def disable(self) -> None:
        """``do_disable``: forget the client and drop focus."""
        self._client = None
        self._enabled = False
        self._has_focus = False

    def set_focus(self, has_focus: bool) -> None:
        """``do_focus_in`` / ``do_focus_out``."""
        self._has_focus = bool(has_focus)

    # ---- protocol v1 -----------------------------------------------------

    def get_status(self) -> dict[str, Any]:
        """``GetStatus()`` — a snapshot of the state above.

        Read from memory only: no IBus round trip, no I/O, so it returns
        immediately no matter what the rest of the daemon is doing.
        """
        return {
            "api_version": TUXIM_API_VERSION,
            "enabled": self._enabled,
            "has_focus": self._has_focus,
            "engine": self._engine_name,
            "capabilities": list(CAPABILITIES),
        }

    def commit_text(self, text: str) -> bool:
        """``CommitText(text)`` — commit *text* to the focused context.

        Returns ``True`` only when the text was handed to IBus; ``False`` for
        every refusal (disabled, no client, unfocused, empty text) and for any
        failure, including a client that raises.  The text is passed through
        verbatim: no trimming, no punctuation conversion, no rewriting.
        """
        if not text:
            return False
        client = self._client
        if not self._enabled or client is None or not self._has_focus:
            log.debug(
                "CommitText refused (enabled=%s focus=%s client=%s)",
                self._enabled, self._has_focus, client is not None,
            )
            return False
        # IBus must be called from the GLib main loop thread.
        if threading.current_thread() is not threading.main_thread():
            GLib.idle_add(self._commit_in_loop, client, text)
            return True
        return self._commit_in_loop(client, text)

    def _commit_in_loop(self, client: CommitClient, text: str) -> bool:
        """Deliver *text* through *client*; ``False`` on any failure."""
        try:
            client.commit_text(IBus.Text.new_from_string(text))
        except Exception:  # never propagate to a D-Bus caller
            log.exception("CommitText failed")
            return False
        log.debug("CommitText delivered %d char(s)", len(text))
        return True


class DbusService:
    """Owns :data:`TUXIM_BUS_NAME` and exports the v1 object.

    Call :meth:`start` from the GLib main loop (the engine's ``main`` does that
    before ``IBus.main()``) and :meth:`stop` on the way out.  Losing the race
    for the name is logged and otherwise harmless: the input method keeps
    working, tux-asr just falls back to its own injection path.
    """

    def __init__(self, service: TuxImService) -> None:
        self._service = service
        self._owner_id = 0
        self._registration = 0

    # ---- lifecycle -------------------------------------------------------

    def start(self) -> int:
        """Request the bus name; the object is exported once acquired."""
        if self._owner_id:
            return self._owner_id
        self._owner_id = Gio.bus_own_name(
            Gio.BusType.SESSION,
            TUXIM_BUS_NAME,
            Gio.BusNameOwnerFlags.NONE,
            self._on_bus_acquired,
            self._on_name_acquired,
            self._on_name_lost,
        )
        log.debug("Requested %s (owner id %s)", TUXIM_BUS_NAME, self._owner_id)
        return self._owner_id

    def stop(self) -> None:
        """Release the bus name and the exported object."""
        if self._owner_id:
            Gio.bus_unown_name(self._owner_id)
            self._owner_id = 0
        self._registration = 0

    # ---- Gio bus_own_name callbacks --------------------------------------

    def _on_bus_acquired(self, connection: Gio.DBusConnection, _name: str) -> None:
        try:
            node = Gio.DBusNodeInfo.new_for_xml(INTROSPECTION_XML)
            iface = node.lookup_interface(TUXIM_IFACE)
            self._registration = connection.register_object(
                TUXIM_OBJECT_PATH,
                iface,
                self._on_method_call,
                None,
                None,
            )
            log.info("Exporting %s at %s", TUXIM_IFACE, TUXIM_OBJECT_PATH)
        except Exception:
            log.exception("Could not export %s", TUXIM_IFACE)

    def _on_name_acquired(self, _connection: Gio.DBusConnection, name: str) -> None:
        log.info("Acquired bus name %s", name)

    def _on_name_lost(self, _connection: Gio.DBusConnection, name: str) -> None:
        # Another instance already owns it (a leftover from a crash, most
        # likely).  tux-im itself is unaffected; tux-asr will just talk to
        # that one or fall back.
        log.warning("Could not acquire bus name %s — already owned", name)

    # ---- method dispatch -------------------------------------------------

    def _on_method_call(
        self,
        _connection: Gio.DBusConnection,
        _sender: str,
        _object_path: str,
        _interface_name: str,
        method_name: str,
        parameters: GLib.Variant,
        invocation: Gio.DBusMethodInvocation,
    ) -> None:
        try:
            if method_name == "GetStatus":
                invocation.return_value(
                    GLib.Variant("(a{sv})", (self._status_variant(),))
                )
                return
            if method_name == "CommitText":
                text = parameters.unpack()[0]
                accepted = self._service.commit_text(str(text))
                invocation.return_value(GLib.Variant("(b)", (accepted,)))
                return
            log.warning("Unknown method %s on %s", method_name, TUXIM_IFACE)
        except Exception:
            log.exception("D-Bus call %s failed", method_name)

    def _status_variant(self) -> dict[str, GLib.Variant]:
        """The ``GetStatus`` dict with each field in its declared type."""
        status = self._service.get_status()
        return {
            "api_version": GLib.Variant("u", status["api_version"]),
            "enabled": GLib.Variant("b", status["enabled"]),
            "has_focus": GLib.Variant("b", status["has_focus"]),
            "engine": GLib.Variant("s", status["engine"]),
            "capabilities": GLib.Variant("as", status["capabilities"]),
        }
