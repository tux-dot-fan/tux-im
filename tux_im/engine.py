"""Core IBus engine class."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING

import gi

gi.require_version("IBus", "1.0")
from gi.repository import IBus

from tux_im.input.base import Candidate, InputMode
from tux_im.input.emoji import EmojiMode
from tux_im.input.google_pinyin_mode import GooglePinyinMode
from tux_im.input.latin import LatinMode
from tux_im.input.pinyin import _ASCII_TO_CHINESE, _KEYVAL_NAME_TO_ASCII, PinyinMode
from tux_im.input.wbpy import WbpyMode
from tux_im.input.wubi import WubiMode

if TYPE_CHECKING:
    from tux_im.config.config import Config
    from tux_im.input.lexicon import Lexicon
    from tux_im.ipc.dbusservice import TuxImService
    from tux_im.shortcut import ShortcutManager

log = logging.getLogger(__name__)

_config: Config | None = None
_lexicon: Lexicon | None = None
_shortcuts: ShortcutManager | None = None
#: D-Bus IPC service (tux-asr integration v1).  ``None`` when the process
#: runs without one (tests, or a startup that failed to own the bus name) —
#: every call site below tolerates that.
_ipc_service: TuxImService | None = None

ENGINES_BY_MODE: dict[str, type] = {
    "pinyin": PinyinMode,
    "wubi": WubiMode,
    "wbpy": WbpyMode,  # 86 wubi + google pinyin
    "google": GooglePinyinMode,
}


# ---- D-Bus IPC hooks (tux-asr integration v1) ----------------------------
# Each helper is a no-op when no IPC service is running and swallows every
# exception: a broken IPC layer must never disturb typing.  The engine
# installs itself as the service's commit client so CommitText goes through
# the same IBus input context that ordinary typing uses.


def _notify_ipc_enabled(engine: TuxEngine) -> None:
    """``do_enable``: publish "enabled" and register *engine* as the client."""
    if _ipc_service is None:
        return
    try:
        _ipc_service.enable(engine)
    except Exception:
        log.exception("ipc: enable notification failed")


def _notify_ipc_disabled() -> None:
    """``do_disable``: drop the client and clear focus."""
    if _ipc_service is None:
        return
    try:
        _ipc_service.disable()
    except Exception:
        log.exception("ipc: disable notification failed")


def _notify_ipc_focus(has_focus: bool) -> None:
    """``do_focus_in`` / ``do_focus_out``: reflect focus changes."""
    if _ipc_service is None:
        return
    try:
        _ipc_service.set_focus(has_focus)
    except Exception:
        log.exception("ipc: focus notification failed")


# Property key GNOME Shell's IBus indicator watches for the language badge.
# See js/ui/status/keyboard.js in gnome-shell: a property whose key equals
# 'InputMode' has its symbol/label text used as the indicator text instead
# of the static `language` field from the engine descriptor.
INPUT_MODE_PROP_KEY: str = "InputMode"


class TuxEngine(IBus.Engine):  # type: ignore[misc]
    """Main IBus engine for TUX IM."""

    __gtype_name__ = "TuxEngine"

    def __init__(
        self,
        config: Config | None = None,
        lexicon: Lexicon | None = None,
        shortcuts: ShortcutManager | None = None,
    ) -> None:
        super().__init__()
        self._chinese_mode: bool = True
        self._page_index: int = 0
        self._chinese_prop_key: str = "tux-im:chinese"
        self._chinese_prop: IBus.Property | None = None
        self._mode_props: dict[str, IBus.Property] = {}
        self._initialized: bool = False

    def _lazy_init(self) -> None:
        if self._initialized:
            return
        if _config is None or _lexicon is None or _shortcuts is None:
            log.warning("_lazy_init: globals not ready yet (config=%s, lexicon=%s, shortcuts=%s)", _config, _lexicon, _shortcuts)
            return
        self._initialized = True
        self._active_mode = self._make_mode(_config.ime.default_mode)
        # Ensure auxiliary text area is visible — without this call the area
        # stays hidden and update_auxiliary_text() has no visible effect.
        self.show_auxiliary_text()
        self.show_preedit_text()

    # ---- Mode management ----

    def _make_mode(self, name: str) -> InputMode:
        cls = ENGINES_BY_MODE.get(name, PinyinMode)
        if cls is PinyinMode:
            return PinyinMode(_lexicon.pinyin, _config)  # type: ignore[union-attr]
        if cls is WubiMode:
            return WubiMode(_lexicon.wubi, _config)  # type: ignore[union-attr]
        if cls is WbpyMode:
            mode = WbpyMode(_lexicon.pinyin, _config)  # type: ignore[union-attr]
            mode.attach_wubi(_lexicon.wubi)  # type: ignore[union-attr]
            return mode
        if cls is GooglePinyinMode:
            return GooglePinyinMode(_lexicon.pinyin, _config)  # type: ignore[union-attr]
        if cls is EmojiMode:
            return EmojiMode(_config)
        return LatinMode(_config)

    def set_mode(self, name: str) -> None:
        self._lazy_init()
        log.info("Switching input mode: %s -> %s", self._active_mode.name, name)
        self._active_mode = self._make_mode(name)
        self._refresh_preedit()
        self._update_chinese_prop()
        self._update_mode_prop_check()

    def _update_mode_prop_check(self) -> None:
        """Mark the current mode's property as CHECKED; all others as UNCHECKED."""
        if not self._initialized:
            return
        try:
            current = self._active_mode.name
        except AttributeError:
            return
        for name, prop in self._mode_props.items():
            state = IBus.PropState.CHECKED if name == current else IBus.PropState.UNCHECKED
            prop.set_state(state)
            self.update_property(prop)

    def cycle_mode(self, *_args: object) -> bool:
        log.debug("cycle_mode handler entered")
        self._lazy_init()
        modes = list(ENGINES_BY_MODE.keys())
        try:
            current = self._active_mode.name
            idx = modes.index(current)
        except (AttributeError, ValueError):
            idx = -1
        next_name = modes[(idx + 1) % len(modes)]
        log.info("cycle_mode: %s -> %s", current, next_name)
        self.set_mode(next_name)
        return True

    def toggle_chinese(self) -> bool:
        log.debug("toggle_chinese handler entered")
        self._lazy_init()
        self._chinese_mode = not self._chinese_mode
        log.info("Chinese mode toggled: %s", self._chinese_mode)
        if not self._chinese_mode:
            self._commit_and_reset()
        self._refresh_preedit()
        self._update_chinese_prop()
        log.debug("toggle_chinese: label=%s", "CN" if self._chinese_mode else "EN")
        return True

    # ---- Shortcut handlers (bound to engine, called with engine arg) ----

    def commit_first(self, *_args: object) -> bool:
        log.debug("commit_first handler entered")
        self._lazy_init()
        if not self._chinese_mode:
            log.debug("commit_first: not chinese mode, pass-through")
            return False
        if not self._active_mode.buffer:
            log.debug("commit_first: empty buffer, pass-through")
            return False
        # Even if there are no visible candidates (preedit only), space
        # should commit the top latent candidate from the active segment.
        buf = self._active_mode.buffer
        result = self._active_mode.commit()
        log.info("commit_first: committed=%r", result)
        log.debug("commit_first: after mode.commit(), buffer=%r, _remaining_pinyin=%r",
                  self._active_mode.buffer,
                  getattr(self._active_mode, '_remaining_pinyin', 'N/A'))
        if result:
            self.commit_text(IBus.Text.new_from_string(result))
            # Learn: space commits the top candidate implicitly.
            # Route through add_user_word so persistence is triggered.
            if _config and _config.dictionary.learn_enabled and _lexicon:
                _lexicon.add_user_word(buf, result, scheme=self._learn_scheme())
        self._active_mode.reset()
        self.hide_preedit_text()
        self.hide_auxiliary_text()
        self.hide_lookup_table()
        return True

    def select_candidate(self, index: int, *_args: object) -> bool:
        log.debug("select_candidate(%d) handler entered", index)
        self._lazy_init()
        if not self._chinese_mode:
            log.debug("select_candidate(%d): not chinese mode, pass-through", index)
            return False
        # Capture buffer before select() clears it.
        buf = self._active_mode.buffer
        result = self._active_mode.select(index)
        log.info("select_candidate(%d): commit=%r handled=%s", index, result.commit, result.handled)
        if result.commit is not None:
            self.commit_text(IBus.Text.new_from_string(result.commit))
            # Learn: boost the selected entry so it ranks higher next time.
            # Route through add_user_word so persistence is triggered.
            if _config and _config.dictionary.learn_enabled and _lexicon and buf:
                _lexicon.add_user_word(buf, result.commit, scheme=self._learn_scheme())
        if result.clear:
            self._active_mode.reset()
        self._refresh_preedit()
        return result.handled

    def page_candidates(self, direction: int, *_args: object) -> bool:
        log.debug("page_candidates(%d) handler entered", direction)
        self._lazy_init()
        if not self._chinese_mode:
            log.debug("page_candidates(%d): not chinese mode, pass-through", direction)
            return False
        # Rime convention: only consume page keys when a candidate menu is
        # actually showing.  With no candidates (preedit only, e.g. user is
        # still typing the first syllable) the -/= key falls through to
        # the mode so it can be converted to fullwidth punctuation.  See
        # rime-prelude/key_bindings.yaml `paging_with_minus_equal`:
        #   when: has_menu, accept: minus, send: Page_Up
        #   when: has_menu, accept: equal, send: Page_Down
        cands = self._active_mode.candidates(_config.ime.max_candidates)  # type: ignore[union-attr]
        if not cands:
            log.debug("page_candidates(%d): no candidates, fall through to "
                      "punctuation handling", direction)
            return False
        self._active_mode.page(direction)
        self._refresh_preedit()
        return True

    def delete_left(self, *_args: object) -> bool:
        log.debug("delete_left handler entered, chinese_mode=%s buffer=%r",
                  self._chinese_mode,
                  self._active_mode.buffer if self._initialized else None)
        self._lazy_init()
        if not self._chinese_mode:
            # English mode: pass BackSpace to the app.
            log.debug("delete_left: english mode, pass-through")
            return False
        if self._active_mode.backspace():
            self._refresh_preedit()
            log.debug("delete_left: buffer=%r", self._active_mode.buffer)
            return True
        # Chinese mode but buffer empty: pass BackSpace to the app.
        log.debug("delete_left: chinese mode but empty buffer, pass-through")
        return False

    def cancel_composition(self, *_args: object) -> bool:
        log.debug("cancel_composition handler entered")
        self._lazy_init()
        if not self._chinese_mode:
            log.debug("cancel_composition: not chinese mode, pass-through")
            return False
        if self._active_mode.buffer:
            self._active_mode.reset()
            self._refresh_preedit()
            log.debug("cancel_composition: buffer cleared")
            return True
        log.debug("cancel_composition: empty buffer, pass-through")
        return False

    # ---- IBus lifecycle hooks ----
    # Every public IBus callback that can be called by the daemon is wrapped
    # in its own try/except so a crash in one hook cannot kill the daemon.
    # In particular, do_enable() and do_property_activate() call user-defined
    # shortcut handlers which could raise; they MUST be isolated.

    def do_focus_in(self) -> None:
        try:
            self._do_focus_in_impl()
        except Exception:
            log.exception("do_focus_in crashed")

    def _do_focus_in_impl(self) -> None:
        log.debug("focus_in: registering properties")
        self._lazy_init()
        prop_list = self._build_prop_list()
        log.debug("focus_in: properties registered")
        self.register_properties(prop_list)
        log.debug("focus_in: done")
        # Mark the current mode as checked in the property list.
        self._update_mode_prop_check()
        _notify_ipc_focus(True)

    def do_focus_out(self) -> None:
        try:
            self._do_focus_out_impl()
        except Exception:
            log.exception("do_focus_out crashed")

    def _do_focus_out_impl(self) -> None:
        log.debug("focus_out")
        _notify_ipc_focus(False)
        self._commit_and_reset()

    def do_reset(self) -> None:
        try:
            self._do_reset_impl()
        except Exception:
            log.exception("do_reset crashed")

    def _do_reset_impl(self) -> None:
        log.debug("reset")
        self._commit_and_reset()

    def do_enable(self) -> None:
        try:
            self._do_enable_impl()
        except Exception:
            log.exception("do_enable crashed")

    def _do_enable_impl(self) -> None:
        log.debug("enable: registering shortcut handlers")
        self._lazy_init()
        # Register all shortcut handlers.  Clearing first makes enable
        # idempotent (can be called multiple times without duplication).
        _shortcuts.reset()  # type: ignore[union-attr]
        self._register_shortcut_handlers()
        log.debug("enable: shortcut handlers registered")
        _notify_ipc_enabled(self)

    def _register_shortcut_handlers(self) -> None:
        """Register every engine shortcut handler with the global ShortcutManager.

        Called from do_enable and whenever shortcut handlers need to be
        rebuilt (e.g. after a config hot-reload).
        """
        # _shortcuts is guaranteed non-None here because this is only called
        # from _do_enable_impl → do_enable, after _lazy_init() which returns
        # early if _shortcuts is None.
        s = _shortcuts
        assert s is not None, "_shortcuts must be set"
        s.register("toggle_en_cn", self.toggle_chinese)
        s.register("commit_first", self.commit_first)
        s.register("delete_left", self.delete_left)
        s.register("cancel", self.cancel_composition)
        s.register("clear_buffer", self.cancel_composition)
        s.register("page_up", lambda *_a: self.page_candidates(-1))
        s.register("page_down", lambda *_a: self.page_candidates(1))
        s.register("cycle_mode", self.cycle_mode)
        for i in range(9):
            s.register(f"candidate_{i + 1}", self._select_n(i))
        # "0" selects the 10th candidate (Rime/FCITX convention).
        s.register("candidate_10", self._select_n(9))
        log.debug("_register_shortcut_handlers: toggle_en_cn, commit_first, "
                  "delete_left, cancel, clear_buffer, page_up, page_down, "
                  "cycle_mode, candidate_1..10 registered")

    def do_disable(self) -> None:
        try:
            self._do_disable_impl()
        except Exception:
            log.exception("do_disable crashed")

    def _do_disable_impl(self) -> None:
        log.debug("disable: committing composition and clearing shortcuts")
        self._commit_and_reset()
        # Remove all shortcut handlers so they don't fire when the engine
        # is inactive.  This also prevents a crash if the engine is destroyed
        # while still active (ibus may call disable before destroy).
        _shortcuts.reset()  # type: ignore[union-attr]
        self._initialized = False
        _notify_ipc_disabled()

    def do_property_activate(
        self, prop_name: str, prop_state: int
    ) -> None:
        log.info("do_property_activate: prop=%s state=%d", prop_name, prop_state)
        try:
            self._do_property_activate_impl(prop_name, prop_state)
        except Exception:
            log.exception("do_property_activate crashed")

    def _do_property_activate_impl(self, prop_name: str, prop_state: int) -> None:
        log.debug("do_property_activate: prop=%s state=%d", prop_name, prop_state)
        # Properties are registered with the "tux-im:<mode>" prefix; strip it
        # so we can match against ENGINES_BY_MODE.
        bare = prop_name.removeprefix("tux-im:")
        if bare in ENGINES_BY_MODE:
            self.set_mode(bare)
            return
        if prop_name == INPUT_MODE_PROP_KEY:
            self.toggle_chinese()
            return

    def _select_n(self, index: int) -> Callable[[object], bool]:
        return lambda *_a: self.select_candidate(index)

    def _learn_scheme(self) -> str:
        """Determine which trie (pinyin/wubi) to learn into.

        ``wubi`` mode always learns into the wubi trie.  All other modes
        (``pinyin``, ``google``, ``wbpy``) learn into the pinyin trie —
        even ``wbpy``, because the visible buffer mirrors the pinyin
        engine and a tone-digit-free buffer would be misrouted by the
        old code-shape heuristic.
        """
        try:
            mode_name = self._active_mode.name
        except AttributeError:
            return "pinyin"
        return "wubi" if mode_name == "wubi" else "pinyin"

    def do_process_key_event(
        self, keyval: int, keycode: int, state: int
    ) -> bool:
        # Filter key-release events up-front. IBus delivers both press and
        # release for every key; only the press should be processed.
        if state & IBus.ModifierType.RELEASE_MASK:
            return False
        log.debug("do_process_key_event: keyval=%d keycode=%d state=0x%x",
                  keyval, keycode, state)
        try:
            return self._handle_key(keyval, state)
        except (KeyboardInterrupt, SystemExit):
            raise
        except Exception:  # pragma: no cover - defensive
            log.exception("Unhandled error processing key %d", keyval)
            self._commit_and_reset()
            # Return True so the key is NOT propagated to the application.
            # An engine that dies silently is far better than one that
            # leaks raw key events into unsuspecting apps.
            return True

    # ---- Key handling ----

    def _handle_key(self, keyval: int, state: int) -> bool:
        self._lazy_init()
        keyname = IBus.keyval_name(keyval) or f"0x{keyval:x}"
        log.debug(
            "HANDLE key=%s state=0x%x chinese=%s buffer=%r",
            keyname, state, self._chinese_mode,
            getattr(self._active_mode, "buffer", "") if self._initialized else "",
        )

        # 1. Shortcuts first — this includes Caps_Lock (toggle_en_cn) which must
        # work regardless of chinese_mode so it CAN toggle that flag.
        consumed = _shortcuts.handle(self, keyval, state)  # type: ignore[union-attr]
        if consumed:
            log.debug("HANDLE branch=shortcut-consumed key=%s -> True", keyname)
            self._refresh_preedit()
            return True
        log.debug("HANDLE branch=shortcut-miss key=%s -> fallthrough", keyname)

        # 2. In Latin mode, let everything else pass through to the app.
        if not self._chinese_mode:
            # CapsLock normalisation: when CapsLock is engaged, X11/IBus
            # reports letter keyvals in upper case ('c' → 'C', keyval 67).
            # Forcing a pass-through here would commit a capital letter
            # even though the user did NOT press Shift — most apps and
            # text fields interpret a bare CapsLock-on 'c' as lower case,
            # so we follow that convention.
            #
            # HOWEVER: if Shift is also held, Shift takes precedence over
            # CapsLock and the keyval arrives as lower-case ('c').  In that
            # case the user IS pressing Shift intentionally and we MUST emit
            # an upper-case letter ('C'), not lower-case.  The standard
            # Windows/macOS/Linux behaviour is: CapsLock alone → lower case;
            # CapsLock + Shift → upper case.
            # Only handle CapsLock normalisation when NO other application
            # modifier is held.  CapsLock LED state (LOCK_MASK) is sticky
            # and stays set across every keypress, so without this guard
            # the branch would swallow Ctrl-V / Alt-Tab / Super-L etc.
            # when CapsLock is on, breaking every app shortcut that
            # happens to involve a letter.
            non_lock_mods = (
                IBus.ModifierType.CONTROL_MASK
                | IBus.ModifierType.MOD1_MASK
                | IBus.ModifierType.MOD4_MASK
                | IBus.ModifierType.SUPER_MASK
                | IBus.ModifierType.HYPER_MASK
            )
            if (
                state & IBus.ModifierType.LOCK_MASK
                and not (state & non_lock_mods)
            ):
                keyname = IBus.keyval_name(keyval)
                if len(keyname) == 1 and keyname.isalpha():
                    # CapsLock alone → lower case; CapsLock + Shift → upper case.
                    if state & IBus.ModifierType.SHIFT_MASK:
                        commit_text = keyname.upper()
                    else:
                        commit_text = keyname.lower()
                    log.debug(
                        "CapsLock latin mode: normalising %r -> %r",
                        keyname, commit_text,
                    )
                    self.commit_text(
                        IBus.Text.new_from_string(commit_text)
                    )
                    log.debug("HANDLE branch=latin-capslock key=%s committed", keyname)
                    return True
            log.debug("HANDLE branch=latin-passthrough key=%s -> False", keyname)
            return False

        # 3. Hand the key to the active input mode — but ONLY for plain
        # keypresses (letters, digits, punctuation). Modifier keys (Ctrl,
        # Alt, Super) belong to the application: Ctrl-C must copy /
        # interrupt, Ctrl-V must paste, Alt-Tab must switch windows.
        # Without this guard, every InputMode swallowed them as if they
        # were bare letters, polluting the pinyin buffer with 'c', 'v',
        # etc., and silently breaking every application shortcut that
        # happened to involve a letter.
        #
        # Shift is INTENTIONALLY NOT in this mask: shifted letters
        # (e.g. Shift+c -> 'C') are legitimate pinyin input, not
        # application shortcuts.
        mod_mask = (
            IBus.ModifierType.CONTROL_MASK
            | IBus.ModifierType.MOD1_MASK
            | IBus.ModifierType.SUPER_MASK
            | IBus.ModifierType.HYPER_MASK
        )
        if state & mod_mask:
            # Modifier-bearing keypress.  Any composition in progress is
            # discarded -- the user is reaching for an app shortcut, not
            # finishing the current Chinese phrase.  This matches what
            # fcitx5 / ibus-pinyin do.
            mods = []
            if state & IBus.ModifierType.CONTROL_MASK:
                mods.append("Ctrl")
            if state & IBus.ModifierType.MOD1_MASK:
                mods.append("Alt")
            if state & IBus.ModifierType.SUPER_MASK:
                mods.append("Super")
            if state & IBus.ModifierType.HYPER_MASK:
                mods.append("Hyper")
            log.debug(
                "HANDLE branch=modifier-passthrough key=%s mods=%s -> False",
                keyname, "+".join(mods),
            )
            if self._active_mode.buffer:
                self._active_mode.reset()
                self._refresh_preedit()
            return False

        # 4. Hand the key to the active input mode.
        result = self._active_mode.feed_key(keyval, state)
        if result is None:
            # Engine-level punctuation fallback.
            #
            # If the active mode returned None (pass-through) but the key is
            # a known punctuation keysym that we have a full_shape mapping
            # for, commit the Chinese punctuation directly.  This guarantees
            # the Rime-style full_shape behaviour even when the active mode
            # itself has no punctuation handling (e.g. bare wubi/wbpy with
            # an empty buffer, or any mode that does not match the
            # punctuation branch).
            key = IBus.keyval_name(keyval)
            if key is not None:
                ascii_ch = _KEYVAL_NAME_TO_ASCII.get(key, "")
                chinese = _ASCII_TO_CHINESE.get(ascii_ch)
                if chinese is not None:
                    log.debug(
                        "HANDLE branch=engine-punct-fallback key=%s "
                        "ascii_ch=%r -> %r",
                        keyname, ascii_ch, chinese,
                    )
                    # First commit any pending composition (mirrors what
                    # PinyinMode/WbpyMode do inside their own branch).
                    if getattr(self._active_mode, "buffer", ""):
                        committed = self._active_mode.commit() or ""
                        if committed:
                            self.commit_text(
                                IBus.Text.new_from_string(committed)
                            )
                        self._active_mode.reset()
                        self.commit_text(IBus.Text.new_from_string(chinese))
                    else:
                        self.commit_text(IBus.Text.new_from_string(chinese))
                    self._refresh_preedit()
                    return True
            log.debug("HANDLE branch=mode-returned-None key=%s -> False", keyname)
            return False

        if result.commit is not None:
            self.commit_text(IBus.Text.new_from_string(result.commit))
        if result.clear:
            self._active_mode.reset()
        self._refresh_preedit()
        log.debug(
            "HANDLE branch=mode-handled key=%s handled=%s commit=%r clear=%s -> %s",
            keyname, result.handled, result.commit, result.clear, result.handled,
        )
        return result.handled

    # ---- Preedit / candidates ----

    def _refresh_preedit(self) -> None:
        if not self._initialized:
            return
        if not self._chinese_mode:
            # English mode: hide every IBus surface so the user sees
            # nothing — input goes straight through to the app.  All
            # three (preedit, auxiliary, lookup table) must be hidden
            # because Chinese mode may have left a lookup table
            # visible from a previous state.
            self.hide_preedit_text()
            self.hide_auxiliary_text()
            self.hide_lookup_table()
            return

        buf = self._active_mode.buffer
        cands = self._active_mode.candidates(_config.ime.max_candidates)  # type: ignore[union-attr]
        mode_name = self._active_mode.name
        log.debug(
            "_refresh_preedit: mode=%s buf=%r cands=%r",
            mode_name, buf, [c.text for c in cands],
        )

        # Auxiliary text: always show what will be committed on space.
        # For sentence-level modes (google, wbpy with google pinyin), this is
        # the full decoded sentence.  For other modes it is the top candidate.
        aux_text = self._active_mode.full_sentence()
        if buf or cands:
            self.update_preedit_text_with_mode(
                IBus.Text.new_from_string(buf),
                self._active_mode.cursor,
                True,
                IBus.PreeditFocusMode.CLEAR,
            )
            self.update_auxiliary_text(
                IBus.Text.new_from_string(aux_text or ""), True,
            )
            if cands:
                self.update_lookup_table(self._build_lookup(cands), True)
            else:
                self.hide_lookup_table()
        else:
            self.hide_preedit_text()
            self.hide_auxiliary_text()
            self.hide_lookup_table()

    # Gray color (0xRRGGBB) for comment annotation — muted but readable.
    _COMMENT_COLOR: int = 0x808080

    def _build_lookup(self, cands: list[Candidate]) -> IBus.LookupTable:
        table = IBus.LookupTable.new(9, 0, True, False)
        # Horizontal (0) by default — controlled by ui.candidate_orientation.
        orient = 0 if _config.ui.candidate_orientation == "horizontal" else 1  # type: ignore[union-attr]
        table.set_orientation(orient)
        log.debug("_build_lookup: input cands=%r, orientation=%d",
                  [(c.text, c.display) for c in cands], orient)
        for c in cands:
            display = c.display
            if c.comment:
                full_text = f"{display}\t{c.comment}"
                text = IBus.Text.new_from_string(full_text)
                attr = IBus.attr_foreground_new(
                    self._COMMENT_COLOR,
                    len(display),
                    len(full_text),
                )
                attr_list = IBus.AttrList.new()
                attr_list.append(attr)
                text.set_attributes(attr_list)
            else:
                text = IBus.Text.new_from_string(display)
            table.append_candidate(text)
        return table

    def _build_prop_list(self) -> IBus.PropList:
        prop_list = IBus.PropList.new()
        log.debug("_build_prop_list: creating props for modes %s, chinese_mode=%s", list(ENGINES_BY_MODE.keys()), self._chinese_mode)
        self._mode_props.clear()
        for name in ENGINES_BY_MODE:
            prop = IBus.Property.new(
                f"tux-im:{name}",
                IBus.PropType.NORMAL,
                IBus.Text.new_from_string(name.capitalize()),
                "",
                IBus.Text.new_from_string(""),
                True,
                True,
                IBus.PropState.UNCHECKED,
            )
            prop_list.append(prop)
            self._mode_props[name] = prop
        label = self._input_mode_label()
        state = IBus.PropState.CHECKED if self._chinese_mode else IBus.PropState.UNCHECKED
        log.debug("_build_prop_list: InputMode prop label=%s state=%s", label, state)
        self._chinese_prop = IBus.Property.new(
            INPUT_MODE_PROP_KEY,
            IBus.PropType.TOGGLE,
            IBus.Text.new_from_string(label),
            "",
            IBus.Text.new_from_string(""),
            True,
            True,
            state,
        )
        # GNOME Shell's indicator shows the symbol text of the InputMode prop
        # in place of the static engine language. See js/ui/status/keyboard.js
        # in gnome-shell: when a registered property has key === "InputMode",
        # the indicator label is taken from its symbol (falling back to label).
        self._chinese_prop.set_symbol(IBus.Text.new_from_string(label))
        prop_list.append(self._chinese_prop)
        log.debug("_build_prop_list: returning prop_list, _chinese_prop=%s", self._chinese_prop)
        return prop_list

    def _update_chinese_prop(self) -> None:
        if not self._initialized or self._chinese_prop is None:
            log.debug("_update_chinese_prop: skipping, not ready")
            return
        label = self._input_mode_label()
        state = IBus.PropState.CHECKED if self._chinese_mode else IBus.PropState.UNCHECKED
        log.debug("_update_chinese_prop: updating, label=%s state=%s", label, state)
        self._chinese_prop.set_state(state)
        self._chinese_prop.set_label(IBus.Text.new_from_string(label))
        self._chinese_prop.set_symbol(IBus.Text.new_from_string(label))
        self.update_property(self._chinese_prop)

    def _input_mode_label(self) -> str:
        """Short label for the InputMode property shown in the IBus indicator.

        GNOME Shell's keyboard.js renders the symbol/label text of the
        InputMode property as the indicator badge. When Chinese mode is on we
        show the active sub-mode abbreviation so the user can tell pinyin /
        wubi / wbpy apart at a glance.
        """
        if not self._chinese_mode:
            return "EN"
        try:
            mode_name = self._active_mode.name
        except AttributeError:
            return "CN"
        return {"pinyin": "拼", "google": "G", "wubi": "五", "wbpy": "混", "emoji": "表"}.get(mode_name, "CN")

    # ---- Commit / reset ----

    def _commit_and_reset(self) -> None:
        if not self._initialized:
            return
        pending = self._active_mode.commit()
        if pending:
            self.commit_text(IBus.Text.new_from_string(pending))
        self._active_mode.reset()
        self.hide_preedit_text()
        self.hide_auxiliary_text()

    def quit(self) -> None:
        from gi.repository import IBus as _IBus

        _IBus.quit()
