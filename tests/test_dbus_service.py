"""Unit tests for the tux-asr × tux-im D-Bus service (protocol v1).

The protocol asks that tux-im expose ``org.tuxdotfan.TuxIm.v1`` with
``GetStatus() -> a{sv}`` and ``CommitText(s) -> b``, driven by the IBus
lifecycle hooks.  These tests cover the service's state machine and the
commit path with a mock client — no running IBus daemon or session bus is
required.  The D-Bus plumbing itself is exercised separately by
`gdbus call --session --dest org.tuxdotfan.TuxIm ...`.
"""

from __future__ import annotations

import gi

gi.require_version("IBus", "1.0")
from gi.repository import IBus

from tux_im.ipc.dbusservice import (
    TUXIM_API_VERSION,
    TUXIM_BUS_NAME,
    TUXIM_IFACE,
    TUXIM_OBJECT_PATH,
    DbusService,
    TuxImService,
)


class _MockClient:
    """Records what the service asked it to commit."""

    def __init__(self, *, boom: bool = False) -> None:
        self.committed: list[str] = []
        self.calls: int = 0
        self._boom = boom

    def commit_text(self, text: IBus.Text) -> None:
        self.calls += 1
        if self._boom:
            raise RuntimeError("client exploded")
        self.committed.append(text.get_text())


# ---------------------------------------------------------------------------
# Constants (the wire contract tux-asr depends on)
# ---------------------------------------------------------------------------


def test_protocol_constants_are_stable() -> None:
    """These names/versions are the contract with tux-asr — changing them
    breaks the other project, so pin them."""
    assert TUXIM_BUS_NAME == "org.tuxdotfan.TuxIm"
    assert TUXIM_OBJECT_PATH == "/org/tuxdotfan/TuxIm"
    assert TUXIM_IFACE == "org.tuxdotfan.TuxIm.v1"
    assert TUXIM_API_VERSION == 1


# ---------------------------------------------------------------------------
# GetStatus
# ---------------------------------------------------------------------------


def test_initial_status_is_disabled_and_unfocused() -> None:
    service = TuxImService()
    status = service.get_status()
    assert status["api_version"] == 1
    assert status["enabled"] is False
    assert status["has_focus"] is False
    assert status["engine"] == "tux-im"
    assert status["capabilities"] == []


def test_enable_and_focus_are_reported() -> None:
    service = TuxImService()
    client = _MockClient()
    service.enable(client)
    service.set_focus(True)
    status = service.get_status()
    assert status["enabled"] is True
    assert status["has_focus"] is True
    assert status["api_version"] == 1


def test_disable_clears_every_field() -> None:
    service = TuxImService()
    service.enable(_MockClient())
    service.set_focus(True)
    service.disable()
    status = service.get_status()
    assert status["enabled"] is False
    assert status["has_focus"] is False
    assert status["api_version"] == 1  # version is never cleared


# ---------------------------------------------------------------------------
# CommitText — the happy path
# ---------------------------------------------------------------------------


def test_commit_text_delivers_when_enabled_and_focused() -> None:
    service = TuxImService()
    client = _MockClient()
    service.enable(client)
    service.set_focus(True)

    assert service.commit_text("你好") is True
    assert client.committed == ["你好"]
    assert client.calls == 1


def test_commit_text_is_verbatim_no_rewriting() -> None:
    """tux-im must not trim, normalise or re-punctuate tux-asr's text."""
    service = TuxImService()
    client = _MockClient()
    service.enable(client)
    service.set_focus(True)

    for text in ("  前后有空格  ", "半角,标点!", "a\nb", "😀 emoji"):
        assert service.commit_text(text) is True
    assert client.committed == ["  前后有空格  ", "半角,标点!", "a\nb", "😀 emoji"]


# ---------------------------------------------------------------------------
# CommitText — every refusal path returns False and does not touch the client
# ---------------------------------------------------------------------------


def test_commit_text_refused_when_disabled() -> None:
    service = TuxImService()
    client = _MockClient()
    # enable() never called → disabled, no client.
    assert service.commit_text("x") is False
    assert client.calls == 0


def test_commit_text_refused_after_disable() -> None:
    service = TuxImService()
    client = _MockClient()
    service.enable(client)
    service.set_focus(True)
    service.disable()

    assert service.commit_text("x") is False
    assert client.calls == 0


def test_commit_text_refused_without_focus() -> None:
    service = TuxImService()
    client = _MockClient()
    service.enable(client)
    # No focus_in yet.
    assert service.commit_text("x") is False
    assert client.calls == 0


def test_commit_text_refused_after_focus_out() -> None:
    service = TuxImService()
    client = _MockClient()
    service.enable(client)
    service.set_focus(True)
    assert service.commit_text("x") is True  # sanity: it works while focused

    service.set_focus(False)
    assert service.commit_text("y") is False
    assert client.committed == ["x"]


def test_commit_text_refused_for_empty_string() -> None:
    service = TuxImService()
    client = _MockClient()
    service.enable(client)
    service.set_focus(True)

    assert service.commit_text("") is False
    assert client.calls == 0


