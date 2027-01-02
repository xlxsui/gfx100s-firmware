# GFX100S (v2.13) Real-Silicon Telemetry Monograph — `v0.4.21` `HWP2` (`Block I1..I12` + `DMEX`)

> Z1-Z30 Unicorn-verified errata pass, 2026-12-26 · [Verified Pseudo-C library](../pseudo_c_v213/INDEX.md)

> **Capture Campaign**: Live Fujifilm GFX100S (stock v2.13 + HYB2 RAM-only `v0.4.21` `HWP2` probe, Slot A, GF 45-100mm F4 R LM OIS WR `LR109A`, 256 GB UHS-II SD in Slot 0)
> **Telemetry Corpus**: **249** sanitized JSON packets (`2026-12-23T15:51:19Z..16:11:09Z`), containing **103** full `HWP2` snapshots (`Block I1..I12`) across **3 continuous boot segments**:
> - **Segment 1 (`15:51:19Z..15:54:55Z`, `HWP2 seq 21..42`)**: Post-menu Still Live View (`eUiModeAct = 4`), Playback entry, EVF OLED activation (`disp_phy_mode = 2`, `PLL[12]` switch), Soft-Sleep wake, 16-bit Pure RAW capture (periodic HWP2 caught post-shot LV transition `req=197 -> mode M55 / ROM Slot S09`), and Shutter Error Incident #1 (`UI_ERR 0x16`).
> - **Segment 2 (`15:56:06Z..16:05:27Z`, `HWP2 seq 1..50`)**: Clean boot, Still Rear LCD & EVF cycles, 11 RAW captures, **historic first real-silicon `DMEX` (`0xFA000000`) hardware multi-exposure DSP capture (`cnt = 1..7`)**, and Shutter Error Incident #2 (`UI_ERR 0x16`).
> - **Segment 3 (`16:07:07Z..16:11:09Z`, `HWP2 seq 1..31`)**: Clean boot, **4K Movie recording (`scr 0x0208`, `TSENS 51.375 °C` peak)**, extended Playback browsing & zoom (`scr 0x0300/0x0311`, **`P1` Header Cache `84.4%` hit rate / `23.38 MiB` [`24.52 MB`] saved**), and cooldown back to Still LV.
>
> **Privacy & Safety Standard**: Strictly **zero PII** (no IP addresses, MACs, SSIDs, PSKs, credentials, or device/lens serial numbers). All values below were mined directly from real-silicon hardware telemetry.

---

## Executive Real-Silicon Breakthroughs

