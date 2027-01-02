![GFX100S R35 · SD Extension](docs/images/r35/cover.png)

<p align="center">
  <a href="https://github.com/xlxsui/gfx100s-firmware/archive/refs/heads/main.zip"><b>Download build kit ↓ ZIP</b></a>　·　
  <a href="#quick-start">Quick start</a>　·　
  <a href="docs/R35.md">Test results (中文)</a>　·　
  <a href="CHANGELOG.md">Changes</a>　·　
  <a href="README.md">简体中文</a>
</p>

## GFX100S shooting tools · R35 test build

Boot from an SD card on a **GFX100S running firmware 2.13**. Switch between XP4 and AI autofocus, frame a cropped JPEG while keeping the full RAW, or record 4:3 Open Gate at up to 59.94p. Power on normally to return to stock firmware.

| AF engine | AI subject | LUT preview & strength |
|:---:|:---:|:---:|
| ![XP4 and AI](docs/images/r35/engine.png) | ![Human and pet modes](docs/images/r35/subject.png) | ![LUT settings](docs/images/r35/lut.png) |

<sub>Menu captures from the emulator. Select an image to enlarge it.</sub>

## Quick start

**01　Prepare the original firmware**

Extract the build kit and install [Python 3.11+](https://www.python.org/downloads/). Place the [Fujifilm GFX100S 2.13 firmware](https://www.fujifilm-x.com/global/support/download/firmware/cameras/gfx100s/) at `inputs/GXUP0004.DAT`.

**02　Build locally**

Open a terminal in the extracted project folder. Run the command for your system. The offline build uses the Python standard library.

| Windows | macOS / Linux |
|---|---|
| `python scripts/build_r35.py` | `python3 scripts/build_r35.py` |

**03　Copy both files and start the camera**

Back up your card and camera settings. Copy **FFINIT.BIN** and **FFBOOT.BIN** from `sd/r35/` to the root of an **exFAT** card. Keep the DAT on your computer. With the camera off, insert the card into slot 1.

> **Press the rear command dial inward and hold it together with <kbd>AF-ON</kbd> while powering on.** Release both when live view appears.<br>
> Look for **AF ENGINE** on **AF/MF page 2** to verify startup.<br>
> To exit, wait for card activity to finish, switch off and power on normally.

[Card setup and recovery (中文)](docs/SD卡准备.md) · [R34 archive](docs/R34.md)

## Photography

### Autofocus / People and pets

Enable face and eye detection and turn off studio power saving. Choose **AF/MF → Page 2 → AF ENGINE**.

| Subject | Setting | How it works |
|---|---|---|
| Portraits | **XP4 ENHANCED** | Default on each boot. XP4 hardware detection with an additional AF5 search |
| AI portraits | **AI NEURAL NET** → **AI SUBJECT** → HUMAN | Neural face detection with fine eye search. Fewer checks once tracking stabilizes |
| Cats and dogs | **AI NEURAL NET** → **AI SUBJECT** → CAT / DOG | Uses the pet model |

Auto, left and right eye preferences remain available for people. Changing engines or subjects restarts tracking.

### LiveCrop / Frame before shooting

Assign Depth of Field Preview to Fn. Choose stills P/S/A/M and L 4:3, then disable 35mm format mode. Tap <kbd>Fn</kbd> to cycle through the crops.

**Full → 80M → 60M → 40M → 24M → Full**

Try **RAW + FINE**. Live view, postview and JPEG follow the crop while RAF keeps the full frame. LiveCrop reuses the framing guide setting. The 2× crop shows 24M and delivers 5824 × 4368 pixels. [All output sizes](docs/R35.md#照片)

### Color / Film simulations, LUTs and curves

- **Press <kbd>Q</kbd>** or open Image Quality to select REALA ACE or FORTE CHROME. FC uses fitted parameters and has a larger Q icon in R35.
- **Swipe down** in stills live view to select a LUT. Tap the folder name to change groups. Under Image Quality → CUSTOM 3D LUT, set strength and choose `DISPLAY ONLY` for preview or `STILLS + DISPLAY` to apply it to JPEG as well.
- **Swipe left** in stills live view to edit individual RGB channels. Curves reset on restart.

<details>
<summary><b>Try MONO and WARM or import your own LUTs</b></summary>

Run `python scripts/example_luts.py` from the project root (use `python3` on macOS/Linux). Copy the entire `sd/r35/LT6` folder to the card root. Swipe down and select MONO or WARM in LT6.

Use 33-point text cubes with short ASCII filenames and a `.CUB` extension. LT1–LT5 have brand labels. Use LT6 onward for personal presets. The kit includes the example generator. The 64 development presets are excluded.

</details>

## Video

| Format | Resolution | Frame rates |
|---|---:|---:|
| Open Gate · 4:3 | 3840 × 2880 | 29.97p / 23.98p |
| Open Gate · 4:3 | 3200 × 2400 | 59.94p / 50p |
| UHD 4K · 16:9 | 3840 × 2160 | 59.94p / 50p |

Select **Movie Settings → Movie Mode → OG** for extra vertical room when reframing. Choose 16:9 for widescreen delivery.

**Movie AF-S**　S6 revises half-press response, focus indication and refocusing after release. In a near/far test across five modes, **all 10 transitions focused, with a median of 1.61 s**. C4 reduces drift in some OG standby scenes. [Timings by mode](docs/R35.md#视频对焦)

> **Known issue**　AF-C can miss focus or ignore a half-press while recording OG 50p / 59.94p. Check a test clip at magnification before critical work.

## Wireless transfer and development

**Photo transfer**　Connect CameraSync through the camera’s wireless tethering settings and take a test JPEG. P10 adjusts the send window as the transfer progresses.

**Development**　HYB2 reads the base application from the camera and loads changes from SD. The shooting build leaves debugging services off. [GXO1 wireless debugging and telemetry](research/wifi-ota-hil/) is available separately.

[Source modules](research/r35/) · [Wireless PR #6](https://github.com/xlxsui/gfx100s-firmware/pull/6) · [Upstream notices](UPSTREAM.md) · [Report an issue](https://github.com/xlxsui/gfx100s-firmware/issues)

Include the version, lens, card, shooting mode, frame rate, AF settings and steps to reproduce.

## Contributors

Thanks to [joker08267](https://github.com/joker08267/gfx100s-autonomous-ai-af) for human and pet models, R2 Lite and early crop work, [irves3h](https://github.com/xlxsui/fuji-xp4-face/pull/2) for XP4 search and AF5 optimization, and [YuYue1208](https://github.com/YuYue1208/gfx-cinema-firmware) for the initial Open Gate implementation.

[kevin-hoomes](https://github.com/kevin-hoomes/GFX100S-3000LUT) contributed the touch LUT picker and curves, [YutingXu](https://github.com/YutingXu/GFX100SFirmwarePatch) the underlying LUT work, [Zane0227](https://github.com/Zane0227/GFX100S-LiveCrop) live crop and JPEG handling, and [Qin](https://github.com/xlxsui/gfx100s-firmware/pull/6) the GXO1 wireless testing framework. Thanks to [DearShokaku](https://github.com/xlxsui/gfx100s-firmware/pull/1) for video readout and buffer research, [FujiMod](https://github.com/justjake/fujimod) for the SD loader and [moeKiwiSAMA](https://github.com/moeKiwiSAMA/gfx100s-emulator) for the emulator.

## Disclaimer and license

**Locally generated SD boot files are for research only. Please delete `FFINIT.BIN` and `FFBOOT.BIN` from your computer and SD card within 24 hours of generating them.**

This is an independent community experiment. Back up your photos and camera settings and test with a spare card. You assume the risks of device malfunction, settings changes and data loss. See the [GPL](LICENSE), including sections 11 and 12 on warranty and liability, for the terms covering the project code.
