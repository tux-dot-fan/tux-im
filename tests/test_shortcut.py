"""Tests for the shortcut parser and multi-key binding support."""

from __future__ import annotations

import pytest

from tux_im.config.config import ShortcutSection, _merge
from tux_im.shortcut import ShortcutManager, parse_shortcut


def test_parse_simple_key() -> None:
    p = parse_shortcut("space")
    assert p.keyval != 0


def test_parse_ctrl_modifier() -> None:
    p = parse_shortcut("<Ctrl>g")
    assert p.keyval != 0
    assert p.modifiers != 0


def test_parse_multiple_modifiers() -> None:
    p = parse_shortcut("<Ctrl><Shift>m")
    assert p.keyval != 0
    assert p.modifiers != 0


def test_parse_invalid() -> None:
    with pytest.raises(ValueError, match="empty shortcut spec"):
        parse_shortcut("")
    with pytest.raises(ValueError, match="unknown key name"):
        parse_shortcut("NotAKeyName12345")


def test_parse_plus_minus_equal() -> None:
    """`+` (plus, Shift+=), `-` (minus), and `=` (equal) all parse to valid keysyms.

    These are the keys users expect to use for candidate page navigation on a
    US keyboard layout.  `plus` requires Shift, but `equal` is the unshifted
    form of the same physical key — both must be bindable.
    """
    for spec in ("plus", "minus", "equal"):
        p = parse_shortcut(spec)
        assert p.keyval != 0, f"{spec!r} did not resolve to a keyval"


def test_page_up_default_includes_minus() -> None:
    """The default `page_up` binding includes `-` (Rime-style minus for
    paging up) so users can use the keyboard shortcut for navigating
    to the previous page of candidates.
    """
    section = ShortcutSection()
    assert "minus" in section.page_up
    assert "bracketleft" in section.page_up


def test_page_down_default_includes_equal_and_plus() -> None:
    """The default `page_down` binding covers both `=` and `+`.

    `+` is Shift+`=` on a US layout.  It used to be left out on the theory
    that `+` should always emit `＋`; in practice the page menu is only
    consuming when candidates are showing (`page_candidates` falls through
    otherwise), so binding `+` gives paging while a menu is open and still
    emits `＋` when it is not.
    """
    section = ShortcutSection()
    assert "equal" in section.page_down
    assert "bracketright" in section.page_down
    assert "plus" in section.page_down


def test_shifted_keysym_matches_with_shift_in_state() -> None:
    """A binding on a shifted keysym must match the SHIFT_MASK IBus sends.

    `+` is only reachable with Shift held, so the event carries
    ``SHIFT_MASK`` in ``state``.  The parsed shortcut has to ignore that bit
    or the binding can never fire — which is exactly why `+` paging did
    nothing for so long.
    """
    import gi
    gi.require_version("IBus", "1.0")
    from gi.repository import IBus

    shift_mask = int(IBus.ModifierType.SHIFT_MASK)
    kv = lambda n: int(IBus.keyval_from_name(n))  # noqa: E731

    p = parse_shortcut("plus")
    assert p.matches(kv("plus"), shift_mask), "plus must match with SHIFT held"
    assert p.matches(kv("plus"), 0), "plus must also match without SHIFT"
    assert not p.matches(kv("equal"), shift_mask), "equal is a different key"
    assert not p.matches(kv("minus"), 0)

    # Unshifted keys are unaffected: `=` must not match when Shift is held
    # (that keyval is `plus`, not `equal`).
    e = parse_shortcut("equal")
    assert e.matches(kv("equal"), 0)
    assert not e.matches(kv("plus"), shift_mask)


def test_explicit_shift_modifier_still_distinguishes() -> None:
    """`<Shift>space` must keep requiring Shift — the fix must not make
    every binding ignore the Shift bit."""
    import gi
    gi.require_version("IBus", "1.0")
    from gi.repository import IBus

    shift_mask = int(IBus.ModifierType.SHIFT_MASK)
    space = int(IBus.keyval_from_name("space"))

    p = parse_shortcut("<Shift>space")
    assert p.matches(space, shift_mask)
    assert not p.matches(space, 0)

    commit = parse_shortcut("space")
    assert commit.matches(space, 0)
    assert not commit.matches(space, shift_mask)


def test_shortcut_manager_routes_all_aliases_to_same_action() -> None:
    """ShortcutManager.rebuild binds every spec in a list to the same action.

    Pressing `[` and `-` should both trigger `page_up`.  Pressing `]`,
    `=` and `+` should all trigger `page_down`.
    """
    import gi
    gi.require_version("IBus", "1.0")
    from gi.repository import IBus

    cfg_section = ShortcutSection()
    class _Cfg:
        shortcuts = cfg_section
    mgr = ShortcutManager(_Cfg())  # type: ignore[arg-type]
    bound: dict[str, set[str]] = {}
    for parsed, action in mgr._bindings:  # type: ignore[attr-defined]
        bound.setdefault(action, set()).add(
            IBus.keyval_name(parsed.keyval) or ""
        )
    # page_up
    assert "bracketleft" in bound["page_up"]
    assert "minus" in bound["page_up"]
    # page_down
    assert "bracketright" in bound["page_down"]
    assert "equal" in bound["page_down"]
    assert "plus" in bound["page_down"]


def test_merge_wraps_single_string_into_list() -> None:
    """A config file written before page_up/page_down became multi-key
    may still have ``page_up = "bracketleft"`` (str, not list).  _merge must
    wrap that into a one-element list so the user does not silently lose
    the alias list."""
    section = ShortcutSection()
    data = {"page_up": "bracketleft", "page_down": "equal"}
    merged = _merge(section, data)
    assert merged.page_up == ["bracketleft"]
    assert merged.page_down == ["equal"]