| # | Domain | Real-Silicon Discovery (`v0.4.21` `HWP2`) | Authoritative Cross-Link |
|---|---|---|---|
| **1** | **CPU DVFS & L2** | **`L2CTLR = 0x03800000`**, **`L2ECTLR = 0x00000000`**; TMR7-calibrated steady CPU clocks prove hardware CRU divides by **`(code & 0xFF) + 1`**: `0x101` (`/2`) = **`664.78 MHz`**, `0x104` (`/5`) = **`265.02–265.90 MHz`** (**`2.500×`**), `0x10A` (`/11`) = **`120.42–120.66 MHz`** (**`5.51×`**); mid-transition `0x104->0x101` = `339.0 MHz` (`1.94×`). | [CLOCKS_POWER_THERMAL.md](file://<workspace>/docs/kb_v213/CLOCKS_POWER_THERMAL.md) |
| **2** | **13-PLL Runtime Invariance & EVF `PLL[12]`** | All 13 SoC PLL `{+0x00, +0x08}` pairs captured live: **12/13 PLLs (`PLL[0..11]`) are 100% invariant** across Still, EVF, DMEX, 4K Movie, and Playback. **ONLY `PLL[12]` (`0xFFFAE000`) changes**: `{0x0A, 0x06}` (Rear LCD, `phy=4`, `div33=0x100`, `mux[3]=0x16`) ↔ **`{0x07, 0x06}` (EVF OLED, `phy=2`, `div33=0x101`, `mux[3]=0x09`)** in 11/11 EVF captures. | [CLOCKS_POWER_THERMAL.md](file://<workspace>/docs/kb_v213/CLOCKS_POWER_THERMAL.md), [PERIPHERALS_PANEL_FLASH_GPIO.md](file://<workspace>/docs/kb_v213/PERIPHERALS_PANEL_FLASH_GPIO.md) |
| **3** | **`DMEX` `0xFA000000` Hardware 102MP Bayer DSP** | **First live silicon capture (`cnt=1..7`)**: hardware 16-bit Bayer Q8 blender executes 102MP (`11,664 × 8,736`, `pitch=0x5B20 = 23,328 B`, **`194.35 MiB` [`203.79 MB`]** in `208 MiB` Bank-1 slots) in **`310,000 us` (`310 ms`, `1.97 GB/s` DRAM BW, 0% ARM CPU)** using exact running-average weights $w_A = \text{round}(\frac{k-1}{k}\cdot 256)$, $w_B = 256 - w_A$ (`128+128`, `171+85`, `192+64`, `205+51`, `213+43`, `219+37`)! | [SHOOTING_MODES_GUI_AND_BOOT.md](file://<workspace>/docs/kb_v213/SHOOTING_MODES_GUI_AND_BOOT.md), [PIPELINES.md](file://<workspace>/docs/kb_v213/PIPELINES.md) |
| **4** | **`gap2` 88-Bit Occupancy Proof** | **82 / 88** 64 KiB chunks live-occupied across 103/103 snapshots (`ui_strings 4/4`, `font_icon 9/11`, `align_gap 0/1` at `0x00990000`, `fdl_font 22/22`, `eye_af 26/26`, `mali_v61 15/16`, `a2_filex 6/8` at `0x00DA0000`/`0x00DE0000`), confirming all 4 NOR runtime carve-outs + `A2` FileX 256 KiB live. | [MEMORY_REGIONS.md](file://<workspace>/docs/kb_v213/MEMORY_REGIONS.md), [RAF_STORAGE_SUBCPU_DIAG.md](file://<workspace>/docs/kb_v213/RAF_STORAGE_SUBCPU_DIAG.md) |
| **5** | **BCM43438 SDIO `host=64` Root Cause** | Live `sd_divisor=2`, `sd_f1_blksize=64`, `sd_f2_blksize=64`, **`sdio_host_blksize=64`** (`sdioh_f1/f2_blk_live=64`) proves why F2-only 512 B patches failed; stock baseline delivered **`3,096` TX & `2,554` RX packets with 0 drops / 0 bus errors**. | [CONNECTIVITY_VIDEO_AUDIO.md](file://<workspace>/docs/kb_v213/CONNECTIVITY_VIDEO_AUDIO.md) |
| **6** | **Live Optimization Proofs (`I10`)** | **`P1` Playback Header Cache**: **`146 hits / 27 misses` (`84.4%` hit rate), `24,518,656 B` (`23.38 MiB` / `24.52 MB`, `146 × 164 KiB` [`0x29000` B] JPG header reads) saved**; `S2` DRAM flush dedup: `81` saved; `A4` AXI DMA MVA sync: `5,295` hits; `A7` UHS-II polls: `2`/boot; DVFS peak/rel: `954/954 (rc=0)`. | [PLAYBACK_DB_AND_ISP_PIPELINE.md](file://<workspace>/docs/kb_v213/PLAYBACK_DB_AND_ISP_PIPELINE.md) |
| **7** | **Hardware Safety Law #1: GPIO 44 Shutter Rail** | `0x024DB7B8` [sites `0x024DBE34` / `0x024DC720`] recorded **0 hits across 12 RAW captures** (bypassed on EFCS/standard shots); external code pulling GPIO 44 (`0x2C`) LOW causes 100% reproducible **`UI_ERR 0x16 FOCAL_PLANE_SHUTTER_ERROR (0x0296)`**. | [IMX461_SENSOR_AND_SHUTTER.md](file://<workspace>/docs/kb_v213/IMX461_SENSOR_AND_SHUTTER.md), [ERROR_CATALOG.md](file://<workspace>/docs/kb_v213/ERROR_CATALOG.md) |
| **8** | **Hardware Safety Law #2: `eUiModeAct = 4`** | Exiting stock `MENU` leaves `UI_MODE (0x01CBFC98) = 3 (REC)`, `stock_menu = 0`, and **`eUiModeAct (0x01CBFC9D) = 4 (SETUP_OFF_OK_BEEPON)`** (NOT `1`), verified across 19 consecutive packets (`15:51:19..15:52:29Z`). | [STATE_MACHINES.md](file://<workspace>/docs/kb_v213/STATE_MACHINES.md) |

---

## Block I1 — Cortex-A7 L2, Real-Silicon CPU DVFS Frequencies, 13 PLLs, 35 Voters & 34 Clock Gates

### I1.1 CP15 & L2 Cache Control Readout (`mpidr = 0x80000F02`, Core 2)

| Register | Real-Silicon Value (`103/103`) | Decoded Hardware Reality |
|---|---|---|
| `MIDR` / `MPIDR` | `0x410FC075` / `0x80000F02` | ARM Cortex-A7 r0p5, SMP cluster `0x0F`, Core 2 (`gfx-ota` pinned on Core 2). |
| **`L2CTLR`** (`p15,1,c9,c0,2`) | **`0x03800000`** | Cortex-A7 TRM (`DDI 0464` §4.3.49, RO): `bits[25:24] = 0b11` (**4 cores**), `bit[23] = 1` (integrated GIC present), `bits[22:1] = 0` (Reserved `RAZ/WI`), `bit[0] = 0` (**2-cycle** L2 data RAM latency; `1` = 3 cycles). |
| **`L2ECTLR`** (`p15,1,c9,c0,3`) | **`0x00000000`** | Cortex-A7 TRM (`DDI 0464` §4.3.50): `bit[29] = 0` (**zero AXI asynchronous errors** across entire session; `bits[31:30]` & `bits[28:0]` Reserved `RAZ/WI`). |
| `SCTLR` / `ACTLR` | `0x00C5187D` / `0x00006040` | `M=1, A=0, C=1, Z=1, I=1`; `SMP=1, L1PCTL=0b11` (3 hardware prefetches, max). |
| `CTR` / `CLIDR` | `0x84448003` / `0x0A200023` | 32 B L1I, 64 B L1D, unified L2. |
| `TTBR0` / `TTBCR` / `DACR` | `0x00120000` / `0x00000000` / `0x55555555` | Short-descriptor L1 table, `lpae_eae = False`, Client domain access (`Timer7 reload = 539,999` @ 54 MHz = 10 ms tick). |
| `CPACR` / `MVFR0` / `MVFR1` *(Core 2 note)* | `0x00F00000` / `0x10110222` / `0x11111111` | On Core 2 (`0x80000F02`), `CPACR[31:30]` (`ASEDIS/D32DIS`) read `0`, exposing full Cortex-A7 VFPv4-D32/ASIMD silicon capability — in contrast to Core 0 (`0x80000F00`) where `CPACR = 0xC0F00000` (`ASEDIS=1, D32DIS=1`, `MVFR0=0x10110221`, `MVFR1=0x11000011`). **ABI Law Unchanged**: custom code MUST still compile `-mfpu=vfpv4-d16` with **0 NEON & 0 `D16..D31`** because Core 0 enforces `ASEDIS/D32DIS` and ThreadX `0x000400C8` only saves `D0..D15`. |

### I1.2 Measured CPU DVFS Frequencies (`cid 0x2A` `0xFF701040`, Calibrated Against 54 MHz `Timer7`)

Each `HWP2` packet runs a `65,536`-iteration cycle-counted calibration loop (`10` cycles/iter, `655,360 × 54 MHz / ticks`) before (`idle`) and during (`peak`, forced `mode 0` = `0x101`) DVFS pinning. Steady-state samples (`div_before == div_after`, zero preemption) prove the **exact hardware CRU divider equation is `divisor = (code & 0xFF) + 1`** driven by a **`~1,329.6 MHz`** upstream `PLL[0]` root:

| `cru_div_cpu_2a` (`0xFF701040`) | Hardware Divisor (`N+1`) | Coupled `bus_29` (`0xFF70A040`) | Steady `TMR7` Ticks (54 MHz) | Measured CPU Clock (MHz) | Exact Ratio vs Peak | Typical Operating State |
|---|---|---|---:|---:|---:|---|
| **`0x00000101`** (`mode 0`) | **`/2`** | `0x103` | `53,234..53,237` *(peak: `53,234..53,863`)* | **`664.75–664.79 MHz`** *(peak: `657.03–664.79`)* | **`1.000×`** | Active Still LV, EVF, Capture, DMEX, 4K Movie, DVFS Peak |
| **`0x00000104`** (`mode 3`) | **`/5`** | `0x103` | `133,092..133,976` (`n=7` steady) | **`264.15–265.90 MHz`** (avg **`265.02 MHz`**) | **`2.500×`** (`5/2`, exact `133092/53236 = 2.50004`) | Low-activity Still LV (only slot `18` voting `0x104`) |
| **`0x0000010A`** (`mode 9`) | **`/11`** | **`0x10C`** (`/13`, `3.25×` bus drop from `0x103 = /4`) | `293,298..294,773` (`n=9` steady) | **`120.06–120.66 MHz`** (avg **`120.44 MHz`**) | **`5.510×`** (`11/2 = 5.500`) | **Idle Playback (`ui=4, scr=0x0300/0x0311`, 0 active voters!)** |
| `0x104 -> 0x101` *(mid-loop)* | `/5 -> /2` | `0x103` | `104,393` (`161052`) | `339.00 MHz` | `1.938×` vs `657.03` | Live asynchronous DVFS ramp mid-calibration |
| `0x10A -> 0x104` *(mid-loop)* | `/11 -> /5` | `0x10C -> 0x103` | `265,452` (`161031`) | `133.32 MHz` | `4.928×` vs `657.03` | Live DVFS wakeup exiting Playback |

> **Preemption Artifact Note**: In `160331` (`div=0x101`), `ticks=21,129` (`1674.92 MHz`) reflects a `TMR7` counter rollover edge case during an IRQ; in `155152`/`155156`/`160257` (`div=0x101`), `ticks=182k..203k` (`174–194 MHz`) reflects thread preemption on Core 2 during calibration. All clean non-preempted samples lock tightly onto the three hardware rails (`664.8 / 265.9 / 120.4 MHz`).

### I1.3 All 13 SoC PLL Live `{+0x00, +0x08}` Pairs (`103/103` Snapshots)

Across **all 103 `HWP2` captures** (Still Rear LCD, EVF OLED, DMEX, 4K Movie, and Playback), **`PLL[0..11]` never changed by a single bit**. **ONLY `PLL[12]` (`0xFFFAE000`, Display Pixel Clock)** changed when switching between Rear LCD and EVF OLED:

| PLL | MMIO Base | `+0x00` (Rear LCD / Movie / Play, `n=92`) | `+0x08` | `+0x00` (EVF Active `phy=2`, `n=11`) | Runtime Mutable? |
|---:|---|---|---|---|---|
| `PLL[0]` | `0xFF701000` | `0x0000002D` | `0x00F60502` | *(invariant)* | Static (CPU + Fabric root `~1,329.6 MHz`) |
| `PLL[1]` | `0xFF702000` | `0x00000026` | `0x00F60502` | *(invariant)* | Static |
| `PLL[2]` | `0xFF703000` | `0x00000080` | `0x00000008` | *(invariant)* | Static |
| `PLL[3]` | `0xFF704000` | `0x00000020` | `0x00000004` | *(invariant)* | Static in session |
| `PLL[4]` | `0xFF707000` | `0x00000085` | `0x00000008` | *(invariant)* | Static |
| `PLL[5]` | `0xFF708000` | `0x00000010` | `0x00000002` | *(invariant)* | Static |
| `PLL[6]` | `0xFF70C000` | `0x00000059` | `0x00000006` | *(invariant)* | Static |
| `PLL[7]` | `0xFF70A000` | `0x0000001D` | `0x00000018` | *(invariant)* | Static (coupled `div 0x29` bus root) |
| `PLL[8]` | `0xFF70B000` | `0x00000032` | `0x0000001E` | *(invariant)* | Static |
| `PLL[9]` | `0xFF706000` | `0x00000000` | `0x00000000` | *(invariant)* | Powered down / idle (`0`) |
| `PLL[10]` | `0xFF709000` | `0x00000042` | `0x00000006` | *(invariant)* | Static (DRAM/MEMC) |
| `PLL[11]` | `0xFF705000` | `0x00000016` | `0x00000026` | *(invariant)* | Static |
| **`PLL[12]`** | **`0xFFFAE000`** | **`0x0000000A`** | **`0x00000006`** | **`0x00000007`** *(with `+0x08 = 0x00000006`)* | **DYNAMIC — EVF (`phy=2`) switches `0x0A -> 0x07` + `div33: 0x100 -> 0x101` + `mux[3]: 0x16 -> 0x09`!** |

### I1.4 Live 35-Client DVFS Vote Census (`cid 0x2A`), Fabric (`cid 0x2B`) & 34 Clock Gates

- **`cid 0x2A` (CPU) Live Active Voters (10 of 35 slots ever voted `< 0x10A` across 103 captures)**:
  - **Active slots**: `2` (Lens), `3` (IBIS), `15`, `16` (Timer/Event), **`18` (`0x12`, Shared Periph Helper — votes `0x104` in Still LV, drops to `0x10A` in Playback!)**, `22` (`0x16`, Shooting/AF/AE), `23` (`0x17`, Playback / `TSK_PLAYCONT`; note Wi-Fi DHD owns slot `5` / `0x05`, idle below), `25` (`0x19`, Sensor/ISP), `32` (`0x20`, UI/OVL4E), `33` (`0x21`, REC UI).
  - **25 permanently idle (`0x10A`) slots**: `{0, 1, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 17, 19, 20, 21, 24, 26, 27, 28, 29, 30, 31, 34}` (confirming custom DVFS client slots like `0x1E` (`30`) and `0x1F` (`31`) are 100% uncontested!).
- **`cid 0x2B` (Fabric) Voter Mask**: `dvfs_fab_2b_mask = [0xFFFFFFFF, 0x00000007]` (all 35 bits tracked); observed `cru_div_fab_2b` values: `0x104` (Still LV idle, `n=57`), `0x102` (Active Capture / DMEX / 4K Movie peak, `n=24`), `0x103` (Movie standby & Playback, `n=18`), `0x109` (Panel/LCD-off transition, `n=4`).
- **Mode-Specific Clock Gates (`CLK_GATE_A[0..15]`, `CLK_GATE_B[0..13]`) & `CLK_MUX_8600[0..3]`**:

| Operating Mode (Sample) | `cru_div` `(2a, 2b, 29, 33)` | Key `CLK_GATE_A` Highlights (`[0,1,2,5,6,7,9,10,14]`) | Key `CLK_GATE_B` Highlights (`[1,2,3,5,6,7,8,13]`) | `CLK_MUX_8600[0..3]` |
|---|---|---|---|---|
| **Still Rear LCD LV** (`155152`) | `101, 104, 103, 100` | `A[1]=0x40FFF, A[2]=0xE007, A[14]=0x1085F` | `B[2]=0x28F, B[3]=0x27, B[13]=0x01` | `[0x00, 0x00, 0x06, 0x16]` |
| **Still EVF Active** (`155254`) | `101, 104, 103, 101` | `A[0]=0x07, A[1]=0x40FFF, A[2]=0xE007, A[14]=0x10BFF` | `B[1]=0x01, B[2]=0x28F, B[3]=0x27, B[13]=0x03` | `[0x00, 0x00, 0x06, 0x09]` |
| **DMEX Multi-Exp** (`160313`) | `101, 102, 103, 100` | `A[2]=0x380007, A[5]=0x381F, A[14]=0xFFFFF` *(all 4 DRAM ch!)* | `B[2]=0x0F, B[3]=0x87, B[6]=0x09, B[13]=0xCF` | `[0x50, 0x00, 0x06, 0x16]` |
| **4K Movie REC** (`160854`) | `101, 102, 103, 100` | `A[2]=0x3803FF, A[6]=0x07, A[9]=0xE3, A[10]=0x03, A[14]=0xFFFFF` | `B[2]=0x28F, B[3]=0x8F, B[5]=0x32B, B[8]=0x03, B[13]=0xCF` | `[0x50, 0x00, 0x06, 0x16]` |
| **Playback Idle** (`160923`) | **`10A, 103, 10C, 100`** | `A[1]=0x40000, A[2]=0x000000, A[14]=0x17FFF` *(ISP/sensor gated!)* | `B[2]=0x000, B[3]=0x00, B[13]=0x47` | **`[0x00, 0x00, 0x04, 0x16]`** |

---

## Block I2 — Power, 18-Domain PMU, 6-Domain LPDDR4X, Thermal Trajectory & 12 SAR ADC

### I2.1 Full Session Thermal Trajectory (`TSENS`, Exterior NTC, Battery & IBIS NTC)

*(Note: Cold-boot baseline prior to log-ring rollover at `15:48Z` was `TSENS 34.25 °C`, Exterior `21.72 °C`, `ibis_ntc_adc = 2835`. Below is the exact measured curve across the retained 249-packet corpus `15:51:19Z..16:11:09Z`.)*

| UTC Time | Phase / Activity | `TSENS` Die (`°C` / raw s12) | Exterior Cal (`°C` / raw `°C`) | Battery (`°C` / SoC%) | `ibis_ntc_adc` |
|---|---|---:|---:|---:|---:|
| `15:51:52` | Seg 1: Still Rear LCD LV | `37.75 °C` (`302`) | `24.69 °C` (`24.18 °C`) | `20 °C` (`99%`) | `2696` *(2715 @ `15:51:19`)* |
| `15:52:37` | Seg 1: Playback Entry (min TSENS in corpus) | **`36.50 °C`** (`292`) | `24.81 °C` (`24.28 °C`) | `20 °C` (`99%`) | `2689` |
| `15:53:20` | Seg 1: EVF Active + Pre-Capture | `43.38 °C` (`347`) | `25.21 °C` (`24.63 °C`) | `20 °C` (`98%`) | `2640` |
| `15:56:06` | Seg 2: Fresh Boot | `37.75 °C` (`302`) | `26.49 °C` (`25.71 °C`) | `21 °C` (`97%`) | `2578` |
| `16:03:18` | Seg 2: DMEX `cnt=1` (2-shot) | `46.63 °C` (`373`) | `30.21 °C` (`28.89 °C`) | `23 °C` (`92%`) | `2404` |
| `16:03:52` | Seg 2: DMEX `cnt=5` (7-shot burst peak) | `50.25 °C` (`402`) | `30.79 °C` (`29.39 °C`) | `23 °C` (`91%`) | `2386` |
| `16:07:07` | Seg 3: Fresh Boot (post-power-cycle cooldown) | `40.00 °C` (`320`) | `30.67 °C` (`29.29 °C`) | `24 °C` (`90%`) | `2364` |
| `16:08:54` | Seg 3: **4K Movie REC (`scr 0x0208`)** | `50.50 °C` (`404`) | `30.64 °C` (`29.27 °C`) | `25 °C` (`89%`) | `2347` |
| `16:09:06` | Seg 3: **4K Movie Peak (`scr 0x0208`)** | **`51.375 °C`** (`411`) | `30.76 °C` (`29.37 °C`) | `25 °C` (`89%`) | `2341` |
| `16:09:19` | Seg 3: Playback Cooldown Entry | `44.63 °C` (`357`) | `30.84 °C` (`29.43 °C`) | `25 °C` (`89%`) | `2335` |
| `16:10:27` | Seg 3: Playback Soak (max Exterior in corpus) | `43.63 °C` (`349`) | **`31.58 °C`** (`30.07 °C`) | `25 °C` (`88%`) | `2335` |
| `16:10:44` | Seg 3: Playback Exit Cooldown (`scr 0x0506`) | `43.50 °C` (`348`) | `31.54 °C` (`30.03 °C`) | `25 °C` (`88%`) | `0` *(parked)* |
| `16:11:05` | Seg 3: Still LV Final | `46.38 °C` (`371`) | `31.56 °C` (`30.05 °C`) | `25 °C` (`88%`) | **`2298`** *(2297 @ `16:11:09`)* |

- **Thermal Config & Comparators (100% invariant across 103 snapshots)**: `tsens_drv_state = 2`, `tsens_cmp[0..3] = [0x00000000 × 4]` (software polling active; hardware comparators unlatched at `< 52 °C`), `therm_std_high_flag = 1` (Standard), `bkup_powoff_temp = 0` (Standard), `therm_zone_states = [1, 1, 1, 1]`, `bkup_auto_pwr_save = 0`, `bkup_perf = 0` (Normal), `bkup_perf_mode = 0`, `in_perf_mode = 3`, `skin_burn_dose = 0.0` (since `exte_cal < 43 °C`).

### I2.2 Live 18-Domain PMU (`0xFFF42000`) & 6-Domain LPDDR4X (`0x01877FF8`) States

- **PMU Init Magic**: `0x22233344` (`103/103`); `pmu_domain4_disp_on = True` (`103/103`); `client[1] = 0x00000010` (Display domain `4`), `client[2] = 0x0003C000` (LPDDR4X Ch2/Ch3 domains `14..17`, always held ON). All dynamic switching occurs on `client[0]`:
  - **Still LV Idle** (`n=58`): `mask = 0x0003C01C`, domains `[2, 3, 4, 14..17]`, `client[0] = 0x0000000C`.
  - **Still LV Active / AF / EVF** (`n=18`): `mask = 0x0003C03C`, domains `[2, 3, 4, 5, 14..17]`, `client[0] = 0x0000002C` (domain `5` asserted).
  - **Playback Idle** (`n=15`): `mask = 0x0003C018`, domains `[3, 4, 14..17]`, `client[0] = 0x00000008` (**domain `2` ISP/sensor powered OFF!**).
  - **DMEX Active** (`160313`, `160339`, `160352`): `mask = 0x0003C21C` (domain `9` ON) and `0x0003C81C` (**domain `11` ON**).
  - **4K Movie Active** (`160854`): **`mask = 0x0003C5DC`**, domains **`[2, 3, 4, 6, 7, 8, 10, 14..17]`**, `client[0] = 0x000005CC` (Mali-V61 VPU + video codec domains `6, 7, 8, 10` powered ON!).
  - **Pre-Capture Burst** (`155320`): `mask = 0x0003C1DC`, domains `[2, 3, 4, 6, 7, 8, 14..17]`, `client[0] = 0x000001CC`.
  - **System Transition** (`155241`, `155610`, `155642`): `0x0003E01C` / `0x0003E03C` (domain `13` ON).
- **LPDDR4X `DRAM_mode` & `dram_domain_req[0..5]` (7 observed states)**:
  - **Still LV Idle** (`n=48`): `mode=1`, `rank_mask=0x1`, `req=[1, 1, 1, 1, 1, 1]` -> **`TTBR0 = 2304 MiB`**.
  - **Still Capture / S1 / DMEX** (`n=19`): `mode=3`, `rank_mask=0xF`, `req=[1, 15, 1, 1, 1, 1]` (domain `1` RECC requests all 4 ranks -> **`TTBR0 = 4096 MiB`**).
  - **4K Movie Standby & REC** (`n=6`): `mode=4`, `rank_mask=0xF`, `req=[1, 15, 1, 1, 1, 1]` (**`4096 MiB`**).
  - **Playback** (`n=16`): `mode=4`, `rank_mask=0x7`, `req=[1, 1, 7, 1, 1, 1]` (domain `2` OVL51 playback requests 3 ranks `0x7` -> **`4096 MiB`**).
  - **EVF / Transitions** (`n=8`): `mode=2/4`, `rank_mask=0x3`, `req=[1, 3, 1, 1, 1, 1]` (`4096 MiB`), plus `mode=4, rank_mask=0x1` (`n=6`, `2304 MiB`).

### I2.3 All 12 SAR ADC Channels (`0xFFF40000`, 12-Bit `0..4095`)

| Ch | Min | Max | Still LV (`155152`) | 4K Movie (`160854`) | Playback (`155237`) | Real-Silicon Hardware Attribution |
|---:|---:|---:|---:|---:|---:|---|
| `0` | `2040` | `2419` | `2419` | `2096` | `2378` | Internal board/sensor NTC thermistor (drops monotonically as camera warms) |
| `1` | `13` | `20` | `13` | `16` | `14` | Grounded / low-bias analog channel |
| `2` | `17` | `21` | `19` | `21` | `18` | Grounded / low-bias analog channel |
| `3` | `4084` | `4089` | `4087` | `4086` | `4086` | Pull-up idle button/switch ladder (~3.3 V rail) |
| `4` | `4077` | `4088` | `4086` | `4084` | `4086` | Pull-up idle button/switch ladder (~3.3 V rail) |
| **`5`** | **`403`** | **`807`** | **`806`** *(C1)* | **`405`** *(P/S/A/M)* | **`806`** *(C1)* | **Mode/Drive physical resistor ladder**: tracks Mode Dial **`C1 (~806)` vs `P/S/A/M (~405)`** (`155152` C1=`806`, `155958` M=`405`, `161056` C1=`804`)! |
| `6` | `4083` | `4089` | `4084` | `4086` | `4086` | Pull-up idle channel |
| `7` | `195` | `3605` | `227` | `224` | `227` | Analog dial/key input (transient spike to `3605` at `155941` during dial twist) |
| **`8`** | **`1832`** | **`2323`** | **`2323`** | **`1946`** *(min `1832` @ `160906`)* | **`2305`** | **Main PWB NTC Thermistor** (`0x01874560`, drops to `1832` at 4K Movie peak!) |
| **`9`** | **`1563`** | **`4089`** | `4088` | `4086` | `4087` | **Key/Dial Resistor Ladder** (`0x01812760` table: drops to `2043` @ `160841`, `1563–1566` @ `160923..36`, `3249` @ `160953` during active button/dial presses!) |
| **`10`** | **`2469`** | **`2755`** | **`2753`** | **`2505`** | **`2745`** | **Exterior / Grip NTC Thermistor** (`0x01874564`, feeds EN 62368-1 B-equation `24.69 -> 31.58 °C`) |
| `11` | `102` | `3602` | `107` | `104` | `106` | Analog dial/key input (paired transient `3602` at `155941`; `139–142` during capture/EVF) |

---

## Block I3 — `gap2` 88-Bit Real-Silicon Occupancy & `Mali-V61` Slot Magic

Verified **100% invariant across all 103 `HWP2` snapshots** (boot, Still, EVF, DMEX, 4K Movie, and Playback):

- **Live 88-Bit Occupancy Bitmap (`0x008A0000..0x00E1FFFF`, 88 × 64 KiB chunks)**:
  - `bitmap_hex = "9f7fffffffffffffff7f3f00"` -> **`82 / 88` chunks occupied**, **`6 / 88` chunks free (`384 KiB`)**!
  - **Occupied Contiguous Ranges**:
    1. `0x008A0000..0x008EFFFF` (`320 KiB`)
    2. `0x00910000..0x0098FFFF` (`512 KiB`)
    3. `0x009A0000..0x00D8FFFF` (`4,032 KiB`)
    4. `0x00DA0000..0x00DFFFFF` (`384 KiB` — **`A2` FileX live dual-slot 256 KiB pools!**)
- **Zone-by-Zone 64 KiB Chunk Breakdown**:

| Zone VA Range | Total Chunks | Live Occupied | Live Owner (Real-Silicon Proven) |
|---|---:|---:|---|
| `0x008A0000..0x008DFFFF` (`ui_strings`) | `4` | **`4 / 4`** | Live UI language string pack (`0x0129F2D0`, 256 KiB) — **RESERVED** |
| `0x008E0000..0x0098FFFF` (`font_icon`) | `11` | **`9 / 11`** | Static `FONT_ICON.FDL` (`resources2`, 655.7 KiB; 2 chunks sparse zero) |
| `0x00990000..0x0099FFFF` (`align_gap`) | `1` | **`0 / 1`** | Free 64 KiB alignment gap between `FONT_ICON.FDL` (`..0x00983EBD`) and `.FDL` font (`0x009A0000`); chunk `k=15` (free bit `15=0` in `bitmap_hex`, 0 non-zero bytes in RAM; omitted from `src/server/gfx_ota_server.py:734` `zones_64k_counts`) |
| `0x009A0000..0x00AFFFFF` (`fdl_font`) | `22` | **`22 / 22`** | Live `.FDL` Chinese/CJK outline font (`0x0129F3E8`, 1.375 MiB) — **RESERVED** |
| `0x00B00000..0x00C9FFFF` (`eye_af`) | `26` | **`26 / 26`** | Live Eye/Face-AF classifier (`0x0129F4CC`, 1.625 MiB) — **RESERVED** |
| `0x00CA0000..0x00D9FFFF` (`mali_v61`) | `16` | **`15 / 16`** | Live Mali-V61 4-slot codec FW (`0x012A0CC8`, 1 MiB; final 64 KiB `0x00D90000` zero tail) — **RESERVED** |
| `0x00DA0000..0x00E1FFFF` (`a2_filex`) | `8` | **`6 / 8`** | **Live `v0.4.20`/`v0.4.21` `A2` FileX pools** (`0x00DA0000..0x00DDFFFF` Slot 0 + `0x00DE0000..0x00DFFFFF` Slot 1 initialized header/arena; `0x00E00000..0x00E1FFFF` untouched tail) |

- **`mali_v61_slot_magic[0..3]`**: **`[0x0000EB5E, 0x0000EB5E, 0x0000EB5E, 0x0000EB5E]`** across all 103 snapshots (confirming all 4 Mali-V61 codec firmware slots H.264 Enc / H.264 Dec / H.265 Enc / H.265 Dec are pre-loaded at boot into `0x00CA0000..0x00D9FFFF`).
- **`gap2` 5.5 MiB Full Scan Latency (`gap2_scan_us`)**: Scales inversely with live CPU DVFS rail:
  - `@ 664.8 MHz` (`div=0x101`): **`1,310–1,580 us`** median (**`~1.57 ms`**; bursts up to `8.75 ms` if preempted)
  - `@ 265.0 MHz` (`div=0x104`): **`2,848–3,151 us`** (**`~3.12 ms`**)
  - `@ 120.4 MHz` (`div=0x10A`): **`4,855–6,240 us`** (**`~6.21 ms`**)
  - `@ 339.0 MHz` (`div=0x104->0x101` mid-transition `161052`): **`7,158 us`** (**`7.16 ms`**)

---

## Block I4 — `DMEX` (`0xFA000000`) Hardware Multi-Exposure DSP (HISTORIC FIRST REAL-SILICON CAPTURE!)

Between `16:03:18Z` and `16:03:57Z` (Segment 2), real-silicon `HWP2` captured **`capture_cnt = 1, 3, 4, 5, 7`** (two consecutive `ADDITION_AVERAGE` Multiple-Exposure sessions: a 2-shot run at `cnt=1` followed by a 7-shot run from `cnt=2..7`, including staged `k=6` parameters inside `cfg_raw_hex` during `cnt=5`!).

### I4.1 Complete Comparative Decode Across All Live `DMEX` Captures

| Capture `cnt` (UTC) | Frame $k$ | `drv_state` / `sram_cap` | `inA` (Bank-1 PA) | `inB` (Bank-1 PA) | `out` (Bank-1 PA) | `desc40[4]` $w_A$ | `desc40[5]` $w_B$ | $w_A + w_B$ | Formula $\text{round}(\frac{k-1}{k}\cdot 256)$ | `elapsed_us` |
|---:|---:|:---:|---|---|---|---:|---:|---:|---|---:|
| **`1`** (`160318`) | $k=2$ | `0` / `True` | `0x1_0D000000` | `0x1_40000000` | `0x1_4D000000` | **`128`** (`0x80`) | **`128`** (`0x80`) | **`256`** | $1/2 \times 256 = 128.0 \to 128$ | **`310,000`** |
| **`3`** (`160343`) | $k=3$ | `0` / `True` | `0x1_4D000000` | `0x1_00000000` | `0x1_0D000000` | **`171`** (`0xAB`) | **`85`** (`0x55`) | **`256`** | $2/3 \times 256 = 170.7 \to 171$ | **`310,000`** |
| **`4`** (`160347`) | $k=4$ | `0` / `True` | `0x1_0D000000` | `0x1_00000000` | `0x1_40000000` | **`192`** (`0xC0`) | **`64`** (`0x40`) | **`256`** | $3/4 \times 256 = 192.0 \to 192$ | **`310,000`** |
| **`5`** (`160352`) | $k=5$ | `1` / `False` | `0x1_40000000` | `0x1_0D000000` | `0x1_5A000000` | **`205`** (`0xCD`) | **`51`** (`0x33`) | **`256`** | $4/5 \times 256 = 204.8 \to 205$ | **`310,000`** |
| *(staged in `cfg_raw` @ `cnt=5`)* | $k=6$ | *(in-flight)* | *(queued)* | *(queued)* | *(queued)* | **`213`** (`0xD5`) | **`43`** (`0x2B`) | **`256`** | $5/6 \times 256 = 213.3 \to 213$ | — |
| **`7`** (`160357`) | $k=7$ | `0` / `True` | `0x1_40000000` | `0x1_00000000` | `0x1_0D000000` | **`219`** (`0xDB`) | **`37`** (`0x25`) | **`256`** | $6/7 \times 256 = 219.4 \to 219$ | **`310,000`** |

### I4.2 Proven `DMEX` Hardware Geometry, `desc40`, `cfg_raw_hex` & `sram_40_bf[0..31]` Protocol

- **Exact 102MP 16-Bit Bayer Geometry (`desc40[3] = 0x22205B20`, `inA_meta == out_meta == [0x2, 0x0, 0x5B20, 0x2220]`)**:
  - `pitch = 0x5B20 = 23,328 bytes` = **`11,664 px × 2 bytes`** (full 102MP active width, 16-bit uncompressed Bayer!).
  - `height = 0x2220 = 8,736 lines` -> exact frame payload = **`203,793,408 B` (`194.35 MiB`)**.
  - Allocated in **`208 MiB` (`0x0D000000`) Bank-1 ping-pong slots** (`0x1_00000000`, `0x1_0D000000`, `0x1_40000000`, `0x1_4D000000`, `0x1_5A000000`) with `lpae_in_hi = 0x00000001`, `lpae_out_hi = 0x00000001` (`0xFFF4A768`/`0xFFF4A76C`).
  - **Constant Hardware Throughput**: `last_elapsed_us = 310,000 us` (`310 ms`) across every capture -> `3 × 203.79 MB / 0.310 s =` **`1.97 GB/s`** sustained Bank-1 DMA bandwidth with **0% Cortex-A7 CPU load**!
- **Invariant `desc40` Control Fields**: `desc40[6..8] = [1, 1, 1]` (`blend_mode = 1 [ADDITION_AVERAGE]`, `in_pa_hi = 1`, `out_pa_hi = 1`), `desc40[9] = 0x022B6ED8` (completion callback), `status_fa000000 = 0x00010000`, `ret_val = 0x00000001`.
- **Decoded `cfg_raw_hex` (8 × `u32` LE)**: `[0x79, 0x01A9E8D4, 0x00051A08, slot_idx (2..4), wA, wB, 0x012B6801, slot_idx]`.
- **Dual-Bank DSP Command SRAM (`0xFA000040..0xFA0000BF`, `sram_40_bf[0..31]`)**:
  - **Words `[0..8]` (`0xFA000040..0xFA000060`, ARM -> DSP Command Mailbox)**: Mirrors `desc40[0..8]` (`inA`, `inB`, `out`, `0x22205B20`, ..., `wB`, `1`, `1`, `1`), EXCEPT the DSP firmware **overwrites `sram[4]` (`0xFA000050`) in-place with completion/protocol token `0x30000004`** (replacing `wA`) upon execution!
  - **Words `[9..15]` & `[25..31]`**: Internal DSP working registers / scratch state.
  - **Words `[16..24]` (`0xFA000080..0xFA0000A0`, DSP Internal Parameter Echo)**: Cleanly preserves unpacked 32-bit parameters after completion:
    - `sram[16] = inA_lo`, `sram[17] = inB_lo`, `sram[18] = 0x499E53D6 / 0x49DF53D6 / 0x491F53D6` (DSP internal scratch/checksum), `sram[19] = out_lo`, **`sram[20] = 0x00005B20` (`pitch`)**, **`sram[21] = 0x00002220` (`height`)**, **`sram[22] = wA`** (exact Q8 weight preserved!), **`sram[23] = wB`**, **`sram[24] = 0x00000001`** (`blend_mode`).

> **Architectural Implication**: `DMEX` (`0xFA000000`) is a **proven, deterministic, zero-CPU 310 ms 102MP 16-bit Bayer linear-blend hardware engine** (`out = (wA * inA + wB * inB) >> 8` on Bank-1 PAs) directly reusable for future hardware-accelerated tripod Live-ND (`N`-frame running average in `310 ms/frame` vs `~1.7–5.0 s` on Cortex-A7!).

---

## Block I5 — IMX461 Sensor Modes, Calibration, EFCS & Hardware Safety Law #1 (GPIO 44)

### I5.1 All 12 Live `(req_id, mode_idx -> ROM Slot)` IMX461 Modes Observed Across 103 Captures

> **Table Key (`0x0283EE98` -> `0x0283E7A8` -> `0x028DFC4C`)**: `HWP2` field `active_slot` reads `mode_idx = *(u8*)(0x0283EE98 + req_id * 4)` (`M0..M73`, 74 readout modes), which indexes the 24-byte-stride table `0x0283E7A8` (`*(u16*)(0x0283E7A8 + mode_idx * 0x18) / 510`, loaded via `ldrh` in `imx461_get_rom_slot_offset_u16` `0x0250E2A4` [site `0x0250E2C0`]; bytes `+0x02`/`+0x03` are separate `u8` mode flags read in `0x02501D24` [site `0x02501D40`] / `0x024FF8A8` [site `0x024FF8C4`]) to select one of the **25 physical ROM register slots (`S00..S24`)** at `0x028DFC4C + slot * 0x7F8`. Because `HWP2` samples periodically asynchronously to shutter release, `req=197 (M55/S09)` and `req=89 (M71/S21)` reflect the rapid post-exposure EVF/flicker transition states surrounding Still/DMEX captures (the transient 102 MP 16-bit readout itself runs in `M0..M15 -> S00/S01`).

| `req_id` | `mode_idx` (`0x0283EE98`) | ROM Slot (`0x0283E7A8`) | `ob_v_lines` | `pdaf_v_lines` | `slvs_pack` (`0x0595`) | `n` | Observed Camera Context |
|---:|---|---|---:|---:|---|---:|---|
| `127` | `M60` | **`S10`** (`0x028E4BFC`) | `4` | `8` | `0x02` | `59` | Still Rear LCD Live View (`phy=4`, `scr 0x0100/0x0102`) & Playback residual |
| `126` | `M59` | **`S10`** (`0x028E4BFC`) | `4` | `8` | `0x02` | `13` | Still Rear LCD Live View alternate cadence (`scr 0x0102/0x0112`) |
| `133` | `M60` | **`S10`** (`0x028E4BFC`) | `4` | `8` | `0x02` | `9` | **EVF Live View (`phy=2`, `PLL[12]=0x07`)** |
| `89` | `M71` | **`S21`** (`0x028EA3A4`, 240 fps flicker/idle) | `12` | `0` | `0x02` | `8` | **Post-shot / inter-frame state during Multi-Exposure (`DMEX`, `scr 0x0141/0x015A`)** |
| `168` | `M60` | **`S10`** (`0x028E4BFC`) | `4` | `8` | `0x02` | `4` | S1 AF Lock (`scr 0x011C`) |
| `114` | `M49` | **`S14`** (`0x028E6BDC`, 1080p 50p/25p) | `12` | `0` | `0x01` | `3` | **Movie Standby / REC (`swM=1`, `scr 0x0491/0x0208`)** |
| `111` | `M47` | **`S12`** (`0x028E5BEC`, 1080p 59.94p) | `12` | `0` | `0x01` | `2` | **Movie Entry LV (`swM=1`, `scr 0x0100`)** |
| `91` | `M35` | **`S05`** (`0x028E2424`, 4K 29.97/24p) | `10` | `0` | `0x01` | `1` | **4K Movie Active REC (`swM=1`, `scr 0x0208` @ `160854`)** |
| `197` | `M55` | **`S09`** (`0x028E4404`, 10b 85.7 fps EVF) | `12` | `0` | `0x02` | `1` | **Post-shot EVF transition sampled during Still capture (`155326`, `scr 0x0506`)** |
| `202` | `M59` | **`S10`** (`0x028E4BFC`) | `4` | `8` | `0x02` | `1` | S1 AF Start Rear LCD (`160248`, `scr 0x011D`) |
| `204` | `M65` | **`S18`** (`0x028E8BBC`, 140 fps AF) | `12` | `0` | `0x02` | `1` | S1 AF Start EVF (`160203`, `scr 0x011D`, `phy=2`) |
| `205` | `M67` | **`S19`** (`0x028E93B4`, 235 fps AF) | `12` | `0` | `0x02` | `1` | S1 AF Start Rear LCD (`161048`, `scr 0x011D`) |

### I5.2 Live Calibration Constants, OB/ROB, EFCS & SLVS-EC

- **HCG / LCG Ratio**: `hcg_lcg_ratio = 303` (`103/103`); `cfg_hcg_eeprom_s8 = [73, 3, 71]` (`Sv*10 = 730` Still ISO 400→500; `740/680` LV/Movie); `cfg_ac_thresh_u16 = 752`.
- **OB / ROB Quad**: Nominal `[1012, 1012, 1012, 1012]` (live range `992..1018` across modes; `[0,0,0,0]` when sensor gated in Playback).
- **EFCS 24-Pt Hardware Curve (`efcs_curve_24pt`)**:
  - Baseline: `[58, 1, 0, 0, 0, 0, 0, 0, 59, 1, 0, 0, 0, 0, 0, 0, 60, 1, 0, 0, 0, 0, 0, 0]`
  - Active tilt-compensated (`efcs_tilt_xy = [1, 348]`): `[58, 1, 0, 0, 7, 0, 0, 0, 59, 1, 0, 0, 122, 0, 0, 0, 60, 1, 0, 0, 109, 0, 0, 0]`.
- **Shutter EEPROM Dwell**: `cfg_shutter_dwell_18565 = 0`, `cfg_shutter_cal_18562 = 0` (body-specific; still strictly off-limits in code).
- **SLVS-EC State**: `slvsec_state = 3` (locked/streaming during LV/Capture/Movie), `0` in Playback; `slvsec_err_flags = [0x0, 0x0]` in 97/103 snapshots (transient `0x4` during mode switch, 0 stalls).

### I5.3 Hardware Safety Law #1 — GPIO 44 (`0x2C`) Mechanical Shutter Rail Law

- **Live Silicon Proof (2 Independent `0x16` Incidents in Corpus)**:
  1. Across **12 real-silicon RAW captures** (`lsraw_calls = 1` in Seg 1 + `11` in Seg 2), `mod_proofs.shutter_rail` recorded **`fast_skips = 0`, `partial_sleeps = 0`, `cold_sleeps = 0`, `state_bits = 0x0000`**, proving `0x024DB7B8` [sites `0x024DBE34` / `0x024DC720`] are **NOT invoked** on standard/EFCS captures.
  2. **Incident #1 (`15:53:26Z -> 15:53:30Z`, post-Soft-Sleep)** & **Incident #2 (`16:04:01Z`, post-DMEX burst)**: External code pulling **GPIO 44 (`0x2C`) LOW** (via unguarded 250 ms `rail_tick` without `s2_hold` or Soft-Sleep teardown) reproduced **`UI_ERR 0x16 FOCAL_PLANE_SHUTTER_ERROR (0x0296)`** (`! 关闭电源 再重新开启`) with **100% deterministic fault signature**:
     - `cur_err_disp = 0x16`, `dw_err_status = 0x00000000_00400000` (word 0, bit 22), `dw_err_disp_status = 0x00000000_00400000`, `shutter_err = 1`, `shutter_err_retry = 1` (`bis_err = 0`, `lens_err = all 0`; note legacy `halt_record.subcode = 0x1706` is the normal Live-View `msgq 0x5C` `last_msg_id` at `0x01CC6438` present in `65/65` healthy snapshots, NOT a halt/shutter fault flag — cf. [ERROR_CATALOG.md](file://<workspace>/docs/kb_v213/ERROR_CATALOG.md) §3.3 & §5).
- **IRONCLAD RULE**: **NEVER toggle or pull GPIO 44 (`0x2C`) LOW outside stock `TSK_IMGDC`!** Remove any external `rail_tick` or Soft-Sleep GPIO 44 manipulation.

---

## Block I6 — GF 45-100mm F4 R LM OIS WR (`LR109A`) Zoom & DoF Calibration (Zero PII)

- **Static EEPROM Calibration (`103/103` invariant, zero serials)**:
  - `cfg_zoom_steps = 40`, `cfg_zoom_zones = 22`, `cfg_tc_ratio = [1330, 413]` (`1330 / 413`), `cfg_lens_opt_cal_hex = "000000ff03020cff"`.
  - **16-Point Zoom Focal Length Sample (`cfg_zoom_focal_mm`, `$CFG 0x00722050`, mm)**:
    `[45.92, 47.81, 50.56, 52.49, 55.72, 58.97, 61.24, 65.01, 67.51, 71.68, 75.86, 78.79, 83.68, 86.94, 92.09, 97.83]` mm.
  - **16-Point Canonical DoF Spline Anchors (`dof_spline_16pt_mm`, `0x01C5EE88`, exact mm)**:
    `[1, 300, 533, 766, 966, 1200, 1433, 1633, 1866, 2155, 2550, 3195, 4261, 5853, 11535, 65535 (INF)]` mm.
- **Dynamic Live Telemetry**: `bis_zoom_idx = 1` (45 mm wide), `info_focal_u16 = 45`, `in_focal_u32 = 0`, `rec_focal_x10 = 0` (re-confirming `$INFO 0x01CC04FE` / `RecInfo +0x1A50` do not track zoom; always use `$CFG 0x00722050`!), `lens_temp_zone = 0`, `lens_status_3f_ef[18] = [0 × 18]`, and **`RecInfo +0x19B0` (`rec_dist_mm`)** tracked live physical focus across **24 distinct distances from `631 mm` (`tgt=16`) to `4103 mm` and `65535 mm` (`INF`, `tgt=100`)**!

---

## Block I7 — 6-Axis IBIS / OIS & 16-Shot 400MP Pixel-Shift Factory Calibration

> **Pixel-shift labels.** The calibrated move at `0x0123BE00` uses BISCOM `0x186/0x187`. The coordinates describe half-pixel phases modulo one pixel. Physical steps need not be uniform. Pseudo-C ref: [`docs/pseudo_c_v213/z8_dmex_multiexp_pixelshift/`](../pseudo_c_v213/z8_dmex_multiexp_pixelshift/)

- **16-Shot Pixel-Shift Coordinate Table (`$CFG 0x00022C80..0x00022CBF` [PIDs `0x00022C80..0x00022CBE`, backed by `*(u32*)0x018C3CF0 = 0x04E08000` (`g_sys_cfg_table_ptr`)], 1/100-pixel units; `ps_scale_u16 = 376` = `3.76 µm`, `ps_sign_u8 = 0`, `ps_settle_10ms = 10` = `100 ms`)**:

| Shot `i` | `0` | `1` | `2` | `3` | `4` | `5` | `6` | `7` | `8` | `9` | `10` | `11` | `12` | `13` | `14` | `15` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`ps_shift_x`** | `0` | `0` | `100` | `100` | `0` | `0` | `100` | `100` | `-250` | `-250` | `-150` | `-150` | `-250` | `-250` | `-150` | `-150` |
| **`ps_shift_y`** | `0` | `100` | `0` | `100` | `-250` | `-150` | `-250` | `-150` | `0` | `100` | `0` | `100` | `-250` | `-150` | `-250` | `-150` |

  *(Observe the exact 4×4 super-resolution lattice: 4 full-pixel `(0, +1.0 px)` Bayer R-G-B-G quads repeated across 4 half-pixel-offset `(0, -2.5 px)` sub-grid quadrants = exact 0.5-pixel spacing (`±1.88 µm`) covering 400MP!)*
- **Factory Hall-Sensor DAC Calibration (`biscom_pixelshift_move_xy` `0x0123BE00`, reading `$CFG 0x02B3ED/0x02B0E4/0x02B474/0x02B470/0x02B443/0x02B8A8`)**: `gain_num_xy = [1400, 1400]`, `gain_den_xy = [19300, 19300]`, `off_xy = [2190, 2443]`, `scale_ab = [85, 255]`.
- **IBIS Thermistor (`0x01C66B32`, `ibis_ntc_adc`)**: Smooth NTC curve **`2715` (`15:51:19Z`) -> `2297` (`16:11:09Z`)** across all 249 `bis_snap` packets (cold-boot `2835` prior to log rollover; drops to `0` briefly during `scr 0x0506` park).

---

## Block I8 — ISP, Hardware 3D LUTs, 3A & Playback Decoders (`JDEC` / `SMDEC`)

- **Hardware 3D LUTs**: `hw_3dlut_count = 4` (`103/103`); `hw_3dlut_active_ptr = 0x00000000` in Seg 1/2 Still Pure-RAW LV (`n=75`), activating cleanly to **`0x017F1C8C`** (Slot 0 of `0x017F1C8C..0x01811C8B`) upon 4K Movie entry (`16:08:21Z`) and persisting across Playback and Still return (`n=28`).
- **Playback `STILL_JDEC` (`0xFFFA1000`) & Movie `SMDEC` (Mali-V61)**: `play_active_slot` alternated cleanly `0 ↔ 1`; `play_smdec_jdec_state = 0x00000000` (clean idle teardown between frames).
- **ISP & Flicker**: `in_rec_crop_mode = 0`, `in_perf = 1`, `in_wb_mode ∈ {1, 2}`, `bkup_film_sim = 0` *(audit note: the `v0.4.21`/`v0.4.22` captured binaries erroneously read `0x01C736AB` = `$BACKUP[0]+0x30F bMovieAspect` instead of `0x01C736C9` = `$BACKUP[0]+0x32D bFilmSim`; fixed post-capture in `src/camera/pro_hw_probe.c` via `PRO_HWP_FW_BKUP_FILMSIM_U8 = 0x01C736C9`!)*, `flicker_state_u32 = 0x00000000` (Seg 1/2) / `0xDFF72008` (Seg 3); `ae_awb_ok = True` in `17/103` snapshots (populated during Playback/transitions).

---

## Block I9 — Storage, FileX (`A2` Live), USB3 DWC3, Display/EVF/Eye Sensor, BLE & SubCPU

> **Reading the capture labels.** These are firmware symbol clarifications only. The original captures and their values are unchanged.
>
> - `0x01878F72` reflects DC-coupler detection and startup debounce. USB-C VBUS uses `0x01878F84 & 0x10`, charging uses `0x01879066`. The slot-0 latch at `0x01C5F134` can stay low while live SoC at `0x01C5F1C0` rises. Pseudo-C ref: [`docs/pseudo_c_v213/z9_backup_cfg_power_therm/`](../pseudo_c_v213/z9_backup_cfg_power_therm/) · [`docs/pseudo_c_v213/z20_syscont_lensdc_fwupd/`](../pseudo_c_v213/z20_syscont_lensdc_fwupd/)
> - Slot 0 uses `0x018742E1` only for legacy/downgrade activity, `0x01874331` for UHS-II transfers and the word at `0x00E7D538` for FileX busy. Pseudo-C ref: [`docs/pseudo_c_v213/z23_dual_card_media_lifecycle/`](../pseudo_c_v213/z23_dual_card_media_lifecycle/)
> - `0x018A4186` and `0x018A4188` flag the built-in panel and HDMI respectively. `0x01CA8CE0+4` selects LCD (zero) or EVF (nonzero) within the built-in path. Pseudo-C ref: [`docs/pseudo_c_v213/z25_evf_lcd_eyesensor_level/`](../pseudo_c_v213/z25_evf_lcd_eyesensor_level/)

- **SD UHS-II Slot 0** (`Slot 1` empty): **`sectors = 500,137,984`** (`256.07 GB`), **`is_uhs2 = True`**, `retry = 0`, `host_flags = 0x0`, `clk_mode ∈ {0 (idle), 3 (Playback read), 4, 6 (4K Movie/burst write)}`.
- **FileX Dual-Slot Pool (`A2` Live Silicon Proof, `103/103`)**:
  - Slot 0: `media_ptr = 0x00DA0000`, `pool_size = 262,144` (`256 KiB`), `dyn_base = 0x00DB9480`, `dyn_size = 158,648 B`, `fat_lru_cap = 10`, `dir_lru_cap = 4`.
  - Slot 1: `media_ptr = 0x00DE0000`, `pool_size = 262,144` (`256 KiB`), `dyn_base = 0x00DF9480`, `dyn_size = 158,648 B`, `fat_lru_cap = 10`, `dir_lru_cap = 4`.
- **USB3 DWC3 EEPROM `FIFONum` Config (`DEPCMDPAR0[21:17]`)**: `out_14780 = 1`, `in_14781 = 2` (`103/103`; TxFIFO index overrides — `BurstSize` `[25:22]` comes from SS companion `bMaxBurst` in `0x021AA7A0` [site `0x021AAAEC`], not EEPROM; legacy `pro_hw_probe.c` telemetry struct labels these fields `usb3_dwc3_burst_{out,in}`); `hdmi_hpd = True` (HPD line read state).
- **Display PHY, `PLL[12]` & Eye Sensor (`100%` Correlated Across All 103 Snapshots)**:
  - **Eye Sensor**: `ic_variant = 0` (**APDS / Variant A `I2C 0x39`**), factory hysteresis `pilt = 432`, `piht = 662`, `var_b_state = 0`.
  - **Rear LCD Still LV** (`n=69`): `disp_phy_mode = 4`, `disp_pll12_state = [0, 1, 1]`, `eye_sensor.state = 2` (`68/69`).
  - **Rear LCD Movie / Playback** (`n=23`): `disp_phy_mode = 4`, `disp_pll12_state = [0, 4, 1]`, `eye_sensor.state = 2` (`23/23`).
  - **EVF OLED Active** (`n=11`): **`disp_phy_mode = 2`**, **`disp_pll12_state = [1, 1, 1]`**, **`eye_sensor.state = 1` (`11/11`, 100% correlation!)**, `PLL[12]+0x00 = 0x07`, `div33 = 0x101`, `mux[3] = 0x09`.
- **Touch & BLE**: `touch = {init_flag: 1, fsm_state: 0}`; `ble = {bkup_3f5: 0x0001, bkup_3f6: 0, gate_16d: 5, gate_16e: 0, init_flag: 0, mng_state: 0x000000A6, sgrip_state: 255, stack_flag: 1}` *(audit note: legacy `pro_hw_probe.c:906-913` grouped `bkup_3f5`, `bkup_3f6`, `gate_16d`, and `gate_16e` under `ble`, but disassembly of `0x010B4DD0` & `0x020CD6E8..0x020CD970` proves they belong to **Interval Timer Shooting** — `$BACKUP[0].hIntervalNextTime`, `$BACKUP[0].bIntervalStatus`, and read-only boot-loaded interval timing offsets `0x01C96908+0x16D/+0x16E` — NOT BLE `AnWBT`)*.
- **SubCPU (`SPI 0x10`)**: **`err_cnt = 0`, `err_aux = 0`** across all 103 captures; `cache_valid_mask = [0x00004009 / 0x00004001, 0x00078000]`; `key_regs[0..11]` live values:
  `[0xF017..0xF257, 0x2025, 0x0282..0x029E (VBAT ADC), 0x0000, 0x0000, 0x0001, 0x0008, 0x0002, 0x0842, 0x0704..0x07D2 (live telemetry), 0x6055..0x605F, 0x0B7B..0x0BAD (batt dK: 2939..2989 dK = 20.8..25.8 °C!)]`.

---

## Block I10 — Live `v0.4.20` / `v0.4.21` Optimization Proofs

| Optimization / Subsystem | Seg 1 (`15:54:55Z`) | Seg 2 (`16:04:59Z`) | Seg 3 (`16:11:05Z`) | Combined Proof Verdict |
|---|---:|---:|---:|---|
| **`P1` Playback Header Cache** | `3 hits / 3 misses` (`503,808 B` = `3 × 164 KiB`) | `0 / 0` (Still/DMEX only) | **`146 hits / 27 misses` (`84.4%` hit rate), `23 evicts`, `24,518,656 B` (`23.38 MiB` / `24.52 MB`) saved!** | **PROVEN** — eliminates 84.4% of redundant `164 KiB` (`0x29000` B) SD header reads in Playback! *(Unit/chunk errata: `24,518,656 / 146 = 167,936 B = 164 KiB`, `24,518,656 / 1048576 = 23.38 MiB`.)* |
| **`S2` DRAM Flush Dedup** | `0` | `0` | **`81` saved** | **PROVEN** — avoids redundant Bank-1 flush sweeps during Playback/Movie transitions. |
| **`A4` AXI DMA MVA Sync** | `2,402` hits | `2,385` hits | `508` hits | **PROVEN** — **`5,295` total MVA-range cache sync hits** replacing global SMP flushes. |
| **`A7` UHS-II Init Polls** | `2` | `2` | `2` | **PROVEN** — deterministic 2-poll UHS-II bringup on every boot. |
| **Scoped DVFS Peak/Rel (`0x011F76A0`)** | `307 / 307` (`rc=0`) | `443 / 443` (`rc=0`) | `204 / 204` (`rc=0`) | **PROVEN** — **`954 / 954` paired peak/release calls, 0 leaks, `last_rc = 0`**. |
| **`eye_fast` (`v34` Eye Tracking)** | `4,494` hits (`26` locked) | `3,030` hits (`10` locked) | `144` hits (`1` locked) | **PROVEN** — `7,668` hits (`0` PDAF rejects, `0` `bad_fb`/`bad_span`/`bkup_blocked`). |
| **`playback_exif` Hook** | `7` hits | `0` | **`250` hits** | **PROVEN** — 257 clean EXIF metadata generations in Playback. |

---

## Block I11 — BCM43438 Wi-Fi / SDIOH / DHD / KASAGO Baseline (Strictly Sanitized — Zero PII)

- **Bus & Block-Size Proof (`103/103` invariant)**:
  - `sdio_slot_idx = 2`, `sd_divisor = 2`, `sd_mode_cfg = 255`, `sd_hiok_dma_bits = 0xEF`, `sdioh_flags = 0x2F`, `dhd_up_busstate = 0xC9`, `dhd_watchdog_ms = 50` (and `2000` in idle), `last_cmd53_rc = 0`, `sdioh_ok = True`, `dhd_ok = True`.
  - **`sd_f1_blksize = 64`, `sd_f2_blksize = 64`, `sdio_host_blksize = 64`, `sdioh_f1_blk_live = 64`, `sdioh_f2_blk_live = 64`**: **Definitive root cause** explaining why `m1_wifi`'s F2-only 512 B block-size patch failed on real silicon — the host controller (`sdio_host_blksize`) and live `sdioh` F2 descriptor remain locked at **64 B**, so raising F2 alone desynchronizes host/card CMD53 multi-block boundaries!
- **Zero-Drop KASAGO & DHD Session Reliability (All 3 Boot Segments)**:

| Metric | Seg 1 (`15:54:55Z`) | Seg 2 (`16:04:59Z`) | Seg 3 (`16:11:05Z`) | Session Total |
|---|---:|---:|---:|---:|
| `kasago.tx_calls` / `tx_drops` / `tx_cb_err` | `769` / `0` / `0` | `1,605` / `0` / `0` | `722` / `0` / `0` | **`3,096` TX / `0` drops / `0` err** |
| `kasago.rx_alloc` / `rx_alloc_fails` / `rx_enq_drops` | `613` / `0` / `0` | `1,344` / `0` / `0` | `597` / `0` / `0` | **`2,554` RX / `0` fails / `0` drops** |
| `sdioh_reqs.rx` / `tx` | `2,052` / `1,048` | `4,155` / `1,884` | `1,960` / `1,001` | **`8,167` RX / `3,933` TX** |
| `dhd_stats` (`tx_errors` / `rx_bus_errs` / `ctl_errs` / `rxcnt_timeout`) | `0 / 0 / 0 / 0` | `0 / 0 / 0 / 0` | `0 / 0 / 0 / 0` | **`0` errors across `207,523` ticks** |
| `bg_wifi` (`connects_ok` / `link_drops` / `dhcp_fails`) | `2 / 0 / 0` | `1 / 0 / 0` | `1 / 0 / 0` | **`4` connects / `0` drops / `0` fails** |
| `ota.sessions_ok` / `connect_attempts` / `last_err` | `85 / 87 / 0` | `129 / 130 / 0` | `57 / 58 / 0` | **`271 / 275` (`98.5%`, `last_err = 0`)** |

---

## Block I12 — Hardware Safety Law #2: `eUiModeAct` (`0x01CBFC9D`) Menu-Exit Law

- **Live Silicon Proof (`15:51:19Z..15:52:29Z`, 19 consecutive packets incl. 8 `HWP2` `seq 21..28`)**:
  - After exiting stock `MENU` back into normal Still Live View (`LAST_SCR_NO = 0x0102`), real silicon held:
    - `UI_MODE (0x01CBFC98) = 3` (`UI_MODE_REC`)
    - `stock_menu (0x01B08A24) = 0` (`False`)
    - **`eUiModeAct / sys_mode (0x01CBFC9D) = 4` (`UI_MODE_ACT_SETUP_OFF_OK_BEEPON`)** — NOT `1` (`UI_MODE_ACT_REC`)!
  - `0x01CBFC9D` only returned to `1` after entering Playback (`act = 2` at `15:52:37Z`) and returning to REC (`act = 1` at `15:52:41Z`).
- **IRONCLAD RULE**: Any custom Live-View or HUD gate inspecting `eUiModeAct` (`0x01CBFC9D`) MUST accept **`eUiModeAct ∈ {1, 4, 5, 6, 7, 9, 10, 11, 13}`** (all legal `REC`-landing actions: `REC`, `SETUP_OFF_*`, `WIFI_OFF*`/`RELOAD`, `USB_OFF`) when `UI_MODE (0x01CBFC98) == 3 && stock_menu == 0`! Checking `eUiModeAct == 1` alone silently disables custom HUD/handlers after the user visits stock `MENU`.

---

## Addendum (`2026-12-24`): `v0.4.22 Slot A Gen 1` Real-Silicon Corpus (`250` Packets / `65` `HWP2` Snapshots)

> **Corpus Scope (Zero PII / Zero Secrets)**: **250** live telemetry packets (`./logs/gfx100s_20261224_*.json`, `2026-12-24T01:55:53Z..02:16:05Z`, **65** `HWP2` `Block I1..I12` snapshots `probe_seq = 14..82`), single continuous `v0.4.22` (`Slot A Gen 1`, `ab_ok = 1`) camera boot (`uptime = 241.24 s .. 1,454.12 s`), **`dlog_fault_count = 0`, `crash = null`, 0 panics, 0 shutter errors**.

### A.1 Hardware Safety Law #1 Validation — GPIO 44 (`0x2C`) Zero-Touch Proof (4.0 s Long-Exposure Pure RAW)

With all custom GPIO 44 manipulation removed in `v0.4.22`, the camera executed a **4.0 s (`SS 4"`, `dotlcd_ss_out = -400`, `bkup_shutter_m = 58`)** 16-bit Pure RAW (`quality_name = 纯RAW`, `bkup_ccdraw = 1`, `in_shutter_type = 4`, `bkup_shutter_type = 2`) capture campaign (**10 total frames**: `lsraw_calls = 4` [3 standalone + 1 `resolve = 1`] + `lnd_dgo.swallow = 6` disjoint intermediate frames):
- **`cur_err_disp = 0x00 (NONE)`**, **`dw_err_status = [0x00000000, 0x00000000]`**, **`shutter_err = 0`**, **`shutter_err_retry = 0`**, and **`mod_proofs.shutter_rail` all zeros in `65 / 65` snapshots** (`0` recurrences of `UI_ERR 0x16 FOCAL_PLANE_SHUTTER_ERROR 0x0296`).
- Confirms 100% that stock `TSK_IMGDC` exclusively owns GPIO 44 (`0x2C`) across both short and multi-second 4.0 s mechanical/EFCS exposures.

### A.2 `Block I3` — First Real-Silicon 18-Task ThreadX Stack High-Water-Mark Capture (via `TTBR0[0] = 0x000A0001` L2 Walk!)

Fixing `hwp_ram_ptr_ok()` in `v0.4.22` to walk ARMv7 L1 Coarse Page Tables (`bits[1:0] == 0b01`, verified live: **`TTBR0[0] = 0x000A0001`** for MB 0 TCBs/stacks, **`TTBR0[0xFFF] = 0x000A4C01`**, and **`TTBR0[0x2C5]`** L2 table for 3A `'ECTS'`) unlocked the **first real-silicon 18-task `0xEFEFEFEF` stack canary scan** (`seq = 14 -> seq = 82`, sorted tightest headroom first):

| TID | Task Name | Stack Size (B) | First Free (`seq=14`) | Min Free (`seq=82`) | Peak Used (B) | Peak Util (%) | Safety Assessment |
|---:|---|---:|---:|---:|---:|---:|---|
| **`0x000E`** | **`reccont`** | **`4,096`** | **`96`** | **`96`** | **`4,000`** | **`97.7%`** | **CRITICAL RED LINE — ONLY 96 B above 16 B `0xEFEFEFEF` watchdog canary!** (`mem_guard.stack_warn` climbed `1 -> 4 -> 5 -> 6`!) |
| **`0x0058`** | **`face`** | **`3,072`** | `536` | **`512`** | **`2,560`** | **`83.3%`** | Tight (`v34` hook frames must stay `<= 128 B`) |
| `0x0090` | `eye` | `3,072` | `1,324` | `1,236` | `1,836` | `59.8%` | Moderate headroom |
| `0x0042` | `lcdevf` | `3,072` | `1,456` | `1,456` | `1,616` | `52.6%` | Moderate headroom |
| `0x0064` | `paf` | `3,072` | `2,164` | `2,164` | `908` | `29.6%` | Comfortable |
| `0x0086` | `lenscom` | `3,072` | `2,484` | `2,404` | `668` | `21.7%` | Comfortable |
| `0x009E` | `dotlcd` | `3,072` | `2,444` | `2,444` | `628` | `20.4%` | Comfortable |
| `0x0089` | `biscom` | `3,072` | `2,468` | `2,468` | `604` | `19.7%` | Comfortable |
| `0x0091` | `ccdtg` | `3,072` | `2,824` | `2,824` | `248` | `8.1%` | Comfortable |
| `0x005B` | `touchPanel` | `4,096` | `3,548` | `3,548` | `548` | `13.4%` | Comfortable |
| `0x0030` | `playcont` | `4,096` | `3,748` | `3,748` | `348` | `8.5%` | Comfortable |
| `0x004B` | `calc` | `6,144` | `3,824` | `3,824` | `2,320` | `37.8%` | Comfortable |
| `0x0001` | `ui` | `6,144` | `4,312` | `4,076` | `2,068` | `33.7%` | Comfortable |
| `0x004F` | `imgdc` | `8,192` | `4,180` | `4,180` | `4,012` | `49.0%` | Comfortable |
| `0x004A` | `saclac` | `10,240` | `4,548` | `4,548` | `5,692` | `55.6%` | Comfortable |
| `0x000F` | `recbkfrm1` | `5,120` | `4,792` | `4,792` | `328` | `6.4%` | Comfortable |
| `0x00CB` | `gfx-wifi` | `16,384` | `12,340` | `12,340` | `4,044` | `24.7%` | Custom task — ample |
| `0x00CA` | `gfx-ota` | `16,384` | `13,984` | `13,984` | `2,400` | `14.6%` | Custom task — ample |

- **All 16 stock task stack sizes match `RTOS_CONCURRENCY.md` 100%**. `gap2` remained **`82 / 88` (`9f7fffffffffffffff7f3f00`)** and `mali_v61_slot_magic = [0x0000EB5E × 4]` in `65 / 65` snapshots.
- **Urgent Engineering Finding**: **`reccont` (`tid 0x000E`, 4,096 B stack)** ran with only **96 B** of untouched `0xEFEFEFEF` stack margin (while `mem_guard.stack_warn` incremented `1 -> 6`)! Never add heavy stack locals to any hook running on `reccont` (or `face`, `512 B` free) — keep frames `<= 64 B` on `reccont` and offload heavy work to dedicated custom tasks (`16 KiB` stacks).

### A.3 `Block I6` — Lens Model (`'LR109A'`), Live Zoom (`0x0181272C`) vs Iris Step (`0x01A3C250`) Proof

- **Verified Generic Lens ID (`0x01B1CDCC`, Zero PII)**: **`lens_model = 'LR109A'`** (`65 / 65`, GF 45-100mm F4 R LM OIS WR; copied under spinlock `0x01879C94` by `0x0122E2E8`).
- **Live Physical Zoom Ring Sweep — Proving `0x0181272C` (`bis_zoom_idx`) vs Poisoned `0x01A3C250`!**
  - **`bis_zoom_idx` (`0x0181272C`, `u32`, `1..40`, written by `0x0123BA00`)** tracked the real physical zoom ring smoothly across the entire 40-step `$CFG + 0x00722050` focal table:
    - **`1`** (`45.92 mm`, wide baseline) -> **`40`** (`97.83 mm` @ `01:59:09Z seq=20`, tele stop!) -> **`25`** (`~73.1 mm` [`73.07 mm`, `idx=24`] @ `01:59:13Z seq=21`, mid zoom!) -> **`1`** (`45.92 mm` @ `01:59:36Z seq=22`, returned to wide!).
  - **Simultaneous Proof That `0x01A3C250` Is the 22-Step Lens Iris / Aperture Step Code (NOT Zoom Index & NOT Focus-Distance Zone!)**:
    - Disassembly of `0x013621CC` / `0x0132D410` / `0x0132D5F4 -> 0x0132D660 -> 0x0132D784` & `0x0133088C` proves `0x01A3C250` holds the **22-step iris/aperture step code** (`$CFG 0x00720212 = 22`, `0..21` or `+0x1F`-tagged `0x1F..0x34` via `0x0132D444`, indexing `$CFG+0x0073C400 -> $CFG+0x0072230E -> Av*1000 -> F*1000` and driving aperture spherical-aberration focus-shift compensation in `0x0133088C`).
    - In live silicon, `0x01A3C250` stayed **`0x03`** (`0x01A3C254 = 0x00030000`) across the entire focus sweep `rec_dist_mm = 833 -> 843 -> 844 -> 24,367 -> 25,153 -> 25,285 -> 65,535 mm` (completely invariant to focus distance!), and switched to **`0x1F`** (`0 + 0x1F`, `0x01A3C254 = 0x001F0000`) at `01:59:09Z` (`seq=20`, `97.83 mm`, `bis_zoom_idx=40`, `rec_dist_mm=844 mm`) & `01:59:13Z` (`seq=21`, `~73.1 mm`, `bis_zoom_idx=25`, `rec_dist_mm=844 mm`)!
    - Consequently, `v0.4.22`'s `v47_dof.focal_mm` (which prioritized `0x01A3C250` over `0x0181272C`) misreported **`45.9 mm`** when physically zoomed to **`97.83 mm`** and **`48.7 mm`** at `45.92 mm` far focus!
  - **`RecInfo +0x19B0` (`rec_dist_mm`)**: Tracked live focus cleanly across **`833 -> 843 -> 844 -> 24,367 -> 25,153 -> 25,285 -> 65,535 mm (INF)`** (`250`-packet `diag_ext.v47_dof.focus_dist_mm` corpus; the 65 `HWP2` snapshots sampled `{833, 843, 844, 24367, 25153, 65535 mm}`); `cfg_zoom_steps = 40`, `cfg_zoom_zones = 22` (`$CFG 0x00720212` iris step count), 16-pt focal & 16-pt DoF spline matched `2026-12-23` identically.
  - **`cfg_tc_ratio = [1330, 413]` (`$CFG 0x5804 / $CFG 0x5800`)**: Disassembly proves `$CFG 0x5800 = 413` is the GFX100S Circle-of-Confusion constant (`41.3 µm`, consumed by `0x0132FB64`) while `0x0132EEE4` (`$CFG 0x5804 / 0x5800`) is **dead unreferenced code** (0 callers in v2.13) — **NOT** a GF teleconverter multiplier!

### A.4 `Block I8` — Live 3A / `'ECTS'` (`TTBR0[0x2C5]` L2 Walk) & `0x02A95E7C` Zero-Buffer Proof

- **`ae_awb_ok = True` in `65 / 65 (100%)`** snapshots (gated on `ui_mode == 3` with L2 walk of `TTBR0[0x2C5]`):
  - **`ae_meter_hdr[0]` @ `0x2C590B04` == `0x53544345` (`'ECTS'`)** in **`65 / 65`** snapshots (`hdr[1] ∈ {0x7E, 0x7F, 0x85}`, `hdr[2] = 0`, `hdr[3]` live signed EV delta `-340..+560` e.g. `+0x151` / `-0xA6` / `+0x212`, `hdr[4]` signed **`0xFFFFFFB9 (-71) .. 0x00000151 (+337)`** [observed set `{-71, -58, +10, +141, +337}`], `hdr[5] ∈ {0x00000195 (63/65), 0x00000144 (2/65)}`), proving `'ECTS'` sits at **`+0x00` of `0x2C590B04`** (correcting the prior `+0x04` off-by-4 error in `PERIPHERALS_PANEL_FLASH_GPIO.md:613`).
  - **`awb_solved_raw[0..7]` @ `0x2C5B5AD4`**: **`65 / 65` unique live 8-word AWB vectors** (e.g., `seq=14`: `[0x00062186, 0x0007233C, 0x000175F2, 0x0008DE90, 0x000F22FD, 0x001CF03A, 0x001633BC, 0x0017E353]`).
  - **`ae_apex_out[0..3]` @ `0x02A95E7C`**: **`[0, 0, 0, 0]` in `65 / 65` snapshots** (as sampled by the `v0.4.22` captured binary)! Disassembly of `0x0246A154` (`0x0246A1AC..BC`) proved `0x0246A154` **unconditionally executes `memset(0x02A95E7C, 0, 0x48)` on entry** and writes true live solved APEX outputs from `0x02A95D64` into **`*(u32**)0x028CB588 = 0x02FF54C0` (`+0x10..+0x2C`)** at `0x0246D700..0x0246D7C4` (fixed post-capture in `src/camera/pro_hw_probe.c` via `PRO_HWP_FW_AE_APEX_PTR_U32 = 0x028CB588`).

### A.5 Post-`MENU` Live-View State Proof (`eUiModeAct == 4` Across 250 / 250 Packets)

- Across **ALL `250 / 250` packets** of the 20-minute session (`01:55:53Z..02:16:05Z`), `UI_MODE (0x01CBFC98) == 3` and **`eUiModeAct (0x01CBFC9D) == 4` (`UI_MODE_ACT_SETUP_OFF_OK_BEEPON`)**: **`231` packets** in active Live View (`stock_menu = False`, `LAST_SCR_NO ∈ {0x0100, 0x0102, 0x011D}`) and **`19` packets** in Q-menu (`stock_menu = True`, `LAST_SCR_NO = 0x0456`), confirming Hardware Safety Law #2 holds permanently throughout an entire post-menu shooting session.

### A.6 Soft-Sleep S1 Hardware Wake & Zero-Drop Wi-Fi Recovery Proof

- **Soft-Sleep Hardware Wake**: `soft_sleep = {state: 0, enter_cnt: 1, wake_cnt: 1, wake_s1_cnt: 1, last_wake_ev: 7 (KEY_S1), panel_eco_bits: 0x01, deferred_busy: 0, cold_passthrough: 0}` — clean hardware S1 half-press wake from Soft-Sleep with zero shutter errors.
- **Wi-Fi / KASAGO / OTA Reliability Across Soft-Sleep Cycle**:
  - `bg_wifi`: `attempts = 2, connects_ok = 2, sleep_pauses = 1, last_close_reason = 2, link_drops = 0, dhcp_fails = 0, join_fails = 0, open_fails = 0`.
  - `kasago`: **`3,518` TX (`0` drops, `0` cb errors)**, **`2,957` RX alloc (`0` fails, `0` drops)**; `dhd_stats`: **`0` errors across `244,712` ticks**; `ota`: **`294 / 302` sessions OK (`97.4%`, `last_err = 0`)**.

### A.7 Live 102MP 4-Frame RAW Fusion (`v0.4.22`) Benchmark & `v49_autoburst` Observation

- **102MP 4-Frame RAW Multi-Frame Fusion (`lnd_dgo` / `lnd_mmu` / `mfis_timings`)**:
  - `lnd_dgo`: `resolve = 1, map_fail = 0, bypass = 0, swallow = 6, target = 4, mode = 1, last_samples = 103,367,232` (`103.37M` 16-bit Bayer samples).
  - `lnd_mmu`: `passthrough_hits = 18`, **`remap_hits = 162 / unmap_hits = 162`, `reject_hits = 0`** (100% clean `0xDB` TTBR0 remap/unmap pairing!).
  - **`mfis_timings` (RAW `v0.4.22` Telemetry — CRITICAL `Timer7` 10.00 ms WRAPAROUND ERRATA!)**:
    - Raw logged fields: `align_us = 17,487 µs`, `accum_us = 143,972 µs`, `write_us = 63,483 µs`, raw sum = `224,942 µs` (`224.94 ms`), `last_src_pa = 0x0089193980` (`pa_hi = 0`).
    - **CRITICAL BENCHMARK CAVEAT**: The `v0.4.22` captured binary's `lnd_tmr7_us_since(t0)` read `Timer7` (`0xFFF3C348`, 54 MHz down-counter with `reload = 540,000` = **`10.000 ms` period**!) WITHOUT tracking the 10 ms RTOS tick counter (`0x012B7148` / `0x0005C104`), so every measurement strictly computed `elapsed mod 10,000 µs` and **silently dropped `10,000 µs` per wrap** whenever an alignment call or 16 MiB chunk exceeded `10.0 ms`! *(Fixed post-capture in `v0.4.23 S-4`, `custom_patch.py:1364-1398`, combining `tick_10ms` + `Timer7`.)*
    - **Physics Proof**: `143.97 ms` for 2× 102MP 16-bit accumulation (`~1.24 GB` DRAM + scalar C loop) would require **`8.61 GB/s`** on a single 665 MHz Cortex-A7 core — physically impossible (even the dedicated hardware `DMEX` DMA engine runs at `1.97 GB/s`). Do **NOT** treat `224.94 ms` as real wall-clock fusion latency; true `v0.4.22` end-to-end 4F fusion wall-clock is estimated at **`~1.2–2.0 s`** (requiring 10 ms tick + `Timer7` combined timestamps for true wall-clock timing).
  - `mfis`: `stacks = 1, kept = 2, rejected = 2` (`last_reject_reason = 'SAD_BLUR', last_dx = 20, last_dy = 20, sad_before = 13052, sad_after = 12702`).
- **`v0.4.20+` Pipeline Counters (`seq = 82`)**: `a4_dma_mva_hits = 3,195`, `a7_uhs2_polls = 2`, `dvfs peak/rel = 1,140 / 1,140 (rc = 0)`, `eye_fast = 10,552 hits (1,519 locked)`, `v34_fdet = 16,897 accept / 16,769 complete / 121 scene_cuts / 712 lane_switches / 59 fourth_injects`.
- **`v49_autoburst` `key_post(3, 1)` Non-Trigger Real-Silicon Proof & Verified `0xA049` Solution**:
  - `burst = {fires: 6, aborts: 3, completed: 1}`, yet **0 autonomous shots were actually triggered** by `key_post(3, 1)` (`0x0123D2D8`) — user fired manually.
  - **Disassembly Root Cause (`0x0123D2D8` vs `hw_key_scan_task` `0x0123E71C` [loop `0x0123E74C`])**: `slot[4]` (S1, `0x01812844`) and `slot[5]` (S2, `0x01812864`) are `type = 0x400` hardware-polled shutter switches. Calling `key_post(3, 1)` latches `slot[4]+0x19 = 1` and posts S1+S2, but on the very next `key_scan` tick (~10 ms) hardware polling reads physical S1=0/S2=0 and immediately emits **`key_post(2, 0)` (S1 release)**, cancelling capture!
  - **Clean Programmatic Shutter Path (Disassembly-Verified `v0.4.23`)**: Post **`ui_post_event(0xA049, 0)` (`0x0115A664`)** -> `0x01F51394` [site `0x01F54450`] sets `SM 0x46` (`cur_state` @ `0x02D6A898`, `cur_event` @ `0x02DC6E3C`) `ev=0xCD` -> `0x0201278C` -> **`0x020C7A98()`** pushes 4 `PriorityEvf` events (`sub=0x100`) via `0x02126778`, bypassing `[0x01CBF500]` mutation and `key_scan` cancellation (`0x02120304 -> 0x0211F354`, deferring S2 in `st=7` `0x01FBE768 -> 0x02125F50` and firing `0x020B9B58` `ui_state_post(0x8A)` on `st=13`!). (Fujifilm's BLE remote shutter latch `0x0123E5D8` -> `*(u8*)0x01879F73` polled via `0x0123E5F8` / `slot[50]` also bypasses `slot[4]`/`slot[5]` GPIO cancellation.)
  - **Stock symbol clarification for the two preceding annotations.** `0x0123E71C` initializes keys. `0x0123E74C` starts lookups. The registered scan callback is `0x0123DE7C`. Kind 4 requires stable state 1 and rows 4/5 have threshold 2, so there is no fixed next-tick release guarantee. BLE samples the latch on rows 50 and 51. `0x0211F354` accepts subcodes `0x100..0x1B0` in steps of `0x10` for IDs `1..0x5FFF`. `0x02120304` also accepts `[0x01CBEFC0] == 2` and can skip the key update. Queue admission and S2 deferral remain conditional. Pseudo-C ref: [`docs/pseudo_c_v213/z4_lcdc1_osd_ui_keys/`](../pseudo_c_v213/z4_lcdc1_osd_ui_keys/) · [`docs/pseudo_c_v213/z17_drive_bkt_interval_pano/`](../pseudo_c_v213/z17_drive_bkt_interval_pano/)

### A.8 Additional `2026-12-24` `Block I1..I9` Environmental & Register Deltas

- **Thermal & Battery (`01:55:53Z..02:16:05Z`)**: `TSENS = 41.375..49.75 °C`, `exte_cal = 26.485..33.844 °C`, battery **`66% (21 °C) -> 51% (26 °C)`** across all 250 `hello` packets (`66% -> 52%` across the 65 `HWP2` snapshots).
- **Top-LCD Shutter Speed Encoding**: `dotlcd_ss_out` (`0x01C74114`) = **`-400`** in `SS 4.0"` Live View (`dotlcd_exp_sts_out = 1` in **`65 / 65`** snapshots), proving negative values in `0x01C74114` are **signed centiseconds (`-400` = `4.00 s`)**, matching `SHOOTING_MODES_GUI_AND_BOOT.md` §1.5 (correcting the prior `"-4.0 EV dark floor"` error in `ERROR_CATALOG.md` & `STRUCT_OFFSETS.md`).
- **Live 12-Ch SAR ADC Bounds**: `Ch0 2005..2508`, `Ch1 13..23`, `Ch2 17..21`, `Ch3 3373..4088`, `Ch4 4076..4084`, `Ch5 803..806` (C1 dial), `Ch6 4083..4090`, `Ch7 135..3609`, `Ch8 1785..2139`, `Ch9 1566..4089`, `Ch10 2374..2680`, `Ch11 85..3599`.
- **Live PMU / DRAM Combos**: `PMU ∈ {0x0003C01C (n=51), 0x0003C03C (n=12), 0x0003E01C (n=1), 0x0003E03C (n=1)}`; `DRAM/TTBR0 ∈ {mode 1 / 0x1 / 2304 MiB (n=44), mode 4 / 0x3 / 4096 MiB (n=13), mode 2 / 0x3 / 4096 MiB (n=6), mode 3 / 0xF / 4096 MiB (n=2)}`.
- **Display/Eye Combos**: Rear LCD (`phy=4, pll12=[0,1,1]`) with `eye=2` (`n=49`) & `eye=1` (`n=6`); EVF (`phy=2, pll12=[1,1,1]`) with `eye=1` (`n=6`) & `eye=2` (`n=4`).


---

## Real-Silicon Verified Benchmarks & Endurance (`v0.5.0-s5` .. `v0.6.0-s2b`, 2026-12-28)

Rig: Live GFX100S (v2.13 base, GF 45mm f/2.8, physical switch `C` = `AF-C(单点)`, 16-bit RAW, USB-C PD `usbc_pd=True`, phone hotspot).

### 1. Endurance, Power, Thermal & Wireless OTA Record
- **Continuous Uptime**: **`30,845 s` (`8.57 hours`) ZERO reboot**, **`dlog_fault_count = 0`**, across **5 consecutive wireless HOTSWAPs** (`Slot A <-> Slot B`, `Gen 6`, ~18.5 s per HOTSWAP) + **1 wireless `SD_OTA`** (`v0.5.0-s5` probe persisted to SD card).
- **Thermal & Battery under USB-C PD + Full-Black `DESK_STANDBY` (`op=6, arg0=1`)**: `batt = 88% / 26°C`, `die = 61.3°C` (strict test redline: `die <= 68°C`; always restore `DESK_STANDBY=ON` after every HIL batch).
- **USB-C PD 20 s Fast Wi-Fi Reconnect (`v0.6.0-s2b`)**: Verified on real hardware after ~15 min phone hotspot disconnect — reconnected within **~1 s** of hotspot return (previously >2 min).

### 2. Measured Performance Progression (Real Silicon HIL)
| Subsystem / Benchmark | `v0.5.0-s4/s5` | `v0.6.0-p2` / `s2a` | `v0.6.0-s2b` (`a4c13d6`) | Notes / Next Lever |
|---|---|---|---|---|
| **Playback 102MP RAF 4/4 flip @ 600 ms** | `153.9 ms` p50 (L) / `123.8 ms` (R) | **`143.3 ms` p50 (`122.9 ms` min)**, `PB_A1_HIT=0` | `143.3 ms` p50 (`1,635,683 B` exact) | Crack `PB_HALF_CONTEXT` bit 0 (`LR`) + `PB_REDEC` -> target `~80–95 ms` |
| **Playback rapid 250/350 ms flip** | Drops in `SM55==13` | `aux[4]=0x48D000` (`SM55==13`) | `400 ms` `0xA0B6` defer beat by `700 ms` settle | `900 ms` defer + `pb_step_q` 1-slot coalesce (`v0.6.0-s2c`) |
| **4F 16-bit HH IS compute** | `3,398 ms` (`s4`) / `3,143.5 ms` (`s5`) | — | — | `u32` accum `413 MB` |
| **2F 16-bit Fusion total (`u32_alloc=0`)** | — | `1,428.6 ms` (`align 6.9 + accum 308.4 + write 1,113.4`) | **`1,375.1 ms`** (`align 7.1 + accum 301.0 + write 1,067.1`, `eye_stk_free=1,204 B`) | **3.1× BW gap** vs HIL #54 (`1.81 GB/s`) -> 64-row work-stealing + 32B/64B burst + fused tile (`v0.6.0-s2c`) |
| **102MP 16-bit 4-core CPU copy (`HIL #54`)** | — | — | **`228.22 ms` (`1.81 GB/s`)**, `wait_ms=118.0 ms` (51.7%!) | Proves 4-core CPU 32B copy beats `img_dma_copy_pa` (`291–308 ms`) |
| **AF-C stationary single-point (`HIL #19`)** | `p50=20.8 ms, p95=174.2 ms` (Core 0) | `TSK_CALC` Core-2 fix verified | — | **Discipline**: NEVER cite stationary already-in-focus `20 ms` as real near↔far AF speed! |

### 3. Operational HIL Pitfalls (Avoid Repeating)
- **Transient `HIL_ST_ERR_BUSY (3)`** (`HIL #48/#50/#51`): occurs when `sdlog` flush or UI transition coincides with HIL submission; always check `last_hil_ack` inside HIL loops to fail-fast instead of waiting 60 s.
- **OTA Hub API**: HTTPS on `https://127.0.0.1:<web_port>/api/{status,queue}` with `X-OTA-Token` from `./config.json` (self-signed TLS).
- **Remote Safety**: NEVER send menu `0x7d8=1` (`BG WI-FI OFF`) remotely!


### 4. `v0.6.0-s2c2` Real-Silicon Breakthroughs (`HIL #63–#73`, 2026-12-28)
- **Playback `SM55 == 13` 24/24 Zero-Drop Rapid Flip (`HIL #64–#66`)**:
  - `PLAY_SM55_13_8x350ms`: **8/8** (`p50 = 144.0 ms`, `hit = 7/8`, `faults = 0`).
  - `PLAY_SM55_13_8x250ms_REV`: **8/8** (`min = 133.6 ms, p50 = 144.2 ms`, `hit = 6/8`, `faults = 0`).
  - `PLAY_SM55_13_8x250ms_FWD`: **8/8** (`p50 = 144.2 ms, p95 = 153.2 ms`, **`hit = 8/8` (100%)**, `faults = 0`).
  - Crucial silicon lesson (`HIL #57`, `aux[4] = 0x8048D001`): `*(u8*)0x01CC2847 == 1` is steady-state in single Playback — NEVER use it alone as a busy predicate!
- **Playback `PB_HALF_CONTEXT` bit 0 Cracked on Silicon (`HIL #67`, `PLAY_RET_REC_LR`)**:
  - Exact live caller: **`LR = 0x0433CD20`** (`FUNC 0x0433CB94`, `src = 0x2E55A000` Slot 0, **`dst = 0x2B3A2000`**, `*(u8*)(0x03BA79DC+0x3D) = 1`, `+0x11=0, +0x25=0, +0x3C=0`), calling `0x04340B04 -> 0x0433139C` directly!
- **2F 16-bit Fusion Bandwidth Breakthrough (`HIL #71–#72`, `u32_alloc = 0, eye_stk_free = 1,324 B, faults = 0`)**:
  - **F0 CPU-Private 4-core dynamic copy (`accum_us`)**: **`189.0–196.9 ms` (`2.19 GB/s`!)**, beating `301 ms` DMA by **`-112 ms` (`1.59×`)**; 4-core barrier wait dropped from **`118.0 ms` -> `15.8–24.7 ms`** (`C0=170.8, C1=184.4, C3=176.0, C2=174.7 ms`).
  - **F1 32B Burst + 64-row Work-Stealing + 5-barrier fused `inv -> ag4 -> clean` (`write_us`, `dx=0, dy=0`)**: **`892.3 ms`** (including ALL `DCIMVAC`+`DCCMVAC` previously outside `write_us`!) -> **total 2F 16-bit compute = `1,095.6 ms` (`-280 ms` vs `s2b` `1,375.1 ms`, `-333 ms` vs `s2a` `1,428.6 ms`)**! 4-core barrier wait dropped from **`>409.5 ms` SAT -> `48.0 ms` (5.4%)** (`C0=803.6, C1=863.3, C3=807.9, C2=844.1 ms`).
  - **A/B proof on `dy=8` (`HIL #72`)**: non-tiled static 2-Phase Halo fell back to `42` dispatches with **`wait = 555.7 ms`** (`write_us = 1,595.8 ms`, `C1=1,473.9 ms` vs `C2=930.7 ms`), proving dynamic work-stealing + tiled fusion saved >`500 ms` of barrier straggling!


### 5. `v0.6.0-s2d2` Real-Silicon Breakthroughs (`HIL #83–#91`, 2026-12-28)
- **2F 16-bit Fusion Breaks Sub-1-Second Barrier (`HIL #89`, `kept=2, dx=0, dy=0, 16-bit, u32_alloc=0, eye_stk_free=1,324 B, faults=0`)**:
  - `align_us = 7.26 ms`
  - **`accum_us` (F0 CPU-Private 4-core copy)**: **`187.15 ms` (`2.21 GB/s`, `wait = 12.96 ms`)**!
  - **`write_us` (F1 zero-stack `mfis_ag4` + 16-row L2 subgroup + 5-barrier fused `inv->ag4->clean`)**: **`655.91 ms` (`-236.4 ms / -26.5%` vs `s2c2` `892.3 ms`; `C0=544.6, C1=654.1, C3=587.1, C2=573.5 ms`, `wait = 82.2 ms`)**!
  - **Total 2F 16-bit compute**: **`850.3 ms` (0.85 s! `-40.5%` vs `s2a` `1,428.6 ms`, `3.70×` faster than 4F `3,143.5 ms`)**!
- **Handheld Shifted `dy = -20` Breakthrough (`HIL #90`, `dx=-2, dy=-20, kept=2`)**:
  - New race-free halo-snapshot 64-row work-stealing cut dispatches from `42 -> 14`, barrier wait from **`555.7 ms -> 190.5 ms`**, and `write_us` from **`1,595.8 ms` (`dy=8`) -> `1,134.8 ms` (`dy=-20`, `-461 ms` even on 2.5× larger shift!)**.
- **Dark High-ISO `SAD_BLUR` Fix (`HIL #80/#81` -> `HIL #89/#90`)**:
  - `HIL #80/#81` proved 16-bit dark high-ISO static scenes (`dx=0, dy=0`, `sad_after=12,676, ref_contrast=12,591`) tripped false `SAD_BLUR` under `noise=4096`. Raising 16-bit `noise` floor to `8192` (`2*noise = 1,024 ADU = 1.56% FS`) restored `2/2 kept=2` in dark scenes while passing all `blur`/`defocus`/`unrelated scene` host tests.
- **Playback `JDEC 1/2` Progress (`HIL #84–#88`)**:
  - `27/27` rapid flips (`350 ms` + `250 ms` REV/FWD) ZERO drops, `0 faults`, `min = 124.9 ms, p50 = 143.6 ms`.
  - Flipping `0xFFF4A200` bit 0 to **ACTIVE-LOW** (`1` = unplugged, `0` = plugged) cleared `PB_HALF_HDMI (3)` -> advanced directly to final gate `PB_HALF_CROP (8)` (`aux[4] = 0x0803`)!


### 6. `v0.6.0-s2d3` Real-Silicon Milestone — `JDEC 1/2` Active, Sub-100 ms 102MP RAF Playback (`HIL #95–#101`, 2026-12-28)
- **Hardware `JDEC 1/2` (`2000 × 1500`) Confirmed Active on Real Silicon (`faults = 0`)**:
  - `PLAY_JDEC_HALF_DIAG` (`HIL #99`): **`written = 6,000,000 B`** exact (`2000 × 1500 × 2`), **`min = 80.65 ms, p50 = 80.65 ms, max = 88.93 ms`**!
  - `PLAY_RET_REC` (`HIL #100`): **`aux[4] = 0x0C03` (`PB_HALF_ACTIVE = 12`)**, `99.03 ms`!
  - **27/27 Rapid-Flip Stress (`HIL #96–#98`, `SM55 == 13`, 0 drops)**:
    * `8× @ 350 ms`: **8/8**, `min = 100.1 ms, p50 = 100.2 ms` (`-43.4 ms / -30.2%` vs `143.6 ms`!).
    * `8× @ 250 ms` REV: **8/8**, `min = 100.2 ms, p50 = 100.5 ms, p95 = 119.1 ms`, `hit = 7/8`.
    * `8× @ 250 ms` FWD: **8/8**, **`min = 99.3 ms, p50 = 100.3 ms, p95 = 100.6 ms`**, `hit = 7/8` (near-zero jitter!).
- **Root unlock (`HIL #93`)**: `4000 × 3000` RAF `PB_FRAME (0x03BA2C34)` has `pad_bottom (+0x16) = 8` (MCU 16-row alignment `3000 -> 3008`), ignored by `0x0433B874`/`0x04340B04`; allowing `pad_bottom <= 15u` unlocked `PB_HALF_ACTIVE`.


### 7. `v0.6.0-s2e` / `s2f` / `s2f2` Real-Silicon Milestones — **`526.4 ms` (`0.526 s`) 102MP 16-bit 2F Fusion & `92/92` 100 ms / 80 ms Playback (`2026-12-28..29`)**
- **Playback Ultra (`v0.6.0-s2e`/`s2f`/`s2f2`, `faults = 0`)**:
  - `100 ms` (`10 fps`): **`48/48` zero drops**, **`100%` steady-state prefetch hit** (`16/16 FWD p50=104.1 ms, p95=104.8 ms`; `16/16 REV p50=101.7 ms`; `16/16 FWD2 p50=101.8 ms`), `0x29000` tail-read dedup saved exact `167,936 B`/RAF (`1,657,650 -> 1,489,714 B`).
  - `80 ms` (`12.5 fps`): **`32/32` zero drops** (`16/16 FWD min=83.6 ms, p50=103.6 ms`; `16/16 REV min=81.2 ms, p50=101.3 ms`). Total **`92/92` zero drops** across `80/100/250 ms`!
- **0 dB Pure Electronic Shutter (`DESK 4/5`) & Live `$CFG` Dump (`DESK 6`)**:
  - Proved pure ES (`in_shutter_type == 1`, `bkup_05E1 == 1`, `manner == 1`, `evol == 0`, `beeps = [2,2,2,2]`) shoots **genuine 16-bit RAW** (`depth=16, 103,367,232 samples`, `0x05E6` polarity `0=16-bit, 1=14-bit`) with clean `DESK 5` restore (`in_sht=4, bk_05E1=3`).
  - Dumped 39 × 16 B live `$CFG` (`0x04E08000`) blocks with 0 hooks (`0x10004=0`, `0x10009=0xFF`, `0x10056/57=[0,0]`, `0x11315=5`, `0x1135C..66=5`, `0x81C2=5`, `0x81B6=20`, `0x7EB7=15`). **Hardware Safety Law**: ROM proof (`v060_af_tuning_plan.md`) proved `0x04E08000` can be committed back to NOR (`[0x03500000, 0x03D00000)`) via `0x0129D8AC` (`0x02189370` on POWER/APO) — **NEVER mutate `$CFG` RAM directly!**
- **Zero-Copy F0 Pool `0x1B` Swap + `mfis_ag4_rev` (`v0.6.0-s2f2`, `ba2bab0`, Auto 3200 low-ISO, `faults = 0`, `eye_free = 2,568 B`)**:
  - **`LOWISO_2F #1` (`dx=0, dy=0, ghost_pct=0%`)**: **`total = 526.37 ms` (`0.526 s`!!)** = `align 6.85 ms` + **`accum 0.00 ms` (Zero-Copy F0!)** + **`write 519.52 ms`** (`wait = 15.7 ms`, 4 cores `[506.6, 504.4, 502.7, 504.8] ms` = 99.6% balance; `shot_to_ready = 2,980 ms`!).
  - **`LOWISO_2F #3` (`dx=0, dy=0, ghost_pct=0%`)**: **`total = 528.21 ms` (`0.528 s`!!)** (`align 6.80 + accum 0.00 + write 521.41`, `wait = 23.7 ms`, `shot_to_ready = 3,032 ms`).
  - **`LOWISO_2F #2` (`dx=-2, dy=+2, ghost_pct=0%`)**: **`total = 897.25 ms` (`0.897 s`!!)** (`align 7.38 + accum 0.00 + write 889.87`, `wait = 305.4 ms`, `cores = [682.6, 825.0, 709.0, 585.2] ms`, `-452 ms` faster than `s2d2` `1,349 ms`!). Note: `wait = 305.4 ms` comes from coarse `256`-row shift zones (`7` zones / 4 cores = `2,2,2,1` imbalance); `128`-row zones will cut shifted `dy != 0` down to `~600–650 ms`.
  - **6.0× faster than 4F (`3,143.5 ms -> 526.4 ms`) and -38% faster than `v0.6.0-s2d3` (`850.3 ms -> 526.4 ms`)!**


### 8. `v0.6.0-s2f3` (`64830d7`) Real-Silicon Milestone — **First Sub-500 ms Write (`506.14 ms` Total) 102MP 16-bit 2F Fusion (`2026-12-29`)**
- **HOTSWAP OTA Live Deployment (`Slot B Gen 2 -> Slot A Gen 3`, `33.1 s`, `0 faults`, 100% 616-word SD ABI parity with `v0.5.0-s5`)**:
  - Changes: `128`-row shifted SMP work-stealing zones (`PRO_LND_SHIFT_ZONE_LOG2 = 7u`, Pool `0x24` worst-case `20.25 MB < 24.00 MB`, `3.75 MB` free) + 8-instruction per-pair fast bypass inside `MFIS_PAIR` (`ip` preserved across heavy blends via `r5` scratch, `+12 B` per kernel, `+24 B/slot` -> `347,518 B`, Gemini Neon High blind audit `APPROVE` 0 P0/0 P1/0 P2).
- **4/4 Silent 0 dB Pure ES 16-bit 2F Captures (`./artifacts/v060_s2f3_silicon_2f.json`, Auto 3200, `faults = 0`, `die = 56.5–57.3°C`, `DESK 5` restored cleanly to `in_sht=4, bk_05E1=3`, parked in `DESK_STANDBY` `54.3°C`)**:
  - **Run #2 (NEW ALL-TIME RECORD)**: **`total = 506.14 ms` (`0.506 s`!)** = `align 6.50 ms` + `accum 0.00 ms` + **`write 499.64 ms` (FIRST SUB-500 ms 102MP 16-bit 2F RESOLVE ON REAL SILICON!)**, 4 cores `[459.8, 491.7, 483.4, 485.5] ms`, `wait = 14.6 ms`, `depth = 16`, `u32 = 0`, `samples = 103,367,232`, `eye_free = 1,220 B`, `reccont_free = 1,120 B`.
  - **Runs #1 / #3 / #4**: `542.26 ms` (`write 536.36`), `543.25 ms` (`write 537.34`), `539.87 ms` (`write 533.98`), all `dx=0, dy=0`, `0 faults`.
  - *(Note: stationary desk placement gave `dx=0, dy=0` on all 4 runs; handheld `dy != 0` 128-row barrier wait improvement & high-ISO `6-11%` ghost miss-path speedup remain ready for handheld/dark testing when user is free.)*


### 9. `v0.6.0-s3` (`d49e9a3`) `SD_OTA` Cold Boot & First 29-Probe Real-Silicon Capture (`2026-12-29`)
- **Operational Law — `SD_OTA` Requires `DESK_OFF` (`op=6, arg0=0`)**:
  - Attempting wireless `SD_OTA` while parked in `DESK_STANDBY` (`op=6, arg0=1`) returned `GXO1_ERR_SD_OPEN (5)`. Waking via `DESK_OFF` (`op=6, arg0=0`) first allowed **`SD_OTA` of `v0.6.0-s3_stills_pro` (`645` words, `351,884 B`)** to complete cleanly in **`18.2 s`** (`ota_sd_writes=1`, `ota_last_err=OK`, `dlog_fault_count=0`, `batt=83%/26°C`), followed by clean `DESK_ON` re-park (`54.1°C`).
- **First Cold Boot on `v0.6.0-s3` (`Slot A Gen 1`, `dlog_fault_count = 0`, `batt = 82%/26°C`, `usbc_pd = True`)**:
  - Immediate boot `DESK 2` (`0xFFFF`) summary: `head = 3,772`, `exposure = 0x0042_09D1` (`[1,6]` = `2,513` hits), `af = 0x1009_04EB` (`[14,17,26]` = `1,259` hits), `drops = 0`.
  - **First Silent 0 dB Pure ES Single-Shot Passive Trace (`DESK 4` -> `DESK 3` -> `CAPTURE arg0=0` -> `DESK 5` -> `DESK 1`, `0 faults`, `die = 55.3°C`)**:
    * **`recbf_optd = 0x00F9_0014` (`20` hits, `0` drops)**: proved **ON REAL SILICON** that BOTH Option D anchors **`[27]` `0x022D39F8` (`reccf_init_burst_target`)** AND **`[28]` `0x022DA5DC` (`RECBF` enqueue `0x022F2C6C`)** + `[8]` (`0x022CE0BC`) + `[11..13]` (`0x022FA5E4 / 0x022FA6F4 / 0x022FA7E0`) + Dark-AF `[20]` (`0x023C080C`) fire cleanly on a standard Pure-RAW single capture!
    * **Real-Silicon Ring Wrap Catch**: High-frequency `60–120 Hz` Live View `[1,6,14,17,26]` probes wrap the shared 64-entry `S3` ring within `~0.5 s` after a shot (`head = 2,612 -> 7,087`), motivating `v0.6.0-s4`'s dedicated **16-entry sticky `RECBF/Option-D` trace ring** via `DESK 7` (`0x1000..0x100F`, `0x9000..0x900F`, `0x1FFF`).
    * **ROM Proof (Neon High + GPT `xhigh`)**: Script **`0x18`** (`0x022EB32C`, `0x02740844[0x18] -> 0x02740AD8 = {0x16, 0x7b, 0x7c}`, descriptor `0x0273A280`, `dst_qid = 0x17`) is the sole `RECBF` script executing stage `0x16` (`0x022F7B08`); all other 33+ scripts at `0x022DA5DC` must pass through passively. Cross-task Core-0 `0x022F2C6C` replay is ROM-verified safe (`0x012B6C9C` uses non-blocking `pget_mpf`/`psnd_dtq`, and `TSK_RECBKFRM` never inspects `src_tid`).


### 10. `v0.6.0-s4c` (`4db7ee1`) & `v0.6.0-s4d` (`5215f59`) Real-Silicon Milestones — **`1.01 s` Turbo-HIL**, **First-Ever Single-Press Option-A 102MP 16-bit 2F Fusion**, and **Real-World Hands-On Playback Telemetry (`2026-12-29`)**
- **Turbo-HIL USB-C PD Heartbeat (`v0.6.0-s4c`, `4db7ee1`, `Slot B Gen 2`, `0 faults`)**:
  - On USB-C PD (`gfx_pro_stills_hil_usbc_pd()`): `50 ms` (`1` tick) immediate HIL result return, `300 ms` (`6` ticks) during 10 s active HIL burst, `2.0 s` (`40` ticks) idle/standby (battery unplugged unchanged `10–15 s`).
  - Live verified: 4 consecutive `DESK 7` round-trips = **`[2.26, 1.30, 1.01, 2.00] s`** (`12–18×` faster than original `18 s`).
- **Option D Redline (`v0.6.0-s4b` Hang Forensic -> Option A Solution)**:
  - **NEVER** overwrite `*(u32*)0x038EEE04 = 2` on Single-Shot (`drive == 0`): Single-Shot enters `RECCF SM[5]` (`SEND_1158`), where `RECCONT` only allocates 1 parameter handle (`0x039954EC[1] == NULL`). Writing `2` deadlocks `RECCF <-> RECCONT` (`0x023162CC(NULL)`) and hangs with black screen + solid red LED.
  - **Pool `0x1B` `sub` Law**: Stock Pool `0x1B` entries ALWAYS have `e->sub == 1` (or `2`), NEVER `0` (`0x022CB050..C0`, `0x022CB37C..9C`, `0x022F42B0`).
  - **Compaction `RECR_MEM_CHK_ERR (0x901D)` Guard**: `0x022921D8..F4` compacts `0x0399FBD0` in 4 non-atomic `LDM`/`STM` bursts; always snapshot `meta0` & `alloc` once, emit `__atomic_thread_fence(__ATOMIC_ACQUIRE)` (`DMB ISH`), and pre-validate both `a`/`y` descriptors + job keys BEFORE calling `0x022918AC` (`resolve_raw_in`).
- **First-Ever Real-Silicon Single-Press Option-A 102MP 16-bit 2F Fusion (`v0.6.0-s4d`, `5215f59`, `Slot A Gen 3`, 0 dB Pure ES, `./artifacts/v060_s4/v060_s4d_silicon_optiona.json`, `0 faults`)**:
  - **Step 1 (`DESK 7 arg1=3`, `EXP_ONLY`)**: `CAPTURE(0) st=0`, `elapsed=4.31 s`, `splits=15`, `f0_wins=1`, `die=60.0°C`, `0 faults`.
  - **Step 2 (`DESK 7 arg1=4`, `DEFER_ONLY`)**: `CAPTURE(0) st=0`, `elapsed=5.45 s`, `defers=1, timeouts=1, f0_wins=2`, `die=60.6°C`, `0 faults` (proved `SCRIPT 0x18` defer + `1.5 s` `optd_tick()` timeout replay saves genuine untouched F0!).
  - **Step 3A (`DESK 7 arg1=1`, `AUTO_1S_IS`)**: `CAPTURE(0) st=0`, `elapsed=4.18 s`, **`phase=3 (DONE_F1)`, `f1_wins=1`**, `last_src_pa=0x1_00193980`, **`write_us=1,093.3 ms`** (`ag=1 + clean_out=1`), `die=61.5°C`, **`0 faults`**! Single stock shutter press (`drive == 0`, zero extra user ops) deferred F0, fired `post(0xA049, 0)` for F1, resolved F0 via `DMB ISH` + `resolve_raw_in()`, fused 102MP 16-bit 4-core anti-ghosted pair, cancelled F0 duplicate, and wrote 1 fused 16-bit RAF!
  - **Step 3B (`DESK 7 arg1=2`, `AUTO_HDR16`)**: `defers=3, timeouts=1 (no timeout), f0_wins=3`, `die=61.2°C`, `0 faults`. Sticky ring `[0..15]` proved F1 (`0x7fb07680`) arrived on time and entered `lnd_native_pair()`, was cleanly vetoed by `gfx_pro_hdr16_align` on dim low-contrast indoor scene, cancelled F1 cleanly (no `site=12` SD write), and replayed/saved untouched F0 (`0x7fb00000`, `136.1 MB` compressed).
- **Real-World Hands-On Playback Session (`v0.6.0-s4c`, `05:43:54Z..05:46:51Z`, `350` receives, `./artifacts/v060_pb_v3/pb_v3_diag_input.md`)**:
  - **INFO + Histogram (`scr=0x0506`) & Held Focus Stick (`scr=0x0300`)**: `last_total_ms` = `79..104 ms` (`io=34ms`, `jdec div=1=32.2ms`, `resz+axi=36.9ms` -> `us_axi_copy ~34 ms`!), YET wall-clock flip rate was **`2.22 fps` (`450 ms/f`, `0x0506`)** and **`2.05 fps` (`487 ms/f`, `0x0300` hold)** with `cancel=0` (`~350–385 ms` dead gap after `RESZ`!).
  - **3rd Unhooked Select Handler (`0x01F7D9F4`, `slr=0x01f7db68`)**: Fires during rapid taps on `scr=0x0300`, still has unpatched `movne r3, #0x2f` at `0x01F7DB48`, is unhooked by `v425_pb_select`, and ran with `pyramid_skipped=false`! Grid handler `0x01F7CE88` (`slr=0x01f7cfe4`) also has unpatched `0x2f` at `0x01F7CFC4`.
  - **9-Grid & 100-Grid (`scr=0x030a`)**: `hit` stayed `150 -> 150` (`0` prefetch hits across 60 grid ops; only `36` prefetches in `34 s` due to `100 ms` wait + `50 ms` 20Hz 1-tile/tick without callback chaining + hardcoded `page=9`), while `arena_b_hits` hit `1023` on revisits.
  - **All-Format Gap (`JPG` at `05:45:34` & `05:45:59`)**: `last_file_type=JPG` got `div=0, a1_hit=false, a2_hit=false` because `pro_pb_a7r6.c:922, 3439` hardcoded `file_type == PRO_PB_FTYPE_RAF && 4000×3000`.


### 11. `v0.6.0-s5a/s5b` (`3ce4c2c`), `v0.7.0` (`f49d731`) & `v0.7.0-s1` (`3ac0d0e`) Real-Silicon Telemetry & Hard-Won ROM Laws (`2026-12-29`)
- **Playback Ultra v3 Phase A (`v0.6.0-s5a`, `39ffbe0`, `Slot B Gen 4`, `0 faults`)**:
  - `PLAY 12x@100ms FWD` (`scr=0x0506`): **`12/12`, `min=93.68 ms, p50=94.28 ms`** (`-10 ms` faster than `104 ms`; `io=25.3 ms, jdec=32.2 ms, resz_axi=27.5 ms, fl=0xfd`). `12x@80ms REV`: `12/12`, `min=90.77 ms, p50=104.78 ms`, `0 faults`.
  - **All-Format Non-4:3 Aspect Laws (`v0.6.0-s5b`, `3ce4c2c`, Neon High blind-audit proven)**:
    * Stock `0x043411B8..E0` offsets `req->dst_addr = base + 2*(top*stride + left)` inside `0x2B3A2000`/`0x2C482000` for non-4:3 aspects (`3:2, 16:9, 1:1, 65:24`); `gfx_pro_pb_half_resz()` MUST validate framebuffer bounds rather than exact base equality!
    * `f->aspect == 1` triggers retroactive cropping in `0x04340C68` AFTER JDEC `div=1/2` -> MUST veto `f->aspect == 1` (while admitting `aspect == 0, 2, ...`).
- **Option A Fast-Path & Dynamic HDR16 (`v0.6.0-s4e/s5b`, `Slot A Gen 5`, `./artifacts/v060_s4/v060_s4e_silicon_fast_hdr16.json`, `0 faults`)**:
  - **`AUTO_1S_IS`**: `phase=3 (DONE_F1), f1_wins=1, kept=2, dx=0, dy=0, is_16b=True, align=9.97 ms`, **`write_us = 843.5 ms` (`-250 ms` faster than `1,093.3 ms`!)**, 4-core balanced `[794.4, 840.7, 809.1, 807.8] ms`, cache clean `35.5 ms` (`612 MB` DRAM traffic -> `~726 MB/s` sustained, at HW bandwidth ceiling!).
  - **`AUTO_HDR16`**: exact **`2.00 EV` measured (`f0_gain_q8=256, f1_gain_q8=1024`)**, `align=7.41 ms`, safe F0 fallback on dim indoor desk (`b < 32` noise floor), `0 faults`.
  - **`H3372` Sign Law**: `0x02322BA8` emits `0x9650 = -(D + H3372)/100`; underexposed HDR16 F1 MUST use **`H3372 += delta`** (NOT `-=`).
- **Live Silicon `$CFG` Reads via Silent `DESK 6` (`0 faults`, zero wake)**:
  - **16-bit ES Pre-Clear**: `$CFG[0x3258..0x325F] = 0x22C4` (**`8,900` lines** = `364.41 ms`), `$CFG_s16[0x3381] = 0xFED3` (**`-301`** = `8 s`).
  - **UHS-II `2L-HD` (`HD312`)**: `$CFG[0x10E0] = 0x00` (auto), `$CFG[0x112F] = 0x01` (Read 2L-HD ON), `$CFG[0x1132] = 0x01` (Write 2L-HD ON).
- **`v0.7.0` (`f49d731`, `655` words) Cold Boot & First Real-Silicon Run (`./artifacts/v070_x2d2_leapfrog/v070_silicon_verify.json`, `Slot A Gen 1`, `0 faults`)**:
  - Cold-boot health: `dlog_fault_count = 0`, `reccont_free = 1,424 B`, `face_free = 1,524 B`, `die <= 57.6°C`, `batt = 79%/26°C`.
  - 3× Silent 16-bit ES Single-Shots: `st=0`, `cap = [2.88, 2.76, 2.70] s` (incl. V60 SD write), `0 faults`.
  - 5× Silent AF (`OP_AFC`): `5/5`, `min=1.3 ms, p50=149.5 ms, max=337.0 ms, aux=[2,5,5,0,0]`, `0 faults`.
  - `PLAY fwd_12x_100ms` (`scr=0x0300`): `12/12`, `min=110.58 ms, p50=120.69 ms`, `0 faults`.
  - **CRITICAL REAL-SILICON LAW — `SM7B == 3` Hang Fix (`v0.7.0-s1`, `3ac0d0e`)**:
    * Immediately after `fwd_12x_100ms` finished, subsequent `PLAY` calls timed out with **`aux[4] = 0x48d031` (`SM7B = 0x02D6A902 == 3`)**.
    * **Root cause (ROM `0x01F751CC` & `0x01F67D38`)**: `gfx_v070_hist_refresh()` invoked `0x021124C8()` (`UI_EXE 0x194` -> `*(u16*)0x01CBF020 = 0x194`) + `0x01F67638()` inside `gfx_stills_ui_event_hook` and returned early BEFORE `0x01F751CC` could call `0x01158C54(0,0,0,0,0)` to clear `0x01CBF020`! When `0x8029` arrived, `0x01F67D38` checked `*(u16*)0x01CBF020 == 0x194` FIRST and never reached `0x8029`, hanging `SM7B = 3` permanently (and persisting in stock RAM across HOTSWAP!).
    * **Rule**: ALWAYS dispatch deferred `UI_EXE = 0x194` (`0x021124C8()`) through parent **`SM 0x4C` (`0x01F58768()`)** (NOT `SM 0x7B` `0x01F67638()` directly!) and then call `0x01158C54(0,0,0,0,0)` to clear `0x01CBF020`! Calling `0x01F67638()` directly leaves `SM 0x4C (0x02D6A8A4) == 0` instead of `0x0E` (`0x0204F214`), so `0x8029` is dropped and `SM 0x7B = 3 / SM 0x7D = 1` hangs permanently! Gate `gfx_v070_hist_ready()` on `*(u16*)0x02D6A8A4 == 0` too.
- **`v0.7.1-s1` (`09f4a7d`, `658` words, `Slot B Gen 2`, `./artifacts/v070_x2d2_leapfrog/v071_s1_silicon_verify.json`, `0 faults`)**:
  - **Cold Boot (`v0.7.1` Slot A Gen 1) + 5.3 s HOTSWAP (`v0.7.1-s1` Slot B Gen 2)**: `dlog_fault_count = 0`, `reccont_free = 1,376 B`, `face_free = 1,548 B`, `die <= 57.1°C`, `batt = 78% / 26°C`.
  - **Playback Ultra v3 4-Suite Zero-Hang Proof (with 600 ms pauses so deferred `hist_refresh` fires via `SM 0x4C` every time!)**:
    * `fwd_12x_100ms`: `12/12`, `min=91.6 ms, p50=140.8 ms`, `SM7B=0`, `0 faults`.
    * `rev_12x_80ms`: `12/12`, **`min=90.4 ms, p50=108.4 ms, max=123.9 ms`** (`~9.2–11.1 fps`!), `SM7B=0`, `0 faults`.
    * `diag_12x_100ms`: `12/12`, **`min=90.6 ms, p50=108.5 ms, max=121.8 ms`**, `0 faults`.
    * `retrec_6x_100ms`: `6/6`, returned cleanly to `ui_mode = 3`, `0 faults`.
  - **`TSK_MEDIA` prio 5 + DVFS Hold (`media_dvfs_holds`)**: fired exact **1:1 on 9/9 shots (`0 -> 3 -> 6 -> 9`)**, clean release on idle/sleep (`0 faults`).
  - **CRU-Spinlocked `LSRAW 443.2 MHz` (`0xAF17 -> 3× 102MP 16-bit RAW -> 0xAF16`)**: `3/3`, `cap = [2.82, 2.82, 2.82] s`, `die <= 56.1°C`, `0 faults`.
  - **`OP_AFC_5X`**: `5/5`, `aux=[5, 5, 5, 0, 0]`, `0 faults`; **`MON HDR 0/+1.5/+2.0 EV` (`0xAF13..15`)**: `0 faults`.
  - **CRITICAL REAL-SILICON ES `req_id` DISCOVERY (`0x028DF438` & `0x0283EE98`)**:
    * `0xAF10` live telemetry caught `es_arm_hits == 0` on 16-bit ES! ROM disassembly (`0x0239B748`, `0x028DF438`, `0x0283EE98`, `0x0250D6D0..0x0250D778`) proved:
    * **`req ∈ {8, 9}`** (`w1 = 0x8002/0x8003`, `bits[12:10] == 0`, `$CFG[0x3258..0x325B]`) is **14-bit ES**!
    * **`req ∈ {28, 29}`** (`w1 = 0x8402/0x8403`, `bits[12:10] == 1`, `$CFG[0x325C..0x325F]`) is **16-bit Full-Frame 102MP ES** (`8,900` lines stock)!
    * `es_single(req)` MUST match **`req ∈ {8, 9, 28, 29}`** to cut 16-bit ES pre-clear `8,900 -> 610` lines (`-339.4 ms`)!
- **Additional ROM-Proven Laws (Neon High Blind Audits & Deep RE, `2026-12-29`)**:
  - **Lens Motor Safety Redline (USER MANDATE)**: NEVER touch `0x02554B88` or raise lens motor speed/current/slew limits.
  - **`0x035467D8` Width Law**: MUST read via **`uint16_t` (`LDRH`)** — bytes `0x035467DA/DB` are live Phase-AF flags set to `1` during active AF!
  - **AF-S Direct-Lock Gate Law**: NEVER override `0x02429A98 == 0` without `0x0241B4C8(*(u32*)0x02C4D6E0) == 1 && 0x0241B4EC() == 0 && IN_FOCUS_MODE_U8 ∈ [1, 4]`; ALWAYS write `B(0x02C4D769) = 1` BEFORE calling `0x02427CBC(1)`.
  - **ES Pre-Clear Hook #1 (`0x024E3EF0`) Law**: `B(0x0337A4E2)` is still stale at `0x024E3EF0`; read upcoming capture `req_id` from **`[r11, #-0x4b]`** (`0x024E3AD0`), and clear leaked `B(0x0337A6BC) = 0` on non-16b-ES shots if `!B(0x02AB1574)`.
  - **Eye Dispatch (`0x025A8C30`) Return Semantics Law**: Returns **`r0 = 1`** on normal blinks (with `xy` unscaled to `(0,0)` or `(crop[0], crop[1])`), and returns **`r0 = 0` ONLY on internal error/abort**! Require `dt >= 1` + `pose`/`roll` match to block same-frame multi-face aliasing.
  - **Hardware `LSRAW` (`0xFFFA2000`) & UHS-II Write Path Laws**:
    * `LSRAW` lossless entropy coding is **100% fixed in silicon RTL** (`0xFFFA2080 = 0x102`, `0xFFFA2098 = 0` is lossy-only).
    * `0x02299FDC` (`bl 0x02312128`) MUST NOT be unconditionally NOP'd: async continuation `0x0229A33C` can bypass the completion wait.
    * **`0x00E3B560`/`0x00F3B560` Hard 16.0 MiB (`0x8001`) Ceiling Law (`v0.7.1` Blind-Audit P0 Catch!)**: `module3`/`module4` artificially caps contiguous SD writes at `4 MiB` (`0x2001`), **HOWEVER `31.5 MiB` (`0xFC01`) IS UNSAFE AND WILL DATA ABORT ON UNALIGNED HIGH-RAM WRITES!** Root cause (ROM `0x011EB92C`, `0x011EBB90`, `0x011ED724`): whenever `(buf_pa & 63) != 0`, stock maps a fixed **`32 MiB`** (`0x02000000`) VA window (`0xE7000000` / `0xE9000000`) rounded down to a **`16 MiB`** boundary (`PA_lo & 0xFF000000`) once before the PIO loop (`VA += 512` never re-remaps). Because `PA_lo & 0x00FFFFFF` can be up to `16 MiB - 1`, the mathematically guaranteed safe maximum is **`16.0 MiB` (`0x8001` -> `0xE3082001`, max `0x8000` sectors = `0x01000000` B, 4× stock)** (`0x00FFFFFF + 0x01000000 - 1 = 0x01FFFFFE < 0x02000000`).
    * **CRU Spinlock `0x01874568` Law**: Raw divider setter `0x011F7F1C(0x10, 0x102)` (`LSRAW 443.2 MHz`, opt-in via `DESK 2 0xAF17`, default OFF) does NOT lock the CRU spinlock (`0x01874568`), unlike `0x011F7820` (`0x011F7838..64`). Always wrap `0x011F7F1C` with `saved = 0x012B8F14(0x01874568)` and `0x012B8F60(0x01874568, saved)` to prevent racing Core 0 DVFS votes on `0xFF701880`.
    * **Still Capture High-RAM Cache Policy Law**: `memcSetDramPower` (`0x011F9F54`) maps Bank 1..3 (`0x80000000..0xEFFFFFFF`) as `attr = 3` (WBWA `0x...56C16`) during still capture (`attr = 11` NC is movie-only via `0x0232C55C`), and 102MP RAW Pool `0x1B` also allocates at 36-bit LPAE `pa_hi == 1`. Therefore `sensor_nc()` in `pro_v426_boot_cache.c` remains strictly fail-closed (`0x012B92F0` retained unless identity NC is proved).
    * `TSK_MEDIA` (`0x00E7D550`/`0x00F7D550` `LDRB`, stock aggregate `0x00E44D58`/`0x00F44D58 == 10`) is starved on Core 0 by `prio 6` capture tasks, and stock drops Fabric `443 -> 266 MHz` + bus `/4 -> /13` (3.25× slower) during post-burst SD drain. `gfx_v071_media_tick()` safely boosts `prio 10 -> 5` and holds Fabric (`client 0x20`, `0x002B0002`) + CPU (`client 0x1C`, `0x002A0001`) while FileX busy (`0x00E7D538`/`0x00F7D538`), releasing cleanly on idle/sleep/power-off/movie/non-REC.
  - **9/100-Grid Cold-Page Prefetch Zero-Cancel & Double-Page Sweep Law (`v0.7.1`, `pro_pb_a7r6.c/.h`)**:
    * Unconditionally cancelling in-flight `PRO_PB_STEP_GRID` reads on exact foreground tile match reads every cold tile twice; coalescing (`gfx_pro_pb_pf_can_coalesce` / `gfx_pro_pb_grid_publish` into Arena B) enables true `Read(i+1) || JDEC+RESZ(i)` pipelining.
    * When anchoring `s_grid.sweep` to the **first tile** of the visible page (`page_anchor_dcf`), `ahead` MUST cover `1 .. 2*page - 1` (`17` / `199`, finishing current page + full Next Page) and `behind` MUST cover `-1 .. -page` (exact Previous Page; `-(page + behind)` would skip Previous Page!).
    * `pb_pf_cb_bg()` must compare failed tile DCF against `page_anchor_dcf` (not moving `s_grid.path`); `pb_disarm_bank1_sync()` and `gfx_pro_pb_a7r6_on_fs_mutate()` must reset `s_grid.previous = 0` & `page_anchor_dcf = -1` (do NOT reset in `pb_forget_view_locked()`, which runs on every grid tile!); `gfx_pro_pb_select_step()` must exclude `INT32_MAX` (`0x01F7D1A4`/`0x01F7D4D0` sentinels) when rewriting `step != 0` dial jumps `0x2F -> 0x15`.
  - **`eRawBitDepth` (`0x01C98458`) Polarity**: **`0 = 16-bit`, `1 = 14-bit`** (silicon-proven; `eCompress` at `0x01C97F2A`: `0=Uncomp, 1=Lossless, 2=NearLossless`).
  - **`v0.7.1-s2` (`0522a83`, `Slot A Gen 3`, `./artifacts/v070_x2d2_leapfrog/v071_s2_silicon_verify.json`, `0 faults`)**:
    * **Playback `TSK_MEDIA` Prio 5 + DVFS Hold (`ui == 3 || ui == 4`) — NEW ALL-TIME REAL-SILICON RECORD**: `media_dvfs_holds` fired **`+21` times (`6 -> 27`)** during Playback! **`PLAY_rev_12x_80ms` hit `min = 73.2 ms, p50 = 102.2 ms`**, and **`PLAY_retrec_6x_100ms` dropped `160.4 ms -> 110.9 ms` (`-50 ms`!)**, `0 faults`!
    * **Zero-Op Permanent Menu `0x7d5` (`5 = AUTO 1S IS`, `6 = AUTO HDR16`)**: Verified via `stills_menu_install()` atomic arena swap (`MENU 5` `60 ms`, `MENU 6` `55 ms`, `MENU 0` `53 ms`, `0 faults`).
    * **`0x038EBF09` (`AllFrameStrobeFlash`) Trap (Blind-Audit P0 Catch!)**: Unconditionally reset to **`3`** at `0x022D355C` before Site 27 (`3 = no strobe`, `0 = strobe fired`). NEVER check `0x038EBF09` truthiness at Site 27; use `$INPUT` `tFlash` `0x01C97EE0`/`0x01C97EE1` instead.
    * **CRITICAL ROM & SILICON LAW — Direct Async SCTRL `$INPUT` Sync `0x021F66A8({0x01C97EB8u, 0u})` vs `0x020BD550()` (`v0.7.1-s3` -> `v0.7.1-s4`)**:
      - Writing `bkup[0x5E1]=1` + `INPUT_SET(0x0115d9c8, 1)` (`0x01C97F42=1`) + `input_resync(0)` (`0x01195BA0`) ONLY updates UI-side `$INPUT` (`0x01C97EB8`). ZERO capture/sensor code above `0x02180000` reads `0x01C97F42` directly!
      - Stock UI pairs `bl 0x01195BA0` with `bl 0x020BD550`, which calls `0x0211F7C8(0x020C0000)` -> `0x0211F574` (**sets UI pending-IPC bitmask `0x01CBF4D8` bit `0x0C`!**) and then calls `0x021F66A8({0x01C97EB8, token})`. Calling `0x020BD550()` outside stock `SM 0x1C` state 4 **permanently leaves `0x01CBF4D8` non-zero in live RAM until cold boot**, blocking subsequent `post(0xA049, 0)` shutter triggers (`v0.7.1-s3` & `v0.7.1-s4` live proof: `st=8` timeout after `v0.7.1-s3` set `0x01CBF4D8`)!
      - **Exact Clean Fix (`v0.7.1-s4`, `87bcc54`)**: Call **`0x021F66A8({0x01C97EB8u, 0u})`** directly (`token == 0`) after `input_resync(0)`! It copies `0x5D8` bytes of `$INPUT` into `0x029F3E4C` and sends async IPC `0x20B` -> `0x02240580 -> 0x0226929C -> 0x02290F20` -> SCTRL shadow **`0x02A1BF34`** (`*(u8*)0x02A1BFBE = 1` confirmed live on `Slot A Gen 5` in `59 ms`, `0` mechanical clicks!), while `0x0211FA74(0)` (`0x0211FBFC`) returns as a pure no-op without touching `0x01CBF4D8`!
      - **Ironclad Safety Rule**: `es_apply()` MUST call `0x021F66A8({0x01C97EB8u, 0u})` (NEVER `0x020BD550()` outside `SM 0x1C`!), AND `CAPTURE` `SETTLE` MUST enforce `BYTE_AT(0x01c97f42) == 1 && BYTE_AT(0x02a1bfbe) == 1` whenever `s_es_save.saved != 0` before EVER posting `0xA049`!
  - **`v0.7.1-s5` (`a7dd24e`, `Slot B Gen 6`, `./artifacts/v070_x2d2_leapfrog/v071_s5_silicon_verify.json`, `0 faults`, 0 shutter clicks)**:
    * **Triple 0-ROM-Word HOTSWAP (`v0.7.3` AF-S `8.6×` merge sort + `reason != 4` dark guard + `v0.7.4-p1` Playback JPEG trim/RAF tail + `v0.7.5` Missing-Partner Eye Retry + AF5 RC4 Dynamic Handoff)**: `slot_a/b = 384,284 B`, `658/658` ROM words bit-identical (`SHA256 e4323a3f...`), `103` fixed symbols, `Hil=272`, `StillsDiag=296`, `sort=292 B`, Gate 1 `0/0`, wireless HOTSWAP `Slot A Gen 5 -> Slot B Gen 6` (`0 faults`).
    * **Live Playback (`v0.7.4-p1`)**: `PLAY_FWD_12x100ms` **`12/12, min=102.0 ms, p50=120.4 ms`** (`-20.4 ms` vs `v0.7.1-s1`'s `140.8 ms`!), `PLAY_REV_12x80ms` **`12/12, min=90.4 ms, p50=107.1 ms, max=114.7 ms`**, `PLAY_DIAG_12x100ms` **`12/12, min=91.0 ms, p50=102.5 ms, max=112.1 ms`**, `PLAY_RETREC_6x100ms` `6/6` clean return to `ui=3`, `SM7B=0`, `die <= 57.0°C`, `0 faults`.
    * **Live Silent AF (`v0.7.3` + `v0.7.5`)**: `OP_AFC_5X` **`5/5, min=2.1 ms, p50=22.5 ms, max=66.1 ms`**, `aux=[0, 5, 5, 0, 0]`, `DESK 2 0xAF18` synchronous `0 ms` `st=0`, parked cleanly in `DESK_ON` (`58.5°C, 0 faults`).


