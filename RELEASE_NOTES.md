## Focus Modes 1.00.2

**Better logging, to help find what is changing your Focus:**

- Every Focus change in the Indigo log now says what caused it and how long since the previous change, e.g. `Focus changed: Sleep -> Personal (reported by Shortcuts; 22s since the last change)`. Changes the plugin asked for itself say `requested by Indigo: ...; confirmed by Shortcuts`
- Every shortcut the plugin runs is logged with the reason, so you can tell whether the plugin or something else is switching Focus
- A warning is logged when Focus changes 4 or more times in 2 minutes, which usually means two shortcuts or automations are fighting over it
- Shortcuts can add an optional `source` field to their report (e.g. `"source": "Personal shortcut"`); it appears in the log line

Also includes the 1.00.1 fix (`CFBundleURLTypes` in `Info.plist`, required by the Indigo Plugin Store).

Focus Modes mirrors the macOS Focus state into Indigo, and lets Indigo change it, using Shortcuts as the single source of truth. There is no polling of Apple's Focus files and no Full Disk Access requirement.

### Features

- **Current Focus device** with states: `currentFocus`, `currentFocusKey` (lowercase), `previousFocus`, `focusActive`, `lastChanged`, `minutesSinceChange`
- **One relay per Focus** (works with HomeKit-style bridges). Only one is ever on
- **Focus Off device** that is on when no Focus is active; turning it on runs your Focus off shortcut
- **Automatic device creation**: the Current Focus device is created on first start, the Off device when the first Focus device exists, and each Focus device the first time its shortcut reports it turning on. Device names follow a template, e.g. `Focus Mode - {name}`
- **Set a Focus from Indigo** (relay, action or control page). The plugin runs the Focus's shortcut and only updates the devices when macOS reports the change back, so devices show what the Mac is really doing. An error is logged if confirmation never arrives
- **Default Focus**: optionally apply a chosen Focus when none is active, after a configurable delay
- **Reads the real Focus** on startup, via a menu item or action, and optionally every N minutes, using a `Get Current Focus` shortcut
- **Robust to Shortcuts' quirks**: duplicate reports are ignored, a late "off" from a Focus switch can't clear the new Focus, and `Off`/`None` reported as a Focus is treated as Focus off rather than creating a device
- **Local listener** (`127.0.0.1:8765` by default) for the Shortcuts to report to. No token is needed when bound to localhost

### Requirements

- Indigo 2022.1 or later (Server API 3.0, Python 3)
- A Mac running Indigo with Shortcuts and the `shortcuts` command-line tool

### Install

1. Download `FocusModes.indigoPlugin.zip` below and unzip it
2. Double-click `FocusModes.indigoPlugin` to install it in Indigo
3. Follow the shortcut setup in the [README](README.md#shortcut-setup)

### Known limitations

- A Focus ending on its own (or being turned off on another device) is only noticed when something reports it. Shortcuts has no trigger for "no Focus is active", only for each Focus turning off. Use the **Recheck every (minutes)** setting, or add an "Is Turned Off" automation for each Focus that posts `{"event": "off"}`
- Each Focus needs its own shortcut and automation. New ones are not discovered automatically from macOS
