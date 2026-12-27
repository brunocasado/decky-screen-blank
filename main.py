"""ScreenBlank backend: turn the Steam Deck screen off while the controller keeps working.

Blank/unblank: gamescope ConVar `drm_sleep_internal_screen` via `gamescopectl` (turns the eDP CRTC off).
Wake: raw HID reports from the Steam Deck controller (28de:1205, interface 2) read through hidraw. The
watcher only reads them and never grabs or swallows them, so input keeps flowing to Steam and to the
running game the whole time.
"""

import asyncio
import glob
import os
import struct
import time

import decky

GAMESCOPE_ENV = {"XDG_RUNTIME_DIR": "/run/user/1000", "GAMESCOPE_WAYLAND_DISPLAY": "gamescope-0"}
CONVAR = "drm_sleep_internal_screen"

DECK_HID_ID = "000028DE:00001205"
DECK_GAMEPAD_INTERFACE = "02"
DECK_STATE_REPORT = 0x09

# Presses within this window after blanking are ignored (the press that triggered the blank).
BLANK_GRACE_S = 0.4
# Stick deflection and trigger pull thresholds for the wake detector (~40 % / ~25 %).
STICK_THRESHOLD = 13000
TRIGGER_THRESHOLD = 8000
RESUME_UNBLANK_DELAY_S = 2.0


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


def _active_inputs(report: bytes):
    """Active inputs as a bit set: report button bits plus virtual analog bits 64..67."""
    if len(report) < 56 or report[2] != DECK_STATE_REPORT:
        return None
    lo, hi = struct.unpack_from("<II", report, 8)
    trig_l, trig_r = struct.unpack_from("<HH", report, 44)
    lx, ly, rx, ry = struct.unpack_from("<hhhh", report, 48)
    active = (hi << 32) | lo
    if max(abs(lx), abs(ly)) > STICK_THRESHOLD:
        active |= 1 << 64
    if max(abs(rx), abs(ry)) > STICK_THRESHOLD:
        active |= 1 << 65
    if trig_l > TRIGGER_THRESHOLD:
        active |= 1 << 66
    if trig_r > TRIGGER_THRESHOLD:
        active |= 1 << 67
    return active


class Plugin:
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

    def _stop_watcher(self):
        if self.hid_fd is not None:
            try:
                self.loop.remove_reader(self.hid_fd)
            except Exception:  # noqa: BLE001
                pass
            os.close(self.hid_fd)
            self.hid_fd = None

    def _on_hid_readable(self):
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
        pressed = active & ~self.prev_inputs
        self.prev_inputs = active
        if pressed and time.monotonic() - self.blanked_at > BLANK_GRACE_S:
            self.loop.create_task(self._wake("input"))

    async def _wake(self, reason: str):
        ok = False
        for _ in range(5):
            ok = await self._set_sleep(False)
            if ok:
                break
            await asyncio.sleep(0.5)
        self._stop_watcher()
        self.blanked = False
        decky.logger.info(f"woke ({reason}) ok={ok} dpms={_dpms()}")
        await decky.emit("sb_woke", reason, ok)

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
        ok = await self._set_sleep(False)
        self._stop_watcher()
        self.blanked = False
        decky.logger.info(f"post-resume unblank ok={ok} dpms={_dpms()}")

    async def blank(self) -> dict:
        if self.blanked:
            return {"ok": True, "msg": "already off"}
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
        ok = await self._set_sleep(False)
        self._stop_watcher()
        self.blanked = False
        return {"ok": ok}

    async def status(self) -> dict:
        return {"blanked": self.blanked, "dpms": _dpms(), "hidraw": _find_deck_hidraw()}

    async def _main(self):
        self.loop = asyncio.get_running_loop()
        self.blanked = False
        self.hid_fd = None
        self.prev_inputs = 0
        self.blanked_at = 0.0
        self.monitor_proc = None
        self.monitor_task = self.loop.create_task(self._resume_monitor())
        decky.logger.info("ScreenBlank backend started")

    async def _unload(self):
        self.monitor_task.cancel()
        if self.monitor_proc and self.monitor_proc.returncode is None:
            self.monitor_proc.kill()
        if self.blanked or _dpms() == "Off":
            await self._set_sleep(False)
        self._stop_watcher()
        decky.logger.info("ScreenBlank backend unloaded")

    async def _uninstall(self):
        pass
