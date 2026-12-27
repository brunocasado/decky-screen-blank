"""ScreenBlank backend: turn the Steam Deck screen off while the controller keeps working.

Blank/unblank: gamescope ConVar `drm_sleep_internal_screen` via `gamescopectl` (turns the eDP CRTC off).
Wake: raw HID reports from the Steam Deck controller (28de:1205, interface 2) read through hidraw. The
watcher only reads them and never grabs or swallows them, so input keeps flowing to Steam and to the
running game the whole time.
Power button: double press toggles the screen (the frontend holds Steam's sleep request for the same
window); holding power while the screen is off turns it back on.
"""

import asyncio
import glob
import json
import os
import struct
import time

import decky

GAMESCOPE_ENV = {"XDG_RUNTIME_DIR": "/run/user/1000", "GAMESCOPE_WAYLAND_DISPLAY": "gamescope-0"}
CONVAR = "drm_sleep_internal_screen"

DECK_HID_ID = "000028DE:00001205"
DECK_GAMEPAD_INTERFACE = "02"
DECK_STATE_REPORT = 0x09

# Button bits in the Steam Deck HID state report (SDL steamdeck layout).
B = {
    "R2": 0, "L2": 1, "R1": 2, "L1": 3, "Y": 4, "B": 5, "X": 6, "A": 7,
    "DPAD_UP": 8, "DPAD_RIGHT": 9, "DPAD_LEFT": 10, "DPAD_DOWN": 11,
    "VIEW": 12, "STEAM": 13, "MENU": 14, "L5": 15, "R5": 16,
    "LPAD_CLICK": 17, "RPAD_CLICK": 18, "LPAD_TOUCH": 19, "RPAD_TOUCH": 20,
    "L3": 22, "R3": 26,
    "L4": 41, "R4": 42, "LSTICK_TOUCH": 46, "RSTICK_TOUCH": 47, "QAM": 50,
}
# Virtual bits for analog inputs (above the 64 real button bits).
V = {"LSTICK": 64, "RSTICK": 65, "LTRIGGER": 66, "RTRIGGER": 67}


def _bit(name: str) -> int:
    return B[name] if name in B else V[name]


# Wake input groups, one setting each.
GROUPS = {
    "wake_face": ["A", "B", "X", "Y"],
    "wake_dpad": ["DPAD_UP", "DPAD_RIGHT", "DPAD_LEFT", "DPAD_DOWN"],
    "wake_shoulders": ["L1", "R1"],
    "wake_back": ["L4", "R4", "L5", "R5"],
    "wake_menu": ["VIEW", "MENU"],
    "wake_steam": ["STEAM", "QAM"],
    "wake_stick_clicks": ["L3", "R3"],
    "wake_touchpads": ["LPAD_CLICK", "RPAD_CLICK", "LPAD_TOUCH", "RPAD_TOUCH"],
    "wake_analog": ["L2", "R2", "LSTICK", "RSTICK", "LTRIGGER", "RTRIGGER"],
}
GROUP_MASKS = {key: sum(1 << _bit(n) for n in names) for key, names in GROUPS.items()}

SETTINGS_DEFAULTS = {
    "wake_face": True,
    "wake_dpad": True,
    "wake_shoulders": True,
    "wake_back": True,
    "wake_menu": True,
    "wake_steam": True,
    "wake_stick_clicks": True,
    "wake_analog": False,
    "wake_touchpads": False,
    "power_double_tap": True,
}

# Presses within this window after blanking are ignored (the press that triggered the blank).
BLANK_GRACE_S = 0.5
# Stick deflection and trigger pull thresholds for wake_analog (~40 % / ~25 %).
STICK_THRESHOLD = 13000
TRIGGER_THRESHOLD = 8000
RESUME_UNBLANK_DELAY_S = 2.0

# Power key (same evdev device steamos-powerbuttond reads, it does not grab it).
POWER_KEYBOARD_NAME = "AT Translated Set 2 keyboard"
KEY_POWER = 116
POWER_LONG_PRESS_S = 1.0
POWER_DOUBLE_WINDOW_S = 0.4


def _dpms() -> str:
    paths = glob.glob("/sys/class/drm/card*-eDP-1/dpms")
    if not paths:
        return "unknown"
    with open(paths[0]) as f:
        return f.read().strip()


def _find_deck_hidraw():
    for dev in sorted(glob.glob("/sys/class/hidraw/hidraw*")):
        try:
            with open(os.path.join(dev, "device", "uevent")) as f:
                if DECK_HID_ID not in f.read():
                    continue
            with open(os.path.join(dev, "device", "..", "bInterfaceNumber")) as f:
                if f.read().strip() != DECK_GAMEPAD_INTERFACE:
                    continue
        except OSError:
            continue
        return "/dev/" + os.path.basename(dev)
    return None


def _find_power_evdev():
    for dev in sorted(glob.glob("/sys/class/input/event*")):
        try:
            with open(os.path.join(dev, "device", "name")) as f:
                if f.read().strip() == POWER_KEYBOARD_NAME:
                    return "/dev/input/" + os.path.basename(dev)
        except OSError:
            continue
    return None


def _active_inputs(report: bytes):
    """Active inputs as a bit set: report button bits plus virtual analog bits 64..67."""
    if len(report) < 56 or report[2] != DECK_STATE_REPORT:
        return None
    lo, hi = struct.unpack_from("<II", report, 8)
    trig_l, trig_r = struct.unpack_from("<HH", report, 44)
    lx, ly, rx, ry = struct.unpack_from("<hhhh", report, 48)
    active = (hi << 32) | lo
    if max(abs(lx), abs(ly)) > STICK_THRESHOLD:
        active |= 1 << V["LSTICK"]
    if max(abs(rx), abs(ry)) > STICK_THRESHOLD:
        active |= 1 << V["RSTICK"]
    if trig_l > TRIGGER_THRESHOLD:
        active |= 1 << V["LTRIGGER"]
    if trig_r > TRIGGER_THRESHOLD:
        active |= 1 << V["RTRIGGER"]
    return active


