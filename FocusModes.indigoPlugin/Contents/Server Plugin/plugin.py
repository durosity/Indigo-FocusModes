#! /usr/bin/env python
# -*- coding: utf-8 -*-
####################
# Focus Modes - Indigo plugin
#
# Mirrors the macOS Focus state into Indigo devices. Shortcuts is the single
# source of truth: each Focus shortcut POSTs to this plugin's local listener,
# and the plugin runs shortcuts (via the `shortcuts` CLI) to change Focus.
#
# Devices
#   Current Focus (custom)  - currentFocus, currentFocusKey, previousFocus,
#                             focusActive, lastChanged, minutesSinceChange
#   Focus Mode (relay)      - one per Focus; only one is ever on
####################

import json
import logging
import os
import subprocess
import tempfile
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

try:
    import indigo
except ImportError:
    pass

DEFAULT_PORT = 8765
DEFAULT_TEMPLATE = "Set Focus: {name}"
DEFAULT_OFF_SHORTCUT = "Set Focus: Off"
DEFAULT_GET_SHORTCUT = "Get Current Focus"
NONE_WORDS = {"", "none", "off", "nothing", "no focus", "null"}
TIME_FMT = "%Y-%m-%d %H:%M:%S"
SHORTCUTS_BIN = "/usr/bin/shortcuts"
DEFAULT_DEVICE_NAME = "Focus Mode - {name}"
DEFAULT_MAIN_NAME = "Focus Mode"


