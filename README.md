# Focus Modes - Indigo plugin

Mirrors the active macOS **Focus** into [Indigo](https://www.indigodomo.com), and lets Indigo change it.

Shortcuts is the single source of truth. Each Focus has a shortcut that reports to the plugin when it turns on, and the plugin runs those same shortcuts (via the `shortcuts` command) to change Focus from Indigo. Nothing reads Apple's private Focus files, so **no Full Disk Access is needed**.

## What you get

| Device | Type | Purpose |
| --- | --- | --- |
| **Current Focus** | Custom | States: `currentFocus`, `currentFocusKey` (lowercase), `previousFocus`, `focusActive`, `lastChanged`, `minutesSinceChange` |
| **Focus Mode - <name>** | Relay | One per Focus. On when that Focus is active. Only one is ever on |
| **Focus Mode - Off** | Relay | On when no Focus is active. Turning it on runs your Focus off shortcut |

Device names follow a template you can change. Devices are created automatically (see [Settings](#settings)).

## Requirements

- Indigo 2022.1 or later (Server API 3.0, Python 3)
- A Mac running Indigo, with Shortcuts and the `shortcuts` command-line tool

## Install

1. Download `FocusModes.indigoPlugin.zip` from the [latest release](../../releases/latest) and unzip it
2. Double-click `FocusModes.indigoPlugin` to install it
3. Enable it in Indigo. The Current Focus device is created a few seconds after it starts

## Shortcut setup

The plugin listens on `http://127.0.0.1:8765/focus` (change the port in the plugin settings). **Plugins > Focus Modes > Show Shortcut Setup in Log** prints the exact URL and the shortcut names it expects.

### 1. One shortcut per Focus: `Set Focus: <Focus name>`

For a Focus called **Work**, make a shortcut named `Set Focus: Work`:

1. **Get Current Focus**
2. **If** *Name* is *Work* → do **Nothing**. **Otherwise** → **Turn Work On** until Turned Off. (This stops the shortcut and its automation triggering each other)
3. *(Only if the shortcut syncs to other devices)* **If** *Device Name* is *your Mac's name*. Only the Mac running Indigo should report
4. Inside that If, **Get contents of URL**
   - URL: `http://127.0.0.1:8765/focus`
   - Method: **POST**
   - Request Body: **JSON** with two Text fields: `mode` = `Work`, `event` = `on`

Here is the finished shortcut for a Focus called **Personal** (swap in your own Focus name for `mode`, the Focus actions and the shortcut name):

<img src="docs/set-focus-shortcut.png" alt="A basic Set Focus: Personal shortcut" width="420">

Then create an automation: **When Work Is Turned On → run `Set Focus: Work`**. This reports the Focus to Indigo however it was turned on (Control Centre, iPhone, a schedule, Sleep...).

The shortcut name can be changed with the **Shortcut name template** setting, or per device with **Shortcut override**.

### 2. `Get Current Focus`

Lets the plugin read the real Focus (on startup, on a schedule, or on demand).

1. **Get Current Focus**
2. **If** *Focus* has any value → **Stop and Output** the *Name*
3. **Otherwise** → **Stop and Output** the text `None`

### 3. `Set Focus: Off`

One **Set Focus** action that turns Focus off. Used by the Off device and the **Turn Focus Off** action. If a single action doesn't clear whichever Focus is active, use **Get Current Focus** followed by an **If** for each Focus.

### 4. Optional: report Focus ending

Shortcuts has no trigger for "no Focus is active", only for each Focus turning off. To report it immediately, create a shortcut `Focus Ended` that POSTs `{"event": "off"}` and run it from an automation: **When <Focus> Is Turned Off**, one per Focus. Do **not** attach these to your `Set Focus` shortcuts. Without these, use the **Recheck every (minutes)** setting to catch a Focus ending.

## How it behaves

- **Reports from Shortcuts** update the devices straight away. Duplicates are ignored
- **Switching Focus** (Work to Personal) is handled: the new Focus wins, and a late "off" for the old one is ignored
- **Turning a relay on in Indigo** runs that Focus's shortcut. The devices change only when the shortcut's report arrives, so they show what the Mac is really doing. If nothing arrives within the confirmation timeout, an error is logged
- **Focus ends**: after the *End delay* with no replacement, the Current Focus device shows `None` and every relay goes off
- **Default Focus** (optional): applied when no Focus is active. Turning the default's own relay off in Indigo is logged and ignored, since it would re-apply immediately
- **Unknown Focus**: if a shortcut reports a Focus with no device, one is created (if auto-create is on). `Off`, `None`, `Nothing` and `No Focus` are never treated as a Focus; they mean Focus is off

## Settings

| Setting | Default | Notes |
| --- | --- | --- |
| Port / Bind address | `8765` / `127.0.0.1` | Localhost only unless you change it |
| Focus device name | `Focus Mode - {name}` | `{name}` is the Focus name. Used when the plugin creates a device |
| Current Focus device name | `Focus Mode` | |
| Unknown Focus | on | Auto-create a device when an unknown Focus is reported |
| Core devices | on | Auto-create the Current Focus device, and the Off device once the first Focus device exists |
| Shortcut name template | `Set Focus: {name}` | |
| Get current Focus shortcut | `Get Current Focus` | |
| Recheck every (minutes) | `0` | 0 = only at startup |
| Startup | on | Check the current Focus when the plugin starts |
| Focus off shortcut | `Set Focus: Off` | |
| Confirmation timeout | 10 s | Wait for macOS to report a requested change |
| End delay | 5 s | How long a Focus must stay off before `None` is recorded |
| Switch window | 3 s | An "off" with no Focus name this soon after an "on" is ignored |
| Default Focus | off | Applied when no Focus is active |
| Debug | off | |

## Menu items and actions

**Plugins > Focus Modes**
- **Create Current Focus and Off Devices**: re-creates either if missing
- **Check Current Focus Now**
- **Show Shortcut Setup in Log**
- **Check Shortcuts Exist**

**Actions**: *Set Focus*, *Turn Focus Off*, *Apply Default Focus*, *Check Current Focus*.

## HTTP interface

| Request | Body | Effect |
| --- | --- | --- |
| `POST /focus` | `{"mode": "Work", "event": "on"}` | Work is now the active Focus. An optional `"source": "..."` field is added to the log line |
| `POST /focus` | `{"event": "off"}` | A Focus has ended (after the end delay, none is active) |
| `POST /focus` | `{"mode": "Work", "event": "off"}` | Work ended. Ignored if Work isn't the current Focus |
| `GET /status` | | Current state as JSON |
| `GET /focus?mode=Work&event=on` | | Same as POST, handy for testing with `curl` |

## Troubleshooting

| Log message | Meaning |
| --- | --- |
| `Could not listen on ...` | The port is in use. Change it in the plugin settings |
| `Asked macOS to turn on 'X' but never heard back` | The shortcut didn't run, or its POST step didn't. Check the shortcut name, and the Device Name check |
| `No Focus Mode device exists for 'X'` | Auto-create is off. Turn it on, or add the device by hand |
| `Shortcut '...' not found` | Run **Check Shortcuts Exist** and fix the name or the setting |
| `Could not read the current Focus` | The `Get Current Focus` shortcut failed. Run it from the Shortcuts app to see why |

Each Focus change is logged with what caused it, and every shortcut the plugin runs is logged with the reason. If Focus keeps switching back and forth, read those lines: `reported by Shortcuts` means a shortcut or automation changed it (the plugin only reports it), while `requested by Indigo` means the plugin asked for it. The plugin also warns when Focus changes 4 or more times in 2 minutes.

Turn on **Debug** in the plugin settings for a full trace of every report and request.

## License

MIT. See [LICENSE](LICENSE).
