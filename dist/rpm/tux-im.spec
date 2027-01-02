%global version 0.1.0
%global release 25

Name:           tux-im
Version:        %{version}
Release:        %{release}%{?dist}
Summary:        IBus input method engine for Pinyin, Wubi, Wbpy, and ASR
License:        GPL-3.0-or-later
URL:            https://github.com/tux-im/tux-im
Source0:        https://files.pythonhosted.org/packages/source/t/t/tux_im-%{version}.tar.gz
BuildArch:      noarch

Requires:       ibus
Requires:       python3-gobject
Requires:       python3-sounddevice
Requires:       python3-httpx
Requires:       python3-tomli-w
# librime-data-wubi and librime-data-luna-pinyin provide the bundled
# Rime dictionary files that the wubi/pinyin modes require at
# runtime.  These package names exist on Debian/Ubuntu but not on
# upstream Fedora.  Marked as Recommends so a `dnf install` works
# without them; users on Fedora who want wubi/pinyin support need
# to install librime + rime-data manually or pull these from a
# third-party repo (e.g. RPM Fusion).
Recommends:     librime-data-wubi
Recommends:     librime-data-luna-pinyin

BuildRequires:  python3-devel
BuildRequires:  python3-pip
BuildRequires:  python3-setuptools
BuildRequires:  python3-wheel

%description
TUX IM is an IBus input method engine focused on Chinese input. It
supports Pinyin, Wubi, Wbpy (mixed Pinyin + Wubi), and ASR (voice
input) modes. Designed for fast startup, type-safe internals, and a
small footprint on modern Linux desktops.

%prep
# PyPI normalizes the project name from tux-im to tux_im in the
# sdist tarball, so the actual file is tux_im-0.1.0.tar.gz but
# extracts to a directory called tux_im-0.1.0.  Do NOT pass
# %{version} to -n: rpm parses -n arguments before macro expansion
# runs, so %{version} would be empty.  Hard-code the directory name.
%autosetup -n tux_im-0.1.0

%build
# Build the wheel into %{_pyproject_wheeldir}; rpm's auto-injection
# after %build picks the wheel up and installs it into the
# buildroot, populating %{_bindir}/{ibus-engine-tux-im,tux-im-setup}
# and %{python3_sitelib}/tux_im/.
ls .
mkdir -p %{_pyproject_wheeldir}
python3 -m pip wheel --no-deps --no-build-isolation \
    --wheel-dir %{_pyproject_wheeldir} .
ls %{_pyproject_wheeldir}

%install
# %pyproject_install takes the wheel from %{_pyproject_wheeldir}
# (built in %build above) and installs it into the buildroot,
# populating %{_bindir}/{ibus-engine-tux-im,tux-im-setup} and
# %{python3_sitelib}/tux_im/.
%pyproject_install

# IBus component + D-Bus service file (mirrors debian/tux-im.install)
install -D -m 0644 setup/com.github.tux-im.TuxIM.xml \
    %{buildroot}%{_datadir}/ibus/component/com.github.tux-im.TuxIM.xml
install -D -m 0644 setup/com.github.tux-im.TuxIM.service \
    %{buildroot}%{_datadir}/dbus-1/services/com.github.tux-im.TuxIM.service
install -D -m 0644 setup/fan.tux.im.desktop \
    %{buildroot}%{_datadir}/applications/fan.tux.im.desktop

# Bundled dictionary data — installed under /usr/share/tux-im
install -d %{buildroot}%{_datadir}/tux-im
install -m 0644 data/*.yaml %{buildroot}%{_datadir}/tux-im/

%files
%doc README.md
%{_bindir}/ibus-engine-tux-im
%{_bindir}/tux-im-setup
%{_libexecdir}/ibus-engine-tux-im
%{python3_sitelib}/tux_im/
%{python3_sitelib}/tux_im-*.dist-info/
%{_datadir}/ibus/component/com.github.tux-im.TuxIM.xml
%{_datadir}/dbus-1/services/com.github.tux-im.TuxIM.service
%{_datadir}/applications/fan.tux.im.desktop
%{_datadir}/tux-im/

%changelog
* Sat Jan 02 2027 TUX IM contributors <tux-im@example.com> - 0.1.0-25
- refactor(ipc)!: public identifiers moved to the reverse-DNS namespace
  fan.tux.*: bus name fan.tux.im, object /fan/tux/im, interface
  fan.tux.im.v1 (was org.tuxdotfan.TuxIm and friends).  Interface shape
  unchanged; tux-asr 1.6.0 probes only fan.tux.im.
- feat(desktop): desktop file renamed to fan.tux.im.desktop with
  StartupWMClass=fan.tux.im; tux-im-setup sets GLib prgname fan.tux.im.
* Thu Dec 31 2026 TUX IM contributors <tux-im@example.com> - 0.1.0-24
- fix(shortcut): '+' now pages the candidate menu instead of committing
  '＋'.  Shift-layer keysyms (plus, underscore, exclam, braceleft, ...)
  could never match because IBus sends both the shifted keysym and
  SHIFT_MASK; ParsedShortcut gains shift_implied so matches() ignores the
  Shift bit the keysym already carries.  Default page_down regains "plus".
  With no candidate menu showing, '+' still emits '＋'.
* Wed Dec 31 2026 TUX IM contributors <tux-im@example.com> - 0.1.0-23
- feat(ipc): session D-Bus service for tux-asr integration (protocol v1).
  New tux_im/ipc/dbusservice.py exports org.tuxdotfan.TuxIm.v1:
  GetStatus() -> a{sv} and CommitText(s) -> b, so recognized speech is
  committed through the IME's own input context.
- test(ipc): 19 tests covering the service state machine and the engine
  hook wiring.
* Tue Sep 22 2026 TUX IM contributors <tux-im@example.com> - 0.1.0-22
- fix(engine): punctuation fallback when active mode returns None.
  Engine commits Chinese fullshape punctuation itself for known
  punctuation keysyms, guaranteeing backslash -> dunhao.
* Wed Sep 22 2026 TUX IM contributors <tux-im@example.com> - 0.1.0-21
- Bump release to 21 so RPM/dpkg version strings match the v0.1.0-21
  git tag.  Previous builds shipped as 0.1.0-17 because nobody bumped
  this file alongside the debian/changelog header.
- Adopt Rime-style full_shape punctuation table (30 ASCII keys map to
  their fullwidth Chinese equivalents, mirroring rime-prelude's
  punctuation.yaml).  Includes Rime-style paging_with_minus_equal
  conditional paging so `-`/`=` only flip pages when a candidate
  menu is visible.

* Sat Aug 29 2026 TUX IM contributors <tux-im@example.com> - 0.1.0-17
- Initial RPM packaging (mirrors Debian package).