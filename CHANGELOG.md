# Changelog

Versions follow the Indigo Plugin Store format (max 8 characters), e.g. `1.00.0`.

## 1.00.2

- The log now says what caused each Focus change, e.g. `Focus changed: Sleep -> Personal (reported by Shortcuts; 22s since the last change)`, or `requested by Indigo: ...; confirmed by Shortcuts` when the plugin asked for it
- Every shortcut the plugin runs is now logged with the reason, e.g. `Running shortcut 'Focus: Personal' (the default Focus, applied because no Focus was active)`
- Warns when Focus changes 4 or more times in 2 minutes, which usually means two shortcuts or automations are fighting over it
- Shortcuts can send an optional `source` field with a report; it is included in the log line
- `CFBundleVersion` is now fixed at `1.0.0` (the Plugin Store needs X.Y.Z); `PluginVersion` carries the version

## 1.00.1

- Added `CFBundleURLTypes` to `Info.plist`, as required by the Indigo Plugin Store. No functional changes

## 1.00.0 - Initial release

First public release of Focus Modes. See [RELEASE_NOTES.md](RELEASE_NOTES.md) for the full feature list.

- Mirrors the active macOS Focus into Indigo, driven by Shortcuts
- Current Focus device, Focus Off device and one on/off device per Focus
- Devices are created automatically as Focus modes are used
- Set a Focus from Indigo; devices only change once macOS confirms
- Default Focus when none is active
- Reads the real Focus on startup, from a menu item, an action, or on a schedule
