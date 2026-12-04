# Changelog

Versions follow the Indigo Plugin Store format (max 8 characters), e.g. `1.00.0`.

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
