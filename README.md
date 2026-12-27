# ScreenBlank

Decky Loader plugin that turns the Steam Deck screen off while the controller keeps working normally.

Unlike ScOFF, which swallows controller input while the screen is off, ScreenBlank only blanks the panel through
gamescope's `drm_sleep_internal_screen` ConVar and leaves input untouched: buttons, sticks, triggers, trackpads
and the Steam/QAM keys keep reaching Steam and the running game (or stream). Pressing any input turns the screen
back on.

## Install

Requires Decky Loader v4 and SteamOS in Gaming Mode.

Decky settings -> Developer -> **Install Plugin from URL**:

```
https://github.com/brunocasado/decky-screen-blank/releases/latest/download/ScreenBlank.zip
```

Or download `ScreenBlank.zip` from the latest release, copy it to the Deck and use
Decky settings -> Developer -> **Install Plugin from ZIP File**.

## Usage

Quick Access Menu (...) -> Decky -> **ScreenBlank** -> **Turn screen off**.

- The panel goes off (gamescope turns the eDP CRTC off; it is not a black overlay).
- Everything keeps running at full speed. Input is never intercepted or delayed.
- Any button, D-pad, bumper, back button, stick click or trigger wakes the screen again.
- After a sleep/wake cycle the screen comes back by itself.

## Wake inputs

Quick Access Menu (...) -> Decky -> ScreenBlank -> **Wake inputs**. Every input can wake the screen independently:

- **Double-press power to toggle**: double press turns the screen off, and on again (a single press still sleeps after a short delay).
- **A / B / X / Y**, **D-pad**, **L1 / R1**, **L4 / L5 / R4 / R5**, **View / Menu**, **Steam / QAM**, **L3 / R3**: buttons.
- **Sticks and triggers**: moving a stick past ~40 % or pulling a trigger past ~25 %.
- **Trackpads**: touching or clicking either trackpad.

The wake press is not swallowed: it also reaches Steam and the running game (ScreenBlank never grabs the controller).

## How it works

- Blank/unblank: `gamescopectl drm_sleep_internal_screen 1` / `0`.
- Wake: the backend reads raw HID reports from the Steam Deck controller (`28de:1205`, interface 2) through
  hidraw. It only reads; it never grabs the device, so input keeps flowing.
- Resume: logind's `PrepareForSleep` signal, via `gdbus monitor`.

## Compatibility

Tested on SteamOS 3.9.6 (gamescope 3.16.30.2) on a Steam Deck LCD. SteamOS updates can change gamescope
internals; if the screen does not turn off, check `journalctl -u plugin_loader`.

## License

MIT