class FocusRequestHandler(BaseHTTPRequestHandler):
    server_version = "IndigoFocusModes/1.00.2"

    def log_message(self, fmt, *args):
        self.server.plugin.logger.debug(f"HTTP {self.address_string()}: {fmt % args}")

    def _reply(self, code, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle_focus(self, data):
        plugin = self.server.plugin
        try:
            src = str(data.get("source") or "").strip()
            result = plugin.handle_event(
                data.get("mode"), data.get("event"), f"reported by Shortcuts ({src})" if src else None
            )
        except Exception as exc:
            plugin.logger.exception("Error handling Focus event")
            self._reply(500, {"ok": False, "error": str(exc)})
            return
        self._reply(200 if result.get("ok") else 400, result)

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/")
        query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        if path == "/status":
            self._reply(200, self.server.plugin.status())
        elif path == "/focus":
            # Convenient for testing from a browser or curl
            self._handle_focus(query)
        else:
            self._reply(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        parsed = urlparse(self.path)
        if parsed.path.rstrip("/") != "/focus":
            self._reply(404, {"ok": False, "error": "not found"})
            return
        data = {}
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length).decode("utf-8") if length else ""
            if raw.strip():
                if raw.lstrip().startswith("{"):
                    body = json.loads(raw)
                    if isinstance(body, dict):
                        data = body
                else:
                    data = {k: v[0] for k, v in parse_qs(raw).items()}
        except (ValueError, UnicodeDecodeError) as exc:
            self._reply(400, {"ok": False, "error": f"bad request body: {exc}"})
            return
        for k, v in parse_qs(parsed.query).items():
            data.setdefault(k, v[0])
        self._handle_focus(data)


class Plugin(indigo.PluginBase):

    def __init__(self, pluginId, pluginDisplayName, pluginVersion, pluginPrefs, **kwargs):
        super().__init__(pluginId, pluginDisplayName, pluginVersion, pluginPrefs, **kwargs)
        self.lock = threading.RLock()
        self.httpd = None
        self.http_thread = None

        self.current_key = None
        self.current_name = None
        self.last_change = None

        self.end_timer = None
        self.end_gen = 0
        self.confirm_timer = None
        self.confirm_gen = 0
        self.pending_key = None
        self.last_on_time = 0.0
        self.unknown_warned = set()
        self.pending_reason = None
        self.change_times = []
        self.last_flap_warning = None
        self.create_lock = threading.Lock()
        self.sync_lock = threading.Lock()
        self.last_sync = time.monotonic()
        self.sync_warned = False

        self._set_log_level()

    # ------------------------------------------------------------------ helpers

    def _set_log_level(self):
        level = logging.DEBUG if self._bool_pref("showDebugInfo") else logging.INFO
        self.indigo_log_handler.setLevel(level)

    def _bool_pref(self, name, default=False):
        value = self.pluginPrefs.get(name, default)
        return value is True or str(value).lower() == "true"

    def _float_pref(self, name, default):
        try:
            return max(0.0, float(self.pluginPrefs.get(name, default)))
        except (TypeError, ValueError):
            return float(default)

    @staticmethod
    def _key(name):
        return str(name or "").strip().casefold()

    def _main_device(self):
        for dev in indigo.devices.iter("self.focusMain"):
            return dev
        return None

    def _mode_key(self, dev):
        return self._key(dev.pluginProps.get("focusName"))

    def _canonical_name(self, name, key):
        for dev in indigo.devices.iter("self.focusMode"):
            if self._mode_key(dev) == key:
                return str(dev.pluginProps.get("focusName")).strip()
        return name

    def _shortcut_for(self, dev):
        custom = str(dev.pluginProps.get("shortcutName") or "").strip()
        if custom:
            return custom
        template = str(self.pluginPrefs.get("shortcutTemplate") or DEFAULT_TEMPLATE)
        return template.replace("{name}", str(dev.pluginProps.get("focusName", "")).strip())

    def _device_name_for(self, focus_name):
        template = str(self.pluginPrefs.get("deviceNameTemplate") or DEFAULT_DEVICE_NAME)
        return template.replace("{name}", focus_name)

    def _main_device_name(self):
        return str(self.pluginPrefs.get("mainDeviceName") or DEFAULT_MAIN_NAME).strip()

    def _has_mode_device(self, key):
        return any(self._mode_key(d) == key for d in indigo.devices.iter("self.focusMode"))

    def _ensure_device(self, name, key):
        """Auto-create a Focus Mode device for an unknown Focus, if enabled.

        Runs outside self.lock: device creation starts the device, which takes the lock.
        """
        if not self._bool_pref("autoCreate", True):
            return
        created = False
        with self.create_lock:
            if self._has_mode_device(key):
                return
            base = self._device_name_for(name)
            candidate, n = base, 1
            while candidate in indigo.devices:
                n += 1
                candidate = f"{base} ({n})"
            if self._create_device(candidate, "focusMode", {"focusName": name, "shortcutName": ""}):
                self.logger.info(
                    f"New Focus '{name}' detected; created device '{candidate}'. "
                    f"Shortcut name for Indigo to use: '{self._shortcut_for(indigo.devices[candidate])}'"
                )
                created = True
        if created:
            self._maybe_create_off()

    def _maybe_create_off(self):
        """Create the Focus Off device once, when the first Focus Mode device exists."""
        if not self._bool_pref("autoCreateBase", True) or self._bool_pref("offDeviceCreated"):
            return
        with self.create_lock:
            if any(True for _ in indigo.devices.iter("self.focusOff")):
                self.pluginPrefs["offDeviceCreated"] = True
                return
            if not any(True for _ in indigo.devices.iter("self.focusMode")):
                return
            if self._create_device(self._device_name_for("Off"), "focusOff", {}):
                self.pluginPrefs["offDeviceCreated"] = True
                self.logger.info("Created the Focus Off device")

    def _delayed_base_setup(self):
        time.sleep(3)
        if not self._bool_pref("autoCreateBase", True):
            return
        with self.create_lock:
            if self._main_device() is None:
                if self._create_device(self._main_device_name(), "focusMain", {}):
                    self.logger.info("Created the Current Focus device")
        self._maybe_create_off()

    def _off_shortcut(self):
        return str(self.pluginPrefs.get("offShortcut") or DEFAULT_OFF_SHORTCUT).strip()

    def _default_device(self):
        if not self._bool_pref("useDefault"):
            return None
        try:
            dev = indigo.devices[int(self.pluginPrefs.get("defaultDevice"))]
        except (TypeError, ValueError, KeyError):
            return None
        if dev.pluginId != self.pluginId or dev.deviceTypeId != "focusMode":
            return None
        return dev

    def focusDeviceList(self, filter="", valuesDict=None, typeId="", targetId=0):
        return [(str(d.id), d.name) for d in indigo.devices.iter("self.focusMode")]

    # ---------------------------------------------------------------- lifecycle

    def startup(self):
        self.logger.debug("startup")
        self._restore_state()
        self._start_server()
        threading.Thread(target=self._delayed_shortcut_check, name="FocusShortcutCheck", daemon=True).start()
        threading.Thread(target=self._delayed_base_setup, name="FocusBaseSetup", daemon=True).start()
        threading.Thread(target=self._delayed_startup_sync, name="FocusStartupSync", daemon=True).start()

    def shutdown(self):
        self.logger.debug("shutdown")
        self._cancel_end_timer()
        self._clear_pending()
        self._stop_server()

    def runConcurrentThread(self):
        try:
            while True:
                self._update_minutes_since()
                self._maybe_periodic_sync()
                self.sleep(15)
        except self.StopThread:
            pass

    def deviceStartComm(self, dev):
        dev.stateListOrDisplayStateIdChanged()
        with self.lock:
            if dev.deviceTypeId == "focusMain":
                if not dev.states.get("currentFocus"):
                    self._apply_state(None, True)
            elif dev.deviceTypeId == "focusMode":
                want = self.current_key is not None and self._mode_key(dev) == self.current_key
                if dev.onState != want:
                    dev.updateStateOnServer("onOffState", want)
                if self._bool_pref("autoCreateBase", True) and not self._bool_pref("offDeviceCreated"):
                    threading.Thread(target=self._maybe_create_off, name="FocusOffSetup", daemon=True).start()
            elif dev.deviceTypeId == "focusOff":
                want = self.current_key is None
                if dev.onState != want:
                    dev.updateStateOnServer("onOffState", want)

    def deviceStopComm(self, dev):
        pass

    def _restore_state(self):
        main = self._main_device()
        if main is None:
            return
        key = main.states.get("currentFocusKey") or None
        if not key or key in NONE_WORDS:
            return
        with self.lock:
            self.current_key = key
            name = main.states.get("currentFocus")
            self.current_name = name if name and name != "None" else key
            try:
                self.last_change = datetime.strptime(main.states.get("lastChanged", ""), TIME_FMT)
            except ValueError:
                self.last_change = None
        self.logger.debug(f"Restored Focus state: {self.current_name}")

    # ------------------------------------------------------------ HTTP listener

    def _start_server(self):
        host = str(self.pluginPrefs.get("bindAddress") or "127.0.0.1").strip()
        try:
            port = int(self.pluginPrefs.get("port", DEFAULT_PORT))
        except (TypeError, ValueError):
            port = DEFAULT_PORT
        try:
            self.httpd = ThreadingHTTPServer((host, port), FocusRequestHandler)
        except OSError as exc:
            self.httpd = None
            self.logger.error(f"Could not listen on {host}:{port}: {exc}")
            return
        self.httpd.daemon_threads = True
        self.httpd.plugin = self
        self.http_thread = threading.Thread(target=self.httpd.serve_forever, name="FocusHTTP", daemon=True)
        self.http_thread.start()
        self.logger.info(f"Listening for Shortcuts on http://{host}:{port}/focus")

    def _stop_server(self):
        if self.httpd is not None:
            try:
                self.httpd.shutdown()
                self.httpd.server_close()
            except Exception as exc:
                self.logger.debug(f"Error stopping listener: {exc}")
            self.httpd = None

    def _restart_server(self):
        self._stop_server()
        self._start_server()

    # ------------------------------------------------------------- core logic

    def status(self):
        with self.lock:
            return {
                "ok": True,
                "current": self.current_name,
                "key": self.current_key,
                "pending": self.pending_key,
                "lastChanged": self.last_change.strftime(TIME_FMT) if self.last_change else None,
            }

    def handle_event(self, mode, event, source=None):
        """Called by the HTTP listener for each report from Shortcuts. `source` says where it came from."""
        event = str(event or "on").strip().lower()
        name = str(mode or "").strip()
        key = self._key(name)
        self.logger.debug(f"Event received: event={event!r} mode={name!r}")

        if event == "on" and key and key not in NONE_WORDS and not self._has_mode_device(key):
            self._ensure_device(name, key)

        with self.lock:
            if event == "on":
                if not key:
                    return {"ok": False, "error": "'mode' is required for an 'on' event"}
                if key in NONE_WORDS:
                    # "Off"/"None" is not a Focus: it means Focus was turned off, so end it now
                    self.last_on_time = time.monotonic()
                    self._cancel_end_timer()
                    gen = self.end_gen
                    was_active = self.current_key is not None
                    self.logger.debug(f"'{name}' reported as a Focus; treating it as Focus off")
                    if was_active:
                        self._on_end_timer(gen, f"{source or 'reported by Shortcuts'}: '{name}' means Focus off", waited=False)
                    return {"ok": True, "changed": was_active, "current": None}
                self._cancel_end_timer()
                self.last_on_time = time.monotonic()
                requested_by = self.pending_reason if self.pending_key == key else None
                if self.pending_key == key:
                    self._clear_pending()
                if key == self.current_key:
                    self.logger.debug(f"Duplicate 'on' for {name}; ignored")
                    return {"ok": True, "changed": False, "current": self.current_name}
                canonical = self._canonical_name(name, key)
                if canonical == name and not any(self._mode_key(d) == key for d in indigo.devices.iter("self.focusMode")):
                    if key not in self.unknown_warned:
                        self.unknown_warned.add(key)
                        self.logger.warning(f"No Focus Mode device exists for '{name}'. The Current Focus device will show it, but no on/off device will turn on. Create one, or enable automatic creation in the plugin settings.")
                previous = self.current_name
                detail = self._origin(requested_by, source) + self._since_last_change()
                self._set_current(canonical, key)
                self.logger.info(f"Focus changed: {previous or 'None'} -> {canonical} ({detail})")
                return {"ok": True, "changed": True, "current": canonical}

            if event == "off":
                if self.current_key is None:
                    return {"ok": True, "changed": False, "current": None}
                if key and key != self.current_key:
                    self.logger.debug(f"Late 'off' for {name} ignored; current is {self.current_name}")
                    return {"ok": True, "changed": False, "current": self.current_name}
                if not key and (time.monotonic() - self.last_on_time) < self._float_pref("switchWindow", 3.0):
                    self.logger.debug("'off' arrived right after an 'on'; treated as the old Focus ending")
                    return {"ok": True, "changed": False, "current": self.current_name}
                self._start_end_timer(source or "reported by Shortcuts")
                return {"ok": True, "changed": False, "current": self.current_name, "ending": True}

        return {"ok": False, "error": f"unknown event '{event}' (use 'on' or 'off')"}

    @staticmethod
    def _fmt_elapsed(seconds):
        seconds = int(max(0, seconds))
        if seconds < 60:
            return f"{seconds}s"
        if seconds < 3600:
            return f"{seconds // 60}m {seconds % 60}s"
        return f"{seconds // 3600}h {(seconds % 3600) // 60}m"

    def _since_last_change(self):
        if self.last_change is None:
            return ""
        return f"; {self._fmt_elapsed((datetime.now() - self.last_change).total_seconds())} since the last change"

    @staticmethod
    def _origin(requested_by, source):
        if requested_by:
            return f"requested by Indigo: {requested_by}; confirmed by Shortcuts"
        return source or "reported by Shortcuts"

    def _note_change(self):
        """Warn if Focus keeps changing, which usually means two things are fighting over it."""
        now = time.monotonic()
        self.change_times = [t for t in self.change_times if now - t < 120] + [now]
        if len(self.change_times) >= 4 and (self.last_flap_warning is None or now - self.last_flap_warning > 300):
            self.last_flap_warning = now
            self.logger.warning(
                f"Focus has changed {len(self.change_times)} times in the last 2 minutes. A shortcut, automation or "
                f"Indigo action may be switching it back and forth. Check the lines above for what triggered each change"
            )

    def _set_current(self, name, key):
        previous = self.current_name
        changed = key != self.current_key
        self.current_key = key
        self.current_name = name
        if changed:
            self.last_change = datetime.now()
            self._note_change()
        self._apply_state(previous, changed)
        return changed

    def _apply_state(self, previous_name, changed):
        stamp = (self.last_change or datetime.now()).strftime(TIME_FMT)
        main = self._main_device()
        if main is not None:
            states = [
                {"key": "currentFocus", "value": self.current_name or "None"},
                {"key": "currentFocusKey", "value": self.current_key or ""},
                {"key": "focusActive", "value": self.current_key is not None},
            ]
            if changed:
                states += [
                    {"key": "previousFocus", "value": previous_name or "None"},
                    {"key": "lastChanged", "value": stamp},
                    {"key": "minutesSinceChange", "value": 0},
                ]
            main.updateStatesOnServer(states)
        for dev in indigo.devices.iter("self.focusMode"):
            want = self.current_key is not None and self._mode_key(dev) == self.current_key
            if dev.onState != want:
                dev.updateStateOnServer("onOffState", want)
        for dev in indigo.devices.iter("self.focusOff"):
            want = self.current_key is None
            if dev.onState != want:
                dev.updateStateOnServer("onOffState", want)

    def _update_minutes_since(self):
        with self.lock:
            main = self._main_device()
            if main is None or self.last_change is None:
                return
            minutes = int((datetime.now() - self.last_change).total_seconds() // 60)
            if main.states.get("minutesSinceChange") != minutes:
                main.updateStateOnServer("minutesSinceChange", minutes)

    # ------------------------------------------------------- end-of-Focus timer

    def _cancel_end_timer(self):
        self.end_gen += 1
        if self.end_timer is not None:
            self.end_timer.cancel()
            self.end_timer = None

    def _start_end_timer(self, reason="reported by Shortcuts"):
        self._cancel_end_timer()
        gen = self.end_gen
        delay = self._float_pref("endDelay", 5.0)
        self.end_timer = threading.Timer(delay, self._on_end_timer, args=(gen, reason))
        self.end_timer.daemon = True
        self.end_timer.start()
        self.logger.debug(f"Focus appears to have ended ({reason}); waiting {delay:g}s for a replacement")

    def _on_end_timer(self, gen, reason="reported by Shortcuts", waited=True):
        with self.lock:
            if gen != self.end_gen:
                return
            self.end_timer = None
            if self.current_key is None:
                return
            previous = self.current_name
            detail = reason
            if waited:
                detail += f"; no replacement within {self._float_pref('endDelay', 5.0):g}s"
            detail += self._since_last_change()
            self._set_current(None, None)
            self.logger.info(f"Focus ended: {previous} -> None ({detail})")
            default = self._default_device()
        if default is not None:
            self.logger.info(f"No Focus active; applying default '{default.pluginProps.get('focusName')}'")
            self._request_focus(default, "the default Focus, applied because no Focus was active")

    # ------------------------------------------- requesting changes from Indigo

    def _clear_pending(self):
        self.pending_key = None
        self.pending_reason = None
        self.confirm_gen += 1
        if self.confirm_timer is not None:
            self.confirm_timer.cancel()
            self.confirm_timer = None

    def _request_focus(self, dev, reason):
        name = str(dev.pluginProps.get("focusName", "")).strip()
        key = self._key(name)
        if not key:
            self.logger.error(f"'{dev.name}' has no Focus name configured")
            return
        with self.lock:
            if key == self.current_key:
                self.logger.debug(f"{name} is already the current Focus")
                return
            self._clear_pending()
            self.pending_key = key
            self.pending_reason = reason
            gen = self.confirm_gen
            timeout = self._float_pref("confirmTimeout", 10.0)
            self.confirm_timer = threading.Timer(timeout, self._on_confirm_timeout, args=(gen, name))
            self.confirm_timer.daemon = True
            self.confirm_timer.start()
        self._run_shortcut_async(self._shortcut_for(dev), reason)

    def _on_confirm_timeout(self, gen, name):
        with self.lock:
            if gen != self.confirm_gen or self.pending_key is None:
                return
            self.pending_key = None
            self.confirm_timer = None
        self.logger.error(
            f"Asked macOS to turn on '{name}' but never heard back. Check the shortcut exists and that its "
            f"Indigo POST step is running (it only posts when the Mac is named Aardmay)."
        )

    def _request_off(self, dev):
        key = self._mode_key(dev)
        with self.lock:
            if key != self.current_key:
                self.logger.debug(f"{dev.name} is already off")
                return
            default = self._default_device()
            if default is not None and default.id == dev.id:
                self.logger.warning(
                    f"'{dev.name}' is the default Focus, so turning it off would just re-apply it. "
                    f"Turn on a different Focus instead, or disable the default in the plugin settings."
                )
                return
        self._run_shortcut_async(self._off_shortcut(), f"'{dev.name}' turned off in Indigo")

    def _run_shortcut_async(self, shortcut, reason=""):
        self.logger.info(f"Running shortcut '{shortcut}'" + (f" ({reason})" if reason else ""))
        threading.Thread(target=self._run_shortcut, args=(shortcut,), name="FocusShortcut", daemon=True).start()

    def _run_shortcut(self, shortcut):
        self.logger.debug(f"Running shortcut '{shortcut}'")
        try:
            result = subprocess.run([SHORTCUTS_BIN, "run", shortcut], capture_output=True, encoding="utf-8", errors="replace", timeout=60)
        except FileNotFoundError:
            self.logger.error(f"{SHORTCUTS_BIN} not found")
            return
        except subprocess.TimeoutExpired:
            self.logger.error(f"Shortcut '{shortcut}' did not finish within 60 seconds")
            return
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip() or f"exit code {result.returncode}"
            self.logger.error(f"Shortcut '{shortcut}' failed: {detail}")

    # ------------------------------------------------- Indigo device / actions

    def _control_off_device(self, act, dev):
        if act == indigo.kDeviceAction.RequestStatus:
            self.logger.info(f"{dev.name} is {'on' if dev.onState else 'off'}")
            return
        turn_on = act == indigo.kDeviceAction.TurnOn or (act == indigo.kDeviceAction.Toggle and not dev.onState)
        if turn_on:
            if dev.onState:
                self.logger.debug("No Focus is active already")
            else:
                self._run_shortcut_async(self._off_shortcut(), f"'{dev.name}' turned on in Indigo")
            return
        # Turning "Off" off means turning a Focus on; only meaningful with a default
        default = self._default_device()
        if default is not None:
            self._request_focus(default, f"'{dev.name}' turned off in Indigo, so the default Focus was requested")
        else:
            self.logger.info(f"'{dev.name}' can't be turned off directly; turn on a Focus instead")

    def actionControlDevice(self, action, dev):
        act = action.deviceAction
        if dev.deviceTypeId == "focusOff":
            self._control_off_device(act, dev)
            return
        if dev.deviceTypeId != "focusMode":
            return
        if act == indigo.kDeviceAction.TurnOn:
            self._request_focus(dev, f"'{dev.name}' turned on in Indigo")
        elif act == indigo.kDeviceAction.TurnOff:
            self._request_off(dev)
        elif act == indigo.kDeviceAction.Toggle:
            if dev.onState:
                self._request_off(dev)
            else:
                self._request_focus(dev, f"'{dev.name}' turned on in Indigo")
        elif act == indigo.kDeviceAction.RequestStatus:
            self.logger.info(f"{dev.name} is {'on' if dev.onState else 'off'}")

    def setFocusAction(self, action, dev):
        self._request_focus(dev, f"action 'Set Focus' for '{dev.name}'")

    def focusOffAction(self, action):
        self._run_shortcut_async(self._off_shortcut(), "action 'Turn Focus Off'")

    def applyDefaultAction(self, action):
        default = self._default_device()
        if default is None:
            self.logger.warning("No default Focus is configured in the plugin settings")
            return
        self._request_focus(default, "action 'Apply Default Focus'")

    # ------------------------------------------------------------- validation

    def validateDeviceConfigUi(self, valuesDict, typeId, devId):
        errors = indigo.Dict()
        if typeId == "focusMode":
            name = str(valuesDict.get("focusName", "")).strip()
            if not name:
                errors["focusName"] = "Enter the Focus name exactly as macOS shows it"
            else:
                for other in indigo.devices.iter("self.focusMode"):
                    if other.id != devId and self._mode_key(other) == self._key(name):
                        errors["focusName"] = f"'{other.name}' already uses this Focus"
        elif typeId == "focusOff":
            for other in indigo.devices.iter("self.focusOff"):
                if other.id != devId:
                    errors["showAlertText"] = f"Only one Focus Off device is allowed ('{other.name}' already exists)"
        elif typeId == "focusMain":
            for other in indigo.devices.iter("self.focusMain"):
                if other.id != devId:
                    errors["showAlertText"] = f"Only one Current Focus device is allowed ('{other.name}' already exists)"
        if len(errors) > 0:
            return False, valuesDict, errors
        return True, valuesDict

    def validatePrefsConfigUi(self, valuesDict):
        errors = indigo.Dict()
        try:
            port = int(valuesDict.get("port", ""))
            if not 1024 <= port <= 65535:
                raise ValueError
        except ValueError:
            errors["port"] = "Enter a port between 1024 and 65535"
        for field in ("confirmTimeout", "endDelay", "switchWindow"):
            try:
                if float(valuesDict.get(field, "")) < 0:
                    raise ValueError
            except ValueError:
                errors[field] = "Enter a number of seconds (0 or more)"
        if "{name}" not in str(valuesDict.get("shortcutTemplate", "")):
            errors["shortcutTemplate"] = "The template must contain {name}"
        if "{name}" not in str(valuesDict.get("deviceNameTemplate", "")):
            errors["deviceNameTemplate"] = "The template must contain {name}"
        if not str(valuesDict.get("mainDeviceName", "")).strip():
            errors["mainDeviceName"] = "Enter a name for the Current Focus device"
        try:
            if int(valuesDict.get("recheckMinutes", "0") or 0) < 0:
                raise ValueError
        except ValueError:
            errors["recheckMinutes"] = "Enter a whole number of minutes (0 to turn off)"
        if not str(valuesDict.get("getFocusShortcut", "")).strip():
            errors["getFocusShortcut"] = "Enter the name of the shortcut that returns the current Focus"
        if not str(valuesDict.get("offShortcut", "")).strip():
            errors["offShortcut"] = "Enter the name of the shortcut that turns Focus off"
        if str(valuesDict.get("useDefault", "")).lower() == "true" and not valuesDict.get("defaultDevice"):
            errors["defaultDevice"] = "Choose which Focus to use as the default"
        if len(errors) > 0:
            return False, valuesDict, errors
        return True, valuesDict

    def closedPrefsConfigUi(self, valuesDict, userCancelled):
        if userCancelled:
            return
        self._set_log_level()
        self._restart_server()

    # ------------------------------------------------------------ menu items

    def _create_device(self, name, type_id, props):
        try:
            indigo.device.create(
                protocol=indigo.kProtocol.Plugin,
                name=name,
                description="Created by Focus Modes",
                pluginId=self.pluginId,
                deviceTypeId=type_id,
                props=props,
            )
            return True
        except Exception as exc:
            self.logger.error(f"Could not create '{name}': {exc}")
            return False

    def createDefaultDevices(self):
        """Menu item: (re)create the Current Focus and Off devices if they are missing."""
        made = []
        with self.create_lock:
            if self._main_device() is None and self._create_device(self._main_device_name(), "focusMain", {}):
                made.append("Current Focus")
            if not any(True for _ in indigo.devices.iter("self.focusOff")):
                if self._create_device(self._device_name_for("Off"), "focusOff", {}):
                    made.append("Off")
                    self.pluginPrefs["offDeviceCreated"] = True
        if made:
            self.logger.info(f"Created: {', '.join(made)}")
        else:
            self.logger.info("The Current Focus and Off devices already exist")

    # ------------------------------------------------- reading Focus from macOS

    def _get_shortcut(self):
        return str(self.pluginPrefs.get("getFocusShortcut") or DEFAULT_GET_SHORTCUT).strip()

    def _read_current_focus(self):
        """Run the Get Current Focus shortcut. Returns its text output ("" if none), or None on failure."""
        shortcut = self._get_shortcut()
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "focus.txt")
            try:
                result = subprocess.run(
                    [SHORTCUTS_BIN, "run", shortcut, "-o", out, "--output-type", "public.plain-text"],
                    capture_output=True, encoding="utf-8", errors="replace", timeout=30,
                )
            except FileNotFoundError:
                self.logger.error(f"{SHORTCUTS_BIN} not found")
                return None
            except subprocess.TimeoutExpired:
                self._warn_sync(f"Shortcut '{shortcut}' did not finish within 30 seconds")
                return None
            if result.returncode != 0:
                detail = (result.stderr or result.stdout or "").strip() or f"exit code {result.returncode}"
                self._warn_sync(f"Could not read the current Focus; shortcut '{shortcut}' failed: {detail}")
                return None
            text = ""
            if os.path.exists(out):
                with open(out, encoding="utf-8", errors="replace") as fh:
                    text = fh.read()
            if not text.strip():
                text = result.stdout or ""
        self.sync_warned = False
        return text.strip()

    def _warn_sync(self, message):
        # Warn once, then stay quiet until a read succeeds, so a broken shortcut can't flood the log
        if self.sync_warned:
            self.logger.debug(message)
        else:
            self.sync_warned = True
            self.logger.warning(message)

    def sync_current_focus(self, reason):
        if not self.sync_lock.acquire(blocking=False):
            self.logger.debug(f"Focus check already running; skipping ({reason})")
            return
        try:
            self.last_sync = time.monotonic()
            self._sync_current_focus(reason)
        finally:
            self.sync_lock.release()

    def _maybe_periodic_sync(self):
        minutes = self._float_pref("recheckMinutes", 0.0)
        if minutes <= 0 or time.monotonic() - self.last_sync < minutes * 60:
            return
        self.last_sync = time.monotonic()
        threading.Thread(target=self.sync_current_focus, args=("periodic",), name="FocusResync", daemon=True).start()

    def _sync_current_focus(self, reason):
        value = self._read_current_focus()
        if value is None:
            return
        value = value.splitlines()[0].strip() if value else ""
        log = self.logger.debug if reason == "periodic" else self.logger.info
        log(f"macOS reports the current Focus is: {value or 'None'} ({reason})")
        if value.casefold() in NONE_WORDS:
            with self.lock:
                self._cancel_end_timer()
                gen = self.end_gen
                was_active = self.current_key is not None
            if was_active:
                self._on_end_timer(gen, f"Get Current Focus check ({reason}) found no Focus", waited=False)
            else:
                default = self._default_device()
                if default is not None:
                    self.logger.info(f"No Focus active; applying default '{default.pluginProps.get('focusName')}'")
                    self._request_focus(default, f"the default Focus, applied because the Get Current Focus check ({reason}) found no Focus")
        else:
            self.handle_event(value, "on", source=f"Get Current Focus check ({reason})")

    def _delayed_startup_sync(self):
        time.sleep(6)
        if self._bool_pref("syncOnStartup", True):
            self.sync_current_focus("startup")

    def resyncFocusMenu(self):
        threading.Thread(target=self.sync_current_focus, args=("menu",), name="FocusResync", daemon=True).start()

    def resyncFocusAction(self, action):
        threading.Thread(target=self.sync_current_focus, args=("action",), name="FocusResync", daemon=True).start()

    def showShortcutSetup(self):
        host = str(self.pluginPrefs.get("bindAddress") or "127.0.0.1").strip()
        port = self.pluginPrefs.get("port", DEFAULT_PORT)
        url_host = "127.0.0.1" if host in ("0.0.0.0", "") else host
        self.logger.info(f"Shortcuts should POST JSON to http://{url_host}:{port}/focus")
        self.logger.info('  Focus turned on:   {"mode": "<Focus name>", "event": "on"}')
        self.logger.info('  Focus turned off:  {"event": "off"}')
        for dev in indigo.devices.iter("self.focusMode"):
            self.logger.info(f"  '{self._shortcut_for(dev)}' sets {dev.pluginProps.get('focusName')}")
        self.logger.info(f"  '{self._off_shortcut()}' turns Focus off")

    def _delayed_shortcut_check(self):
        time.sleep(8)
        self._check_shortcuts(quiet_if_ok=True)

    def checkShortcutsMenu(self):
        threading.Thread(target=self._check_shortcuts, name="FocusShortcutCheck", daemon=True).start()

    def _check_shortcuts(self, quiet_if_ok=False):
        try:
            result = subprocess.run([SHORTCUTS_BIN, "list"], capture_output=True, encoding="utf-8", errors="replace", timeout=30)
        except Exception as exc:
            self.logger.warning(f"Could not list shortcuts: {exc}")
            return
        if result.returncode != 0:
            self.logger.warning(f"Could not list shortcuts: {(result.stderr or '').strip()}")
            return
        available = {line.strip().casefold() for line in result.stdout.splitlines()}
        expected = [self._shortcut_for(d) for d in indigo.devices.iter("self.focusMode")] + [self._off_shortcut()]
        if self._bool_pref("syncOnStartup", True):
            expected.append(self._get_shortcut())
        missing = [s for s in expected if s.casefold() not in available]
        if missing:
            for name in missing:
                self.logger.warning(f"Shortcut '{name}' not found")
        elif not quiet_if_ok:
            self.logger.info("All expected shortcuts exist")
