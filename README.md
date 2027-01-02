# TUX IM

[![CI](https://github.com/tux-im/tux-im/actions/workflows/ci.yml/badge.svg)](https://github.com/tux-im/tux-im/actions/workflows/ci.yml)

An IBus input method engine for Linux supporting:

- **Pinyin** — Standard Chinese phonetic input
- **Wubi 86** — Wangma five-stroke input
- **Wbpy** — Automatic mixed Wubi + Pinyin input
- **ASR** — Voice input via cloud API

## Features

- Uses existing RIME dictionaries when available, no need to bundle large data files
- Pluggable ASR provider (OpenAI Whisper API by default)
- Hot-reloadable TOML configuration
- GTK-based settings panel and floating ASR overlay
- Minimal dependencies (Python + GTK + IBus)

## Install

### Debian / Ubuntu (recommended)

Download the latest `.deb` from the
[Releases page](https://github.com/tux-im/tux-im/releases) and install:

```bash
sudo apt install ./tux-im_*_all.deb
ibus restart
```

The `.deb` is built automatically by CI on every tagged release; the
workflow also attaches it as a release asset.

### From source (pip)

```bash
sudo apt install ibus python3-gi python3-ibus-1.0
pip install --user tux-im
ibus restart
```

Then enable "TUX IM" in IBus preferences.

### Building the .deb from source

```bash
sudo apt install debhelper devscripts dh-sequence-python3 \
                 pybuild-plugin-pyproject python3-all
dpkg-buildpackage -us -uc -b
sudo apt install ../tux-im_*_all.deb
```

## Documentation

- [Design](docs/DESIGN.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Configuration](docs/CONFIGURATION.md)
- [Development](docs/DEVELOPMENT.md)

## Integration with tux-asr (D-Bus)

tux-im can commit text on behalf of [tux-asr](https://github.com/tux-dot-fan/tux-asr),
so recognized speech lands in the focused input box directly through the IME
instead of a simulated clipboard paste. The contract is the versioned session
D-Bus interface *tux-asr × tux-im integration protocol v1*
([docs](https://github.com/tux-dot-fan/tux-asr/blob/main/docs/tux-im-protocol-v1.md)).

All public identifiers use the reverse-DNS namespace `fan.tux.*`: tux-im is
`fan.tux.im` (D-Bus name, application ID, `fan.tux.im.desktop`).

| | |
|---|---|
| Bus | session |
| Name | `fan.tux.im` |
| Object | `/fan/tux/im` |
| Interface | `fan.tux.im.v1` |
| Methods | `GetStatus() -> a{sv}`, `CommitText(s) -> b` |

```bash
gdbus call --session --dest fan.tux.im \
  --object-path /fan/tux/im \
  --method fan.tux.im.v1.GetStatus

gdbus call --session --dest fan.tux.im \
  --object-path /fan/tux/im \
  --method fan.tux.im.v1.CommitText "你好"
```

The service is inert unless something calls it, and it never blocks or
restarts the engine: if the bus name is taken, or a call fails, typing carries
on unchanged and tux-asr falls back to its own injection path. `CommitText`
returns `false` (rather than a D-Bus error) whenever the engine is disabled,
unfocused, has no client, or receives an empty string.

`GetStatus` returns `api_version`, `enabled`, `has_focus`, `engine`, and
`capabilities`. Clients must ignore unknown fields and treat a missing or
lower `api_version` as "unavailable".

## License

GPL-3.0-or-later