class Plugin:
    # ---- gamescope -----------------------------------------------------------------------------

    async def _set_sleep(self, sleep: bool) -> bool:
        env = {**os.environ, **GAMESCOPE_ENV}
        try:
            proc = await asyncio.create_subprocess_exec(
                "gamescopectl", CONVAR, "1" if sleep else "0", env=env,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
            _, err = await asyncio.wait_for(proc.communicate(), timeout=5)
        except Exception as e:  # noqa: BLE001
            decky.logger.error(f"gamescopectl failed: {e!r}")
            return False
        if proc.returncode != 0:
            decky.logger.error(f"gamescopectl rc={proc.returncode}: {err.decode(errors='replace').strip()}")
            return False
        want = "Off" if sleep else "On"
        for _ in range(20):
            if _dpms() == want:
                return True
            await asyncio.sleep(0.05)
        decky.logger.warning(f"dpms did not become {want} (is {_dpms()})")
        return False

    async def _unblank_with_retry(self, attempts: int = 5, delay: float = 0.5) -> bool:
        for _ in range(attempts):
            if await self._set_sleep(False):
                return True
            await asyncio.sleep(delay)
        return False

    # ---- settings ------------------------------------------------------------------------------

    def _settings_path(self) -> str:
        return os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "settings.json")

    def _load_settings(self):
        self.settings = dict(SETTINGS_DEFAULTS)
        try:
            with open(self._settings_path()) as f:
                saved = json.load(f)
            self.settings.update({k: bool(v) for k, v in saved.items() if k in SETTINGS_DEFAULTS})
        except FileNotFoundError:
            pass
        except Exception as e:  # noqa: BLE001
            decky.logger.error(f"could not read settings, using defaults: {e!r}")
        decky.logger.debug(f"settings: {self.settings}")

    def _save_settings(self):
        os.makedirs(decky.DECKY_PLUGIN_SETTINGS_DIR, exist_ok=True)
        tmp = self._settings_path() + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.settings, f, indent=2)
        os.replace(tmp, self._settings_path())

    def _wake_mask(self) -> int:
        mask = 0
        for key, group_mask in GROUP_MASKS.items():
            if self.settings.get(key):
                mask |= group_mask
        return mask

    def _can_wake(self) -> bool:
        return bool(self.settings.get("power_double_tap") or self._wake_mask())

    async def get_settings(self) -> dict:
        return self.settings

    async def set_setting(self, key: str, value: bool) -> dict:
        if key not in SETTINGS_DEFAULTS:
            raise ValueError(f"unknown setting {key!r}")
        self.settings[key] = bool(value)
        self._save_settings()
        decky.logger.info(f"setting {key}={self.settings[key]}")
        return self.settings

    # ---- hidraw wake watcher -------------------------------------------------------------------

    def _stop_watcher(self):
        if self.hid_fd is not None:
            try:
                self.loop.remove_reader(self.hid_fd)
            except Exception:  # noqa: BLE001
                pass
            os.close(self.hid_fd)
            self.hid_fd = None

    def _on_hid_readable(self):
        if self.hid_fd is None:
            return
        try:
            report = os.read(self.hid_fd, 64)
        except BlockingIOError:
            return
        except OSError as e:
            decky.logger.error(f"hidraw read failed: {e!r}; waking")
            self._stop_watcher()
            self.loop.create_task(self._wake("hid-error"))
            return
        active = _active_inputs(report)
        if active is None:
            return
        mask = self._wake_mask()
        pressed = active & ~self.prev_inputs & mask
        self.prev_inputs = active
        if pressed and time.monotonic() - self.blanked_at > BLANK_GRACE_S:
            names = [name for group, names_ in GROUPS.items() if self.settings.get(group)
                     for name in names_ if pressed >> _bit(name) & 1]
            self.loop.create_task(self._wake("input:" + "+".join(names)))

    # ---- wake ----------------------------------------------------------------------------------

    async def _wake(self, reason: str):
        if self.waking:
            return
        self.waking = True
        ok = await self._unblank_with_retry()
        self._stop_watcher()
        self.blanked = False
        self.waking = False
        decky.logger.info(f"woke ({reason}) ok={ok} dpms={_dpms()}")
        await decky.emit("sb_woke", reason, ok)

    # ---- logind resume monitor -----------------------------------------------------------------

    async def _resume_monitor(self):
        while True:
            try:
                # stdbuf -oL keeps gdbus line-buffered so the signal is not delayed by the pipe.
                proc = await asyncio.create_subprocess_exec(
                    "stdbuf", "-oL", "gdbus", "monitor", "--system", "--dest", "org.freedesktop.login1",
                    "--object-path", "/org/freedesktop/login1",
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
                self.monitor_proc = proc
                async for line in proc.stdout:
                    if b"PrepareForSleep (false,)" in line:
                        self.loop.create_task(self._on_resume())
                await proc.wait()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                decky.logger.error(f"resume monitor error: {e!r}")
            await asyncio.sleep(2)

    async def _on_resume(self):
        if not (self.blanked or _dpms() == "Off"):
            return
        await asyncio.sleep(RESUME_UNBLANK_DELAY_S)
        ok = await self._unblank_with_retry()
        self._stop_watcher()
        self.blanked = False
        decky.logger.info(f"post-resume unblank ok={ok} dpms={_dpms()}")

    # ---- power key watcher (double press toggles, long press wakes) ----------------------------

    def _start_power_watcher(self):
        path = _find_power_evdev()
        if path is None:
            decky.logger.warning("power key device not found; double/long press disabled")
            return
        try:
            self.power_fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        except OSError as e:
            decky.logger.warning(f"cannot open {path}: {e.strerror}; double/long press disabled")
            return
        self.loop.add_reader(self.power_fd, self._on_power_readable)
        decky.logger.debug(f"power key watcher on {path}")

    def _stop_power_watcher(self):
        if self.power_fd is not None:
            try:
                self.loop.remove_reader(self.power_fd)
            except Exception:  # noqa: BLE001
                pass
            os.close(self.power_fd)
            self.power_fd = None

    def _on_power_readable(self):
        try:
            data = os.read(self.power_fd, 24 * 32)
        except BlockingIOError:
            return
        except OSError as e:
            decky.logger.error(f"power key read failed: {e!r}")
            self._stop_power_watcher()
            return
        for i in range(0, len(data) - 23, 24):
            sec, usec, typ, code, val = struct.unpack_from("llHHi", data, i)
            if typ != 1 or code != KEY_POWER or val == 2:  # EV_KEY only; ignore autorepeat
                continue
            t = sec + usec / 1e6
            if val == 1:
                self._power_down(t)
            else:
                self._power_up(t)

    def _power_down(self, t: float):
        if self.power_long_task:
            self.power_long_task.cancel()
        self.power_long_task = self.loop.create_task(self._power_long_check())
        if (self.settings.get("power_double_tap") and self.power_last_up is not None
                and t - self.power_last_up <= POWER_DOUBLE_WINDOW_S and self.power_last_short):
            self.power_last_up = None
            self.loop.create_task(self._power_double())
        self.power_down_at = t

    def _power_up(self, t: float):
        if self.power_long_task:
            self.power_long_task.cancel()
            self.power_long_task = None
        held = t - self.power_down_at if self.power_down_at is not None else 0.0
        self.power_last_short = held < POWER_LONG_PRESS_S
        self.power_last_up = t
        self.power_down_at = None

    async def _power_long_check(self):
        await asyncio.sleep(POWER_LONG_PRESS_S)
        if self.blanked and not self.waking:
            await self._wake("power:long")

    async def _power_double(self):
        action = "wake" if self.blanked else "blank"
        decky.logger.info(f"power double press -> {action}")
        await decky.emit("sb_power_double", action)
        if action == "wake":
            await self._wake("power:double")
        else:
            await self.blank()

    # ---- frontend API --------------------------------------------------------------------------

    async def blank(self) -> dict:
        if self.blanked:
            return {"ok": True, "msg": "already off"}
        if not self._can_wake():
            return {"ok": False, "msg": "no wake input is enabled in the settings"}
        hid = _find_deck_hidraw()
        if hid is None:
            return {"ok": False, "msg": "Steam Deck controller hidraw not found"}
        try:
            self.hid_fd = os.open(hid, os.O_RDONLY | os.O_NONBLOCK)
        except OSError as e:
            return {"ok": False, "msg": f"cannot open {hid}: {e.strerror}"}
        self.prev_inputs = 0
        self.blanked_at = time.monotonic()
        self.loop.add_reader(self.hid_fd, self._on_hid_readable)
        if not await self._set_sleep(True):
            self._stop_watcher()
            await self._set_sleep(False)
            return {"ok": False, "msg": "gamescope did not turn the screen off"}
        self.blanked = True
        decky.logger.info(f"screen off (wake watcher on {hid})")
        return {"ok": True, "msg": "off"}

    async def unblank(self) -> dict:
        ok = await self._unblank_with_retry()
        self._stop_watcher()
        self.blanked = False
        return {"ok": ok}

    async def status(self) -> dict:
        return {"blanked": self.blanked, "dpms": _dpms(), "hidraw": _find_deck_hidraw(),
                "power_key": _find_power_evdev()}

    # ---- lifecycle -----------------------------------------------------------------------------

    async def _main(self):
        self.loop = asyncio.get_running_loop()
        self.blanked = False
        self.waking = False
        self.hid_fd = None
        self.prev_inputs = 0
        self.blanked_at = 0.0
        self.monitor_proc = None
        self.power_fd = None
        self.power_down_at = None
        self.power_last_up = None
        self.power_last_short = False
        self.power_long_task = None
        self._load_settings()
        self.monitor_task = self.loop.create_task(self._resume_monitor())
        self._start_power_watcher()
        decky.logger.info("ScreenBlank backend started")

    async def _unload(self):
        self.monitor_task.cancel()
        self._stop_power_watcher()
        if self.monitor_proc and self.monitor_proc.returncode is None:
            self.monitor_proc.kill()
        if self.blanked or _dpms() == "Off":
            await self._unblank_with_retry()
        self._stop_watcher()
        decky.logger.info("ScreenBlank backend unloaded")

    async def _uninstall(self):
        pass
