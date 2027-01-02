# FUJIFILM GFX100S · R35 SD extension

[简体中文](README.md) · **English** · [Download build kit](https://github.com/xlxsui/gfx100s-firmware/archive/refs/heads/main.zip) · [Changes](CHANGELOG.md)

For the **GFX100S running firmware 2.13**. Build two SD boot files locally from your Fujifilm DAT. Use the button combination to start the extension or power on normally to use stock firmware.

## What's in R35

| Feature | How to use it |
|---|---|
| Dual AF engines | Enable face/eye detection and turn off studio power saving. On AF/MF page 2, choose AF ENGINE → XP4 ENHANCED or AI NEURAL NET. Each boot starts in XP4 mode. Auto, left and right eye preferences remain available |
| AI SUBJECT | Select HUMAN or CAT / DOG. Human mode combines neural face detection with fine eye search and reduces AI checks during stable tracking |
| LiveCrop | Assign Depth of Field Preview to Fn. Use stills P/S/A/M, L 4:3 and disable 35mm format mode. Press Fn to cycle full, 80M, 60M, 40M and 24M crops. Live view, JPEG and postview follow the crop. RAF retains the full frame |
| Film simulations | Select REALA ACE or FORTE CHROME via Image Quality or Q. FC uses fitted parameters and has a larger Q icon |
| Custom 3D LUT | Swipe down in stills live view. Tap the folder name to switch groups. Under Image Quality → CUSTOM 3D LUT choose DISPLAY ONLY or STILLS + DISPLAY and adjust strength |
| RGB curves | Swipe left in stills live view to edit individual channels. Set curves again after restarting |
| Open Gate 4:3 | Movie Mode → OG. 3840×2880 at 29.97/23.98p or 3200×2400 at 59.94/50p |
| High frame rate | 3840×2160 at 59.94/50p. S6 revises AF-S response, focus indication and refocusing after release. C4 addresses drift in some OG standby scenes |
| Wireless transfer | P10 adjusts the PCSS send window during wireless tethering. Continue using CameraSync with the camera's tethering settings |
| HYB2 | Boot reads the base application from the camera and applies SD changes. The shooting build leaves developer services off |

## Build and start

1. Extract the [project ZIP](https://github.com/xlxsui/gfx100s-firmware/archive/refs/heads/main.zip), install [Python 3.11+](https://www.python.org/downloads/) and place the [Fujifilm 2.13 firmware](https://www.fujifilm-x.com/global/support/download/firmware/cameras/gfx100s/) at `inputs/GXUP0004.DAT`.
2. From the project root run `python scripts/build_r35.py` on Windows or `python3 scripts/build_r35.py` on macOS/Linux. The offline build uses the standard library.
3. Back up the card. Copy **both FFINIT.BIN and FFBOOT.BIN** from `sd/r35/` to the root of an **exFAT** card. Keep the DAT on the computer. With power off, insert the card in slot 1. **Hold the rear command dial in and press AF-ON while powering on.** Release both when live view appears. Look for AF ENGINE on AF/MF page 2. Wait for card activity to finish before switching off. Power on normally to exit.

Optional LUT examples can be generated with `python scripts/example_luts.py` (use `python3` on macOS/Linux). Copy the resulting LT6 folder to the card root, then swipe down to select MONO or WARM. For custom presets use short ASCII filenames with a .CUB extension and a 33-point text cube. LT1–LT5 have brand labels. The 64 presets used during development are excluded from the build kit.

## Test notes

S6 passed 10/10 near/far AF-S transitions across five recording modes. **AF-C in OG 50/59.94p can still miss focus or fail to respond to a half-press.** Check a test clip before critical work. Crop mode reuses framing guide settings. The 24M indicator corresponds to 5824×4368 JPEG at 2× in L 4:3.

[Report an issue](https://github.com/xlxsui/gfx100s-firmware/issues) with version, lens, card, recording format, AF settings and reproduction steps. See [R35 test details in Chinese](docs/R35.md), [source modules](research/r35/), [GXO1 development tools](research/wifi-ota-hil/) and [upstream notices](UPSTREAM.md).

## Contributors

Thanks to [joker08267](https://github.com/joker08267/gfx100s-autonomous-ai-af) for human and pet models, R2 Lite and early crop work, [irves3h](https://github.com/xlxsui/fuji-xp4-face/pull/2) for XP4 search and AF5 optimization, and [YuYue1208](https://github.com/YuYue1208/gfx-cinema-firmware) for the initial Open Gate implementation.

[kevin-hoomes](https://github.com/kevin-hoomes/GFX100S-3000LUT) contributed the touch LUT picker and curves, [YutingXu](https://github.com/YutingXu/GFX100SFirmwarePatch) the underlying LUT work, [Zane0227](https://github.com/Zane0227/GFX100S-LiveCrop) live crop and JPEG handling, and [Qin](https://github.com/xlxsui/gfx100s-firmware/pull/6) the GXO1 wireless testing framework. Thanks to [DearShokaku](https://github.com/xlxsui/gfx100s-firmware/pull/1) for video readout and buffer research, [FujiMod](https://github.com/justjake/fujimod) for the SD loader and [moeKiwiSAMA](https://github.com/moeKiwiSAMA/gfx100s-emulator) for the emulator.

## Disclaimer and license

**Locally generated SD boot files are for research only. Please delete `FFINIT.BIN` and `FFBOOT.BIN` from your computer and SD card within 24 hours of generating them.**

This is an independent community experiment. Back up your photos and camera settings and test with a spare card. You assume the risks of device malfunction, settings changes and data loss. See the [GPL](LICENSE), including sections 11 and 12 on warranty and liability, for the terms covering the project code.