def test_commit_text_swallows_client_exception() -> None:
    """A client that raises must not surface as a D-Bus error."""
    service = TuxImService()
    client = _MockClient(boom=True)
    service.enable(client)
    service.set_focus(True)

    assert service.commit_text("x") is False
    assert client.calls == 1  # it was attempted


# ---------------------------------------------------------------------------
# Engine-side state machine
#
# The hooks in engine.py call enable/disable/set_focus with the engine as the
# client.  These tests simulate a full focus/enable cycle the way IBus drives
# it, to pin the sequence rather than the individual setter.
# ---------------------------------------------------------------------------


def test_ibus_lifecycle_sequence_enable_focus_out_disable() -> None:
    service = TuxImService()
    client = _MockClient()

    # IBus: do_enable → do_focus_in
    service.enable(client)
    service.set_focus(True)
    assert service.get_status()["enabled"] is True
    assert service.commit_text("第一句") is True

    # User switches window → do_focus_out
    service.set_focus(False)
    assert service.commit_text("不该提交") is False

    # User switches to another IME → do_disable
    service.disable()
    assert service.get_status()["enabled"] is False
    assert service.commit_text("更不该提交") is False

    assert client.committed == ["第一句"]


def test_enable_is_idempotent() -> None:
    """do_enable can fire repeatedly (IBus calls it per activation)."""
    service = TuxImService()
    first, second = _MockClient(), _MockClient()
    service.enable(first)
    service.enable(second)
    service.set_focus(True)

    assert service.commit_text("hi") is True
    assert first.calls == 0
    assert second.committed == ["hi"]


def test_engine_hooks_drive_the_service() -> None:
    """The real IBus hooks must reach the service.

    do_enable / do_focus_in / do_focus_out / do_disable are what IBus calls;
    if any of them forgets to notify the service, GetStatus goes stale and
    tux-asr gets a wrong answer about whether a commit can land.
    """
    import tux_im.engine as engine_mod

    service = TuxImService()
    engine_mod._ipc_service = service

    class _StubShortcuts:
        def reset(self) -> None:
            pass

        def register(self, _name: str, _handler: object) -> None:
            pass

    eng = engine_mod.TuxEngine.__new__(engine_mod.TuxEngine)
    eng._initialized = True
    eng._chinese_mode = True
    eng._mode_props = {}
    # Stub the IBus-facing pieces so only the hook wiring is under test.
    eng._lazy_init = lambda: None  # type: ignore[method-assign]
    eng._register_shortcut_handlers = lambda: None  # type: ignore[method-assign]
    eng._build_prop_list = lambda: None  # type: ignore[method-assign]
    eng.register_properties = lambda *_a, **_k: None  # type: ignore[method-assign]
    eng._update_mode_prop_check = lambda: None  # type: ignore[method-assign]
    eng._commit_and_reset = lambda: None  # type: ignore[method-assign]
    engine_mod._shortcuts = _StubShortcuts()  # type: ignore[assignment]

    try:
        eng.do_enable()
        assert service.get_status()["enabled"] is True

        eng.do_focus_in()
        assert service.get_status()["has_focus"] is True

        eng.do_focus_out()
        assert service.get_status()["has_focus"] is False

        eng.do_disable()
        status = service.get_status()
        assert status["enabled"] is False
        assert status["has_focus"] is False
    finally:
        engine_mod._ipc_service = None


def test_engine_hooks_tolerate_absent_ipc_service() -> None:
    """No IPC service (tests, or a failed startup) must not break the hooks."""
    import tux_im.engine as engine_mod

    assert engine_mod._ipc_service is None
    # The notifiers are no-ops rather than raising AttributeError.
    engine_mod._notify_ipc_disabled()
    engine_mod._notify_ipc_focus(True)


# ---------------------------------------------------------------------------
# DbusService — the export plumbing
# ---------------------------------------------------------------------------


def test_status_variant_uses_declared_types() -> None:
    """GetStatus must return a{sv} with each field in its declared type."""
    service = TuxImService()
    dbus = DbusService(service)
    variant = dbus._status_variant()

    assert set(variant) == {"api_version", "enabled", "has_focus", "engine", "capabilities"}
    assert variant["api_version"].get_type_string() == "u"
    assert variant["enabled"].get_type_string() == "b"
    assert variant["has_focus"].get_type_string() == "b"
    assert variant["engine"].get_type_string() == "s"
    assert variant["capabilities"].get_type_string() == "as"


def test_introspection_xml_declares_both_methods() -> None:
    from gi.repository import Gio

    node = Gio.DBusNodeInfo.new_for_xml(
        __import__("tux_im.ipc.dbusservice", fromlist=["INTROSPECTION_XML"]).INTROSPECTION_XML
    )
    iface = node.lookup_interface(TUXIM_IFACE)
    assert iface is not None
    names = {m.name for m in iface.methods}
    assert names == {"GetStatus", "CommitText"}


def test_stop_without_start_is_safe() -> None:
    """Stopping an unstarted service must not raise (shutdown ordering)."""
    DbusService(TuxImService()).stop()
