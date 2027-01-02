/*
 * [TEMP-HW-PROBE] GFX100S v2.13 Strictly Read-Only One-Shot Hardware & Firmware Capability Collector
 * (`pro_hw_probe.h`) — Master Specification HWP2 (4,096 B = Header+A..H [2,208 B] + Block I1..I12 [1,872 B] + MAC [16 B])
 *
 * Designed for 100% clean, zero-trace removal once real-camera hardware/firmware
 * characterization is complete (build with `--no-hw-probe` to compile out completely):
 *   - ZERO hot-path firmware hooks (DMEX 2-word hook is also 100% stripped under `--no-hw-probe`!)
 *   - ZERO CPU / ZERO power overhead when Wi-Fi is OFF (runs ONLY inside idle `gfx-ota`
 *     heartbeat task, throttled to Boot + Setting-Change + Every 10th Heartbeat)
 *   - 100% READ-ONLY: ZERO NOR writes, ZERO BKUP NVRAM writes, ZERO MMIO writes,
 *     ZERO SPI4 bus traffic, ZERO unguarded clock-gated MMIO reads, ZERO PII/secrets!
 *   - Strictly freestanding ARMv7-A VFPv4-D16 pure-integer C:
 *       ZERO NEON (0xF2/F3/F4), ZERO D16..D31, ZERO VFP data/math, ZERO libc / *UND*, ZERO div64.
 */

#ifndef GFX100S_PRO_HW_PROBE_H
#define GFX100S_PRO_HW_PROBE_H

#include <stdint.h>
#include "pro_media_busy.h"

#ifdef __cplusplus
extern "C" {
#endif

/* ============================================================================
 * 1. Wire Packet Layout: Gxo1HwProbePayload / Gxo1HwProbePayloadV2 (4,096 B EXACT)
 *    Fits inside ONE single coalesced GXO1 v3 frame (<= 4096 B).
 *    Encrypted with SHA-256-CTR(k_enc, GXO1_STREAM_HW_PROBE, 0),
 *    probe_mac[16] = HMAC-SHA256(k_mac, "HWP2" || ciphertext[0..4079])[0..15].
 * ============================================================================ */

#define GXO1_HW_PROBE_MAGIC             0x32505748u /* 'HWP2' (v0.4.21 4,096 B Master Spec) */
#define GXO1_HW_PROBE_MAGIC_V1          0x31505748u /* 'HWP1' (legacy v0.4.18..v0.4.20) */
#define PRO_HW_PROBE_MAGIC_V2           GXO1_HW_PROBE_MAGIC

/* Capability / validity bitmask (`Gxo1HwProbePayload.flags`) */
#define PRO_HWP_FLAG_CP15_OK            (1u << 0)
#define PRO_HWP_FLAG_MVFR_OK            (1u << 1)
#define PRO_HWP_FLAG_TTBR0_OK           (1u << 2)
#define PRO_HWP_FLAG_RECINFO_OK         (1u << 3)
#define PRO_HWP_FLAG_VID_ACTIVE         (1u << 4)
#define PRO_HWP_FLAG_IMX_SHADOW_OK      (1u << 5)
#define PRO_HWP_FLAG_GUARD_OK           (1u << 6)
#define PRO_HWP_FLAG_LND_OK             (1u << 7)
#define PRO_HWP_FLAG_CFGDATA_OK         (1u << 8)
#define PRO_HWP_FLAG_V34_OK             (1u << 9)
#define PRO_HWP_FLAG_WIFI_IP_OK         (1u << 10)
#define PRO_HWP_FLAG_FAULT_LATCH_OK     (1u << 11) /* Block H stock fault latches + ERR_SYSTEM_HALT */
#define PRO_HWP_FLAG_BLOCK_I_OK         (1u << 12) /* Block I (I1..I12) populated */
#define PRO_HWP_FLAG_TSENS_OK           (1u << 13) /* TSENS read safely (0x01878108 == 2) */
#define PRO_HWP_FLAG_PLL12_OK           (1u << 14) /* PLL[12] read safely (PMU domain 4 active) */
#define PRO_HWP_FLAG_DMEX_OK            (1u << 15) /* DMEX hook captured >=1 Multi-Exposure run */
#define PRO_HWP_FLAG_CPU_PEAK_CAL       (1u << 16) /* Peak DVFS MHz calibration captured */
#define PRO_HWP_FLAG_AE_AWB_OK          (1u << 17) /* 0x2C590B04/0x2C5B5AD4 TTBR0-validated & read */
#define PRO_HWP_FLAG_WIFI_DIAG_OK       (1u << 18) /* Block I11 BCM43438/KASAGO/BG-Wi-Fi populated */
#define PRO_HWP_FLAG_MOD_PROOFS_OK      (1u << 19) /* Block I12 Active Mod-Hook Runtime Proofs populated */
#define PRO_HWP_FLAG_PB_A7R6_OK         (1u << 20) /* v0.4.25 Track 2 TMR7 Playback Profiler packed in I10[0..3,23] */
#define PRO_HWP_FLAG_SMP_MFIS_OK        (1u << 21) /* v0.4.25 Track 1B 4-core SMP MFIS stats packed in Block D pad_d0 */
#define PRO_HWP_FLAG_FORENSICS_V426     (1u << 22) /* binary halt args, ms conversion, live gauge */
#define PRO_HWP_FLAG_DC_COUPLER         (1u << 23) /* also set during startup debounce */
#define PRO_HWP_FLAG_BATT_HIGH          (1u << 24)
#define PRO_HWP_FLAG_TRACE_OK           (1u << 25) /* published base and stable, bounded cursor */
#define PRO_HWP_FLAG_TRACE_HALT         (1u << 26) /* last record has a complete DEAE header */
#define PRO_HWP_FLAG_STM_OK             (1u << 27) /* UI pointer checked, 35 slot heads sampled */
#define PRO_HWP_FLAG_WIFI_W1            (1u << 28)
#define PRO_HWP_FLAG_PB_STAGE_V427      (1u << 29)

/* Trigger reason codes (`probe_reason`) */
#define PRO_HWP_REASON_BOOT             1u
#define PRO_HWP_REASON_CHANGE           2u
#define PRO_HWP_REASON_PERIODIC         3u

/* Periodic heartbeat interval when idle (10 x 3s = ~30s) */
#define PRO_HWP_PERIODIC_HB_DIV         10u

/* Verified pure-2.13 RAM addresses (100% read-only disassembly verified on GXUP0004.DAT) */
/* A. Live Top-LCD / UI Exposure & Status Outputs ($BACKUP[0] @ 0x01C7339C) */
#define PRO_HWP_FW_DOTLCD_CCDRAW_U32    0x01C733DCu
#define PRO_HWP_FW_DOTLCD_REMAIN_U32    0x01C73478u
#define PRO_HWP_FW_BKUP_FNUM_U16        0x01C734C8u
#define PRO_HWP_FW_BKUP_BLUR_U8         0x01C73527u
#define PRO_HWP_FW_BKUP_CCDRAW_U8       0x01C73532u
#define PRO_HWP_FW_BKUP_QUALITY_U8      0x01C736A9u
#define PRO_HWP_FW_BKUP_FILMSIM_U8      0x01C736C9u
#define PRO_HWP_FW_BKUP_DRANGE_U8       0x01C736DCu
#define PRO_HWP_FW_BKUP_ISO_AUTO_NO_U8  0x01C7372Au
#define PRO_HWP_FW_BKUP_SHUTTER_M_U8    0x01C737D3u
#define PRO_HWP_FW_BKUP_EXPOSURE_U8     0x01C737DFu
#define PRO_HWP_FW_BKUP_DRIVE_STILL_U8  0x01C73842u
#define PRO_HWP_FW_BKUP_SHUTTER_TYP_U8  0x01C7384Du
#define PRO_HWP_FW_BKUP_PWROFF_DRV_U8   0x01C738A3u
#define PRO_HWP_FW_BKUP_PWROFF_QUAL_U8  0x01C738A6u
#define PRO_HWP_FW_DOTLCD_OUT_SLICE     0x01C74110u
#define PRO_HWP_FW_DOTLCD_SS_OUT_S32    0x01C74114u
#define PRO_HWP_FW_DOTLCD_ISO_OUT_U32   0x01C74118u
#define PRO_HWP_FW_DOTLCD_DR_OUT_U32    0x01C7411Cu
#define PRO_HWP_FW_DOTLCD_EXP_STS_U32   0x01C74120u
#define PRO_HWP_FW_DOTLCD_FNUM_OUT_U16  0x01C7415Cu
#define PRO_HWP_FW_DOTLCD_EXPMTR_U8     0x01C7418Cu
#define PRO_HWP_FW_DOTLCD_BLUR_U8       0x01C7419Du

/* B. Active Camera Engine Inputs ($INPUT @ 0x01C97EB8) */
#define PRO_HWP_FW_RECCONT_04_U32       0x01C97EBCu /* $INPUT+0x04 drive/mode word (NOT RecCont; ABI macro name kept) */
#define PRO_HWP_FW_INPUT_EXP_SLICE      0x01C97EE0u
#define PRO_HWP_FW_IN_PHOTOMETRY_U8     0x01C97F14u
#define PRO_HWP_FW_IN_FOCUS_MODE_U8     0x01C97F22u
#define PRO_HWP_FW_IN_CCDRAW_U8         0x01C97F29u
#define PRO_HWP_FW_IN_ISO_U8            0x01C97F30u
#define PRO_HWP_FW_IN_DRANGE_U8         0x01C97F32u
#define PRO_HWP_FW_IN_EXPOSURE_S8       0x01C97F34u
#define PRO_HWP_FW_IN_SHUTTER_S32       0x01C97F3Cu
#define PRO_HWP_FW_IN_SHUTTER_CTRL_U8   0x01C97F41u
#define PRO_HWP_FW_IN_SHUTTER_TYPE_U8   0x01C97F42u
#define PRO_HWP_FW_IN_AF_X_S8           0x01C97F46u
#define PRO_HWP_FW_IN_AF_Y_S8           0x01C97F47u
#define PRO_HWP_FW_IN_AF_SX_U8          0x01C97F48u
#define PRO_HWP_FW_IN_AF_SY_U8          0x01C97F49u
#define PRO_HWP_FW_IN_BLUR_MODE_U8      0x01C97F79u
#define PRO_HWP_FW_IN_ISO_LIMIT_U8      0x01C983E3u
#define PRO_HWP_FW_IN_FOCAL_U32         0x01C983ECu
#define PRO_HWP_FW_IN_LENS_BLUR_U8      0x01C98422u
#define PRO_HWP_FW_IN_LENS_OIS_U8       0x01C98423u
#define PRO_HWP_FW_IN_SENS_GAIN_HI_U16  0x01C98438u
#define PRO_HWP_FW_IN_LENS_KIND_U8      0x01C9844Du
#define PRO_HWP_FW_STUDIO_ECO_U8        0x01C9845Du
#define PRO_HWP_FW_IN_AP_RING_U8        0x01C9848Eu

/* C. $INFO / $INFO_REC / System & Hardware State */
#define PRO_HWP_FW_TICK_10MS_U32        0x0005C104u
#define PRO_HWP_FW_TMR7_CUR_U32         0xFFF3C348u
#define PRO_HWP_FW_TMR7_RELOAD_U32      0xFFF3C34Cu
#define PRO_HWP_FW_KEY_QUEUE_PTR_U32    0x01879F8Cu
#define PRO_HWP_FW_SW_ROW31_ST_U8       0x01812BBDu
#define PRO_HWP_FW_SW_ROW32_ST_U8       0x01812BDDu
#define PRO_HWP_FW_BIS_PROF_U8          0x01812729u
/* R2-P0-1: Dead $BACKUP_UNDO 0x0186DA30/0x0186DC80 replaced by pro_media_busy.h (L2/L3 verified)! */
#define PRO_HWP_FW_BKUP_POWOFF_TEMP_U8  0x01C741BBu /* L2: Primary $BACKUP[0] ePoweroffTemperature (0x131) */
#define PRO_HWP_FW_AE_APEX_PTR_U32      0x028CB588u /* L2: Live AE APEX struct ptr (0x02FF54C0) */
#define PRO_HWP_FW_BATT_VALID_U8        0x01878F68u
#define PRO_HWP_FW_BATT_PRESENT_U8      0x01878F6Cu
#define PRO_HWP_FW_DC_COUPLER_U8        0x01878F72u
#define PRO_HWP_FW_USBC_VBUS_U8         0x01878F84u /* bit 4, Z20 / 0x0120BCFC */
#define PRO_HWP_FW_OVL51_LOADED_U8      0x00E20238u
#define PRO_HWP_FW_BATT_TEMP_DK_U16     0x01878FCCu
#define PRO_HWP_FW_MODE_DIAL_U8         0x01CC0AA7u
#define PRO_HWP_FW_USBC_PACKED_U8       0x01879062u
#define PRO_HWP_FW_USBC_CHG_U8          0x01879066u
#define PRO_HWP_FW_DOTLCD_BG_U8         0x0187AFB3u
#define PRO_HWP_FW_LCD_ON_U8            0x018A4186u
#define PRO_HWP_FW_EVF_ON_U8            0x018A4188u
#define PRO_HWP_FW_CFGDATA_PTR_U32      0x018C3CF0u
#define PRO_HWP_FW_LENS_HEAD_ADDR       0x01A3C1B0u
#define PRO_HWP_FW_LENS_SUB_ADDR        0x01A3C230u
#define PRO_HWP_FW_RECINFO_PTR_U32      0x01A45F60u
#define PRO_HWP_FW_DIST_REC_PTR_U32     0x02D63ED8u /* Z20 distance publisher */
#define PRO_HWP_FW_MENU_TBL_U32         0x01B07E7Cu
#define PRO_HWP_FW_MENU_CUR_IDX_U32     0x01B07E88u
#define PRO_HWP_FW_BATT_CTRL_BASE       0x01C5F0E0u
#define PRO_HWP_FW_BATT_SLOT_U8         0x01C5F131u
#define PRO_HWP_FW_BATT_SOC_U32         0x01C5F134u
#define PRO_HWP_FW_BATT_LIVE_SOC_U16    0x01C5F1C0u
#define PRO_HWP_BATT_STS_HIGH           7u
#define PRO_HWP_FW_BATT_STS_U8          0x01C5F13Cu
#define PRO_HWP_FW_BATT_THERM_STS_U8    0x01C5F13Du
#define PRO_HWP_FW_BATT_TEMP_C_S16      0x01C5F1A8u
#define PRO_HWP_FW_BATT_VBAT_ADC_U16    0x01C5F1B4u
#define PRO_HWP_FW_MOVIE_SW_WORD_U32    0x01CBF518u
#define PRO_HWP_FW_UI_MODE_U8           0x01CBFC98u
#define PRO_HWP_FW_SYS_MODE_U8          0x01CBFC9Du
#define PRO_HWP_FW_INFO_LENS_PWR_U8     0x01CC0483u
#define PRO_HWP_FW_INFO_OIS_ERR_U8      0x01CC0489u
#define PRO_HWP_FW_INFO_FOCAL_U16       0x01CC04FEu
#define PRO_HWP_FW_INFO_RAF_QUAL_U8     0x01CC0AA1u
#define PRO_HWP_FW_INFO_SP_DIAL_U8      0x01CC0AA7u
#define PRO_HWP_FW_INFO_DRV_DIAL_U8     0x01CC0AA9u
#define PRO_HWP_FW_INFO_EXP_IND_U8      0x01CC0AAFu
#define PRO_HWP_FW_AF_STATUS_U8         0x01CC1CF5u
#define PRO_HWP_FW_MF_DIST_FLAG_U8      0x01CC2738u
#define PRO_HWP_FW_INFO_AE_LOCK_U8      0x01CC27ABu
#define PRO_HWP_FW_BIS_ERR_U8           0x01CC280Bu
#define PRO_HWP_FW_BIS_COMM_ERR_U8      0x01CC280Cu
#define PRO_HWP_FW_TEMP_WARN_ADDR       0x01CC5DA6u
#define PRO_HWP_FW_LAST_SCR_NO_U16      0x01CC6424u

/* F13: Strictly Read-Only Stock Fault Latches & ERR_SYSTEM_HALT Forensic Block */
#define PRO_HWP_FW_CUR_ERR_DISP_U8      0x01CBFCA3u
#define PRO_HWP_FW_DW_ERR_STATUS_ADDR   0x01CBFCA8u
#define PRO_HWP_FW_DW_ERR_DISP_ADDR     0x01CBFCB8u
#define PRO_HWP_FW_ERR_DISP_CMD_U32     0x01CBFCDCu
#define PRO_HWP_FW_MIZ_ERR_STATUS_U8    0x01CBFFAAu
#define PRO_HWP_FW_MIZ_ERR_DISP_U8      0x01CBFFABu
#define PRO_HWP_FW_LENS_ERR_BLOCK_ADDR  0x01CC0484u
#define PRO_HWP_FW_REC_ERR_FLAG_U8      0x01CC0AB8u
#define PRO_HWP_FW_SHUTTER_ERR_U8       0x01CC1CF3u
#define PRO_HWP_FW_SHUTTER_RETRY_U8     0x01CC1CF4u
#define PRO_HWP_FW_STILL_WR_ERR_U8      0x01CC2795u
#define PRO_HWP_FW_HALT_TAG_ADDR        0x01CC58D8u
#define PRO_HWP_FW_HALT_SEC_U32         0x01CC5928u
#define PRO_HWP_FW_HLOG_REENTRY_U8      0x0293E0C0u
#define PRO_HWP_FW_TRACE_PTR_U32        0x01CA925Cu
#define PRO_HWP_FW_TRACE_CURSOR_U32     0x01D07F50u
#define PRO_HWP_FW_TRACE_BASE           0x04E04000u
#define PRO_HWP_FW_UI_MASTER_PTR_U32    0x01C66078u
#define PRO_HWP_FW_UI_MASTER_BASE       0x01CB6B70u
#define PRO_HWP_FW_STM_OFFSET           0xEDCAu
#define PRO_HWP_FW_HALT_TID_U8          0x01CC592Cu
#define PRO_HWP_FW_HALT_LR_U32          0x01CC5930u
#define PRO_HWP_FW_LAST_API_ERR_S32     0x01CC5DB8u
#define PRO_HWP_FW_MBX5C_LAST_MSG_U16   0x01CC6438u /* L2: TSK_INITCONT mbx 0x5C last_msg_id (normal 0x1706) */
#define PRO_HWP_FW_RECR_MEM_HDL_U32     0x032A04C4u
#define PRO_HWP_FW_RECR_POOL_TAG_S16    0x03536324u

/* D. IMX461 Live BSS Shadow (0 SPI4 traffic!) & BISCOM App / USB / Wi-Fi */
#define PRO_HWP_FW_IMX461_SHADOW_ADDR   0x02FED698u
#define PRO_HWP_FW_IMX461_DRV_SLICE     0x0337A5E0u
#define PRO_HWP_FW_IMX461_HCG_ACT_U8    0x0337A5FCu
#define PRO_HWP_FW_IMX461_HCG_PRV_U8    0x0337A5FDu
#define PRO_HWP_FW_IMX461_FLAG_11F_U8   0x0337A5FFu
#define PRO_HWP_FW_IMX461_FLAG_156_U8   0x0337A636u
#define PRO_HWP_FW_BIS_APP_ADDR         0x0338039Cu
#define PRO_HWP_FW_USB_MODE_U8          0x033814C0u
#define PRO_HWP_FW_USB_LINK_U8          0x03381590u
#define PRO_HWP_FW_USB_CFG_U8           0x03381591u
#define PRO_HWP_FW_STA_CONN_FLAG_U8     0x03B0FA69u
#define PRO_HWP_FW_DHCP_ABORT_U32       0x03B7B230u
#define PRO_HWP_FW_WLAN_HANDLE_U32      0x03BC52D8u
#define PRO_HWP_FW_GET_IP_CFG_FN        0x043BC134u

/* ============================================================================
 * 2. Block I Sub-Structures (I1..I12 = 1,872 B EXACT, 0 B Compiler Padding!)
 * ============================================================================ */

typedef struct {
    uint16_t tid;            /* uITRON/ThreadX Task ID (1..250) */
    uint16_t stack_size;     /* Total stack bytes from tcb+0x14 (clamped u16) */
    uint16_t min_free_bytes; /* Contiguous 0xEFEFEFEF bytes from tcb+0x0C upward! */
    uint16_t tx_hi_free;     /* ThreadX cached (tcb+0xC4 - tcb+0x0C), 0xFFFF if unset */
} ProHwpStackHwm;            /* Exact size = 8 B */

_Static_assert(sizeof(ProHwpStackHwm) == 8u, "ProHwpStackHwm must be 8 B");

typedef struct {
    /* Sub-Block I11: BCM43438 / SDIOH / DHD / KASAGO / BG-Wi-Fi / OTA Diagnostics (144 B) */
    uint32_t dhd_net_if_id;           /* +0x00: *(u32*)0x046679B0 (0xFFFFFFFF=detached) */
    uint32_t dhd_wlan_state;          /* +0x04: *(u32*)0x046679B4 */
    uint16_t sd_divisor;              /* +0x08: *(u16*)0x046679C8 (2=25 MHz, 1=50 MHz HS) */
    uint16_t sd_f1_blksize;           /* +0x0A: (u16)*(u32*)0x046679D0 (stock 64) */
    uint16_t sd_f2_blksize;           /* +0x0C: (u16)*(u32*)0x046679D4 (stock 64, m1_wifi 512) */
    uint16_t sdio_host_blksize;       /* +0x0E: *(u16*)(0x018743F8 + slot*8 + 4) (Bank-0 host blk!) */
    uint16_t dhd_watchdog_ms;         /* +0x10: (u16)*(u32*)0x04667A14 */
    uint8_t  sd_mode_cfg;             /* +0x12: *(u8*)0x046679CC (1-bit vs 4-bit) */
    uint8_t  sd_hiok_dma_bits;        /* +0x13: b0=hiok,b1=uhsi_clkmode(>0),b2=host_mode,b3=int_en,b4..5=slot,b6=sdioh_ok,b7=dhd_ok */
    uint8_t  last_cmd53_rc;           /* +0x14: *(u8*)0x03B9FEC0 (1-byte CMD53 return code!) */
    uint8_t  sdioh_flags;             /* +0x15: b0=use_blkm(+0x4F),b1..3=sd_mode(+0x7E),b4..6=funcs(+0x7F),b7=uhsi_support(+0xD8) */
    uint8_t  dhd_up_busstate;         /* +0x16: b0..1=up(+0x14),b2..3=busst(+0x17),b4=wd_dis(+0x16),b5=isol(+0x26C),b6..7=l2_done/ok */
    uint8_t  wifi_patch_mask;         /* +0x17: live code proof (S6 MVA,RTO,SNDBUF,RCVBUF,sdioh,ktx,osl,f2=512) */
    uint16_t sdioh_f1_blk_live;       /* +0x18: guarded sdioh->client_blksize[1] (+0x60) */
    uint16_t sdioh_f2_blk_live;       /* +0x1A: guarded sdioh->client_blksize[2] (+0x64) */
    uint32_t kasago_rx_alloc_calls;   /* +0x1C: *(u32*)0x03BF2514 */
    uint32_t kasago_rx_alloc_fails;   /* +0x20: *(u32*)0x03BF2518 */
    uint32_t kasago_rx_enq_calls;     /* +0x24: *(u32*)0x03BF2524 */
    uint32_t kasago_rx_enq_drops;     /* +0x28: *(u32*)0x03BF2528 */
    uint32_t kasago_tx_calls;         /* +0x2C: *(u32*)0x03BF253C */
    uint32_t kasago_tx_drops;         /* +0x30: *(u32*)0x03BF2540 */
    uint32_t kasago_tx_cb_ok;         /* +0x34: *(u32*)0x03BF2544 */
    uint32_t kasago_tx_cb_err;        /* +0x38: *(u32*)0x03BF2548 */
    uint32_t sdioh_rx_req_cnt;        /* +0x3C: sdioh + 0xC8 */
    uint32_t sdioh_tx_req_cnt;        /* +0x40: sdioh + 0xCC */
    uint32_t dhd_tx_errors;           /* +0x44: dhd + 0x60 */
    uint32_t dhd_rx_bus_errs;         /* +0x48: dhd + 0x74 */
    uint32_t dhd_ctl_errs_packed;     /* +0x4C: lo16=dhd+0x68 (tx_ctlerrs), hi16=dhd+0x7C (rx_ctlerrs) */
    uint32_t dhd_tx_realloc;          /* +0x50: dhd + 0x90 */
    uint32_t dhd_tickcnt;             /* +0x54: dhd + 0x9C */
    uint32_t dhd_rxcnt_timeout;       /* +0x58: dhd + 0x270 */
    uint32_t wifi_accel_zc_hits;      /* +0x5C: sdio_zero_copy_hits */
    uint32_t wifi_accel_bounce;       /* +0x60: sdio_bounce_fallbacks */
    uint32_t wifi_accel_tx_rec_drop;  /* +0x64: lo16=kasago_tx_recovered, hi16=kasago_tx_dropped */
    uint8_t  bgw_state;               /* +0x68: PRO_BG_WIFI_ST_* */
    uint8_t  bgw_flags;               /* +0x69: b0=owned,b1=in_hw,b2=yield,b3=freeze,b4..5=cred_src,b6..7=sec_mode */
    uint8_t  bgw_cred_count;          /* +0x6A: valid saved AP count */
    uint8_t  bgw_last_close_reason;   /* +0x6B: PRO_BG_WIFI_CLOSE_* */
    uint16_t bgw_attempts_total;      /* +0x6C */
    uint16_t bgw_connects_ok;         /* +0x6E */
    uint16_t bgw_open_join_fails;     /* +0x70: lo8=open_fails, hi8=join_fails (clamped 255) */
    uint16_t bgw_dhcp_link_fails;     /* +0x72: lo8=dhcp_fails, hi8=link_drops (clamped 255) */
    uint16_t bgw_yields_pauses;       /* +0x74: lo8=yields_to_stock, hi8=sleep_pauses (clamped 255) */
    uint16_t bgw_ota_fail_streak;     /* +0x76 */
    int32_t  bgw_last_rc;             /* +0x78 */
    uint32_t bgw_last_ap_diag;        /* +0x7C: (rc<<16)|(nor_ready<<8)|ap_loaded */
    uint16_t ota_connect_attempts;    /* +0x80: ProOtaSharedState.connect_attempts */
    uint16_t ota_sessions_ok;         /* +0x82: ProOtaSharedState.sessions_ok */
    uint16_t ota_hotswaps_sd;         /* +0x84: lo8=hotswaps_ok, hi8=sd_otas_ok */
    uint8_t  ota_wifi_mode_flags;     /* +0x86: b0..1=wifi_mode,b2=in_sock_io,b3=wlan_closing,b4=cfg_loaded,b5=started */
    uint8_t  ota_last_err;            /* +0x87: ProOtaSharedState.last_err */
    uint32_t ota_last_stage;          /* +0x88: ProOtaSharedState.last_stage */
    uint32_t bgw_cand_backoff_packed; /* +0x8C: b0=active_cand,b1=backoff,b2=menu_val,b3=(u8)last_ap_rc */
} Gxo1HwProbeWifiDiag;                /* Exact size = 144 B (0x90) — 0 B padding! */

_Static_assert(sizeof(Gxo1HwProbeWifiDiag) == 144u, "Gxo1HwProbeWifiDiag must be 144 B");

typedef struct {
    /* Sub-Block I12: Active ai_pro Mod-Hook Runtime Proofs (11 Unprobed Active Modules, 96 B) */
    uint32_t pdaf_guard_rejects;      /* +0x00: g_pro_pdaf_guard_rejects */
    uint32_t pdaf_guard_last_r1;      /* +0x04: g_pro_pdaf_guard_last_r1 */
    uint32_t pdaf_guard_last_r2;      /* +0x08: g_pro_pdaf_guard_last_r2 */
    uint16_t guard_bkup_blocked;      /* +0x0C */
    uint16_t guard_bad_fb_span;       /* +0x0E: lo8=bad_fb_addr, hi8=bad_span */
    uint16_t guard_eye_hits;          /* +0x10 */
    uint16_t guard_menu_clamped;      /* +0x12 */
    uint16_t guard_stack_warn;        /* +0x14 */
    uint16_t guard_depth_sync;        /* +0x16: lo8=active_hook_depth, hi8=bad_sync_addr */
    uint32_t touch_ui_hits;           /* +0x18: g_pro_touch_ui_live.touch_hits */
    uint32_t touch_cmds_dispatched;   /* +0x1C: g_pro_touch_ui_live.cmds_dispatched */
    uint16_t touch_tp_gate_forced;    /* +0x20: g_pro_tp_gate_forced (clamped u16) */
    uint8_t  lcd60_applied_pal;       /* +0x22: b0..2=applied_mode, b3=pal_bypass, b4..7=patch_count&0xF */
    uint8_t  disp_color_profile;      /* +0x23: g_pro_color_live.active_profile */
    uint32_t pb_exif_hook_hits;       /* +0x24: EXIF TIFF parse hook hits */
    uint32_t pb_exif_meta_gen;        /* +0x28: valid MakerNote publish gen */
    uint32_t rail_fast_skips;         /* +0x2C: g_pro_shutter_rail.fast_skip_count */
    uint32_t rail_total_us_saved;     /* +0x30: g_pro_shutter_rail.total_us_saved */
    uint16_t rail_partial_cold;       /* +0x34: lo8=partial_sleep_count, hi8=cold_sleep_count */
    uint16_t rail_state_bits;         /* +0x36: b0=energized, b1=s1_held, b2=s2_hold */
    uint16_t ss_enter_cnt;            /* +0x38: soft_sleep_enter_count */
    uint16_t ss_wake_cnt;             /* +0x3A: wake_count */
    uint16_t ss_wake_s1_cnt;          /* +0x3C: wake_s1_count */
    uint16_t ss_deferred_cold;        /* +0x3E: lo8=deferred_busy_count, hi8=cold_passthrough_count */
    uint8_t  ss_state;                /* +0x40: gfx_pro_soft_sleep_get_state() */
    uint8_t  ss_last_bypass;          /* +0x41: last_bypass_reason */
    uint8_t  ss_panel_eco_bits;       /* +0x42: b0..1=panel_mask,b2=eco,b3=toplcd,b4=phys_off,b5=crit_b,b6=crit_t */
    uint8_t  ss_last_wake_ev;         /* +0x43: last_wake_ev_id & 0xFF */
    uint32_t mtp_chunk_calls;         /* +0x44: g_pro_mtp_fast_hook_telem.chunk_setup_calls */
    uint16_t mtp_last_chunk_kb;       /* +0x48: last_returned_chunk >> 10 */
    uint8_t  mtp_arena_tx_err;        /* +0x4A: b0=arena_armed,b1..3=dwc3_tune,b4..7=tx_done_err&0xF */
    uint8_t  mtp_dwc3_patch_bits;     /* +0x4B: live word verify b0=nump15,b1=zlp0,b2=zlp1,b3=zombie,b4=p4_gctl */
    uint16_t fmt_lsraw_calls;         /* +0x4C: g_fmt_telem.lsraw_calls */
    uint16_t fmt_lsraw_applied;       /* +0x4E: lo8=compact_applied, hi8=fast_12b_applied */
    uint16_t fmt_lsraw_skips;         /* +0x50: lo8=fast_14b_fallback, hi8=guard_skips */
    uint16_t fmt_imx_slot_remaps;     /* +0x52: FMT_MOV_EXT->telem.imx461_slot_remaps */
    uint32_t eye_fast_hits;           /* +0x54: eye_telem->hits */
    uint16_t eye_fast_locked;         /* +0x58: eye_telem->locked_hits (clamped u16) */
    uint16_t fn_dispatch_cnt;         /* +0x5A: g_pro_fn_live_state.dispatch_count */
    uint16_t menu_commit_cnt;         /* +0x5C: g_pro_menu_state.commit_count */
    uint8_t  menu_installed_raw;      /* +0x5E: b0=installed,b1..3=pro_raw_rec_mode,b4..7=pro_subject_af */
    uint8_t  menu_drive_mode;         /* +0x5F: g_pro_menu_state.pro_drive_mode */
} Gxo1HwProbeModProofs;               /* Exact size = 96 B (0x60) — 0 B padding! */

_Static_assert(sizeof(Gxo1HwProbeModProofs) == 96u, "Gxo1HwProbeModProofs must be 96 B");

typedef struct {
    /* Sub-Block I1: CPU / L2 / Zero-Write MHz Cal / 13 PLLs / 35-Client DVFS / Gates (+0x000..+0x16F, 368 B) */
    uint32_t l2ctlr;                   /* +0x000 */
    uint32_t l2ectlr;                  /* +0x004 */
    uint32_t cpu_cal_n_iters;          /* +0x008 */
    uint32_t cpu_cal_div_before;       /* +0x00C */
    uint32_t cpu_cal_div_after;        /* +0x010 */
    uint32_t cpu_cal_tmr7_ticks;       /* +0x014 */
    uint32_t cpu_cal_peak_div;         /* +0x018 */
    uint32_t cpu_cal_peak_tmr7_ticks;  /* +0x01C */
    uint32_t cru_div_cpu_2a;           /* +0x020 */
    uint32_t cru_div_fab_2b;           /* +0x024 */
    uint32_t cru_div_bus_29;           /* +0x028 */
    uint32_t cru_div_disp_33;          /* +0x02C */
    uint32_t pll_cfg_pairs[13][2];     /* +0x030 */
    uint16_t dvfs_votes_cpu_2a[35];    /* +0x098 */
    uint16_t dvfs_fab_2b_min_div;      /* +0x0DE */
    uint32_t dvfs_fab_2b_mask_lo;      /* +0x0E0 */
    uint32_t dvfs_fab_2b_mask_hi;      /* +0x0E4 */
    uint32_t clk_gate_a[16];           /* +0x0E8 */
    uint32_t clk_gate_b[14];           /* +0x128 */
    uint32_t clk_mux_8600[4];          /* +0x160 */

    /* Sub-Block I2: Power / 18-Domain PMU / 6-Domain DRAM / 5-Zone Thermal / Skin-Burn (+0x170..+0x1EF, 128 B) */
    uint64_t exte_raw_c_f64_bits;      /* +0x170 */
    uint64_t exte_cal_c_f64_bits;      /* +0x178 */
    uint64_t skin_burn_dose_f64_bits;  /* +0x180 */
    uint32_t pmu_domain_mask;          /* +0x188 */
    uint32_t pmu_client0_mask;         /* +0x18C */
    uint32_t pmu_client1_mask;         /* +0x190 */
    uint32_t pmu_client2_mask;         /* +0x194 */
    uint32_t pmu_init_magic;           /* +0x198 */
    uint32_t dram_active_rank_mask;    /* +0x19C */
    uint32_t dram_domain_req[6];       /* +0x1A0 */
    int32_t  tsens_raw_s12;            /* +0x1B8 */
    uint32_t tsens_cmp[4];             /* +0x1BC */
    uint16_t sar_adc_ch[12];           /* +0x1CC */
    uint8_t  tsens_drv_state;          /* +0x1E4 */
    uint8_t  dram_cur_mode;            /* +0x1E5 */
    uint8_t  therm_std_high_flag;      /* +0x1E6 */
    uint8_t  bkup_powoff_temp;         /* +0x1E7 */
    uint8_t  therm_zone_states[4];     /* +0x1E8 */
    uint8_t  bkup_auto_pwr_save;       /* +0x1EC */
    uint8_t  bkup_perf;                /* +0x1ED */
    uint8_t  bkup_perf_mode;           /* +0x1EE */
    uint8_t  in_perf_mode;             /* +0x1EF */

    /* Sub-Block I3: Memory Occupancy (gap2 88-bit Heatmap + Mali-V61) & 18-Task Stack HWMs (+0x1F0..+0x29F, 176 B) */
    uint8_t        gap2_nonzero_bitmap[12]; /* +0x1F0 */
    uint32_t       gap2_scan_us;            /* +0x1FC */
    uint32_t       mali_v61_slot_magic[4];  /* +0x200 */
    ProHwpStackHwm stack_hwm[18];           /* +0x210 */

    /* Sub-Block I4: Hardware Multi-Exposure DSP (DMEX @ 0x022B8ED4 / 0xFA000000) (+0x2A0..+0x3B7, 280 B) */
    uint32_t dmex_capture_cnt;         /* +0x2A0 */
    uint32_t dmex_last_elapsed_us;     /* +0x2A4 */
    uint32_t dmex_args[5];             /* +0x2A8 */
    uint32_t dmex_lpae_in_hi;          /* +0x2BC */
    uint32_t dmex_lpae_out_hi;         /* +0x2C0 */
    uint32_t dmex_ret_val;             /* +0x2C4 */
    uint32_t dmex_status_fa000000;     /* +0x2C8 */
    uint32_t dmex_desc40[10];          /* +0x2CC */
    uint8_t  dmex_cfg_raw[32];         /* +0x2F4 */
    uint32_t dmex_sram_40_bf[32];      /* +0x314 */
    uint32_t dmex_inA_meta[4];         /* +0x394 */
    uint32_t dmex_out_meta[4];         /* +0x3A4 */
    uint8_t  dmex_drv_state_ram;       /* +0x3B4 */
    uint8_t  dmex_valid;               /* +0x3B5 */
    uint8_t  dmex_sram_captured;       /* +0x3B6 */
    uint8_t  dmex_reserved;            /* +0x3B7 */

    /* Sub-Block I5: IMX461 Sensor / Active Mode / Quad-PGC / EFCS / OB / Shutter Cal (+0x3B8..+0x407, 80 B) */
    uint8_t  imx_active_req_id;        /* +0x3B8 */
    uint8_t  imx_active_slot;          /* +0x3B9: IMX461 mode_idx from 0x0283EE98[req_id*4] (ABI name kept) */
    uint8_t  imx_ob_v_lines;           /* +0x3BA */
    uint8_t  imx_pdaf_v_lines;         /* +0x3BB */
    uint16_t imx_shr_u16;              /* +0x3BC */
    uint16_t imx_svr_u16;              /* +0x3BE */
    uint16_t imx_vmax_ext_u16;         /* +0x3C0 */
    uint8_t  imx_hcg_boost_002d;       /* +0x3C2 */
    uint8_t  imx_slvs_pack_0595;       /* +0x3C3 */
    uint16_t imx_pgc[4];               /* +0x3C4 */
    uint32_t imx_hcg_lcg_ratio;        /* +0x3CC */
    uint16_t imx_ob_rob[4];            /* +0x3D0 */
    uint8_t  efcs_curve_24pt[24];      /* +0x3D8 */
    int32_t  efcs_sensor_temp;         /* +0x3F0 */
    int32_t  efcs_tilt_x;              /* +0x3F4 */
    int32_t  efcs_tilt_y;              /* +0x3F8 */
    uint8_t  cfg_shutter_dwell_18565;  /* +0x3FC */
    uint8_t  cfg_shutter_cal_18562;    /* +0x3FD */
    uint8_t  slvsec_state;             /* +0x3FE */
    uint8_t  slvsec_err_or_mask;       /* +0x3FF */
    uint32_t slvsec_err_flags[2];      /* +0x400 */

    /* Sub-Block I6: GF 45-100mm F4 Lens Mount / Live 0.01 mm Zoom / DoF Spline / Caps (+0x408..+0x497, 144 B) */
    uint16_t rec_dist_mm_u16;          /* +0x408 */
    uint8_t  cfg_zoom_steps;           /* +0x40A */
    uint8_t  cfg_zoom_zones;           /* +0x40B: $CFG+0x720212 22-step iris count (ABI name kept) */
    uint32_t bis_zoom_idx;             /* +0x40C */
    uint32_t cfg_zoom_focal_001mm[16]; /* +0x410 */
    uint16_t dof_spline_16pt_mm[16];   /* +0x450 */
    uint8_t  lens_status_3f_ef[18];    /* +0x470 */
    uint8_t  lens_temp_zone;           /* +0x482 */
    uint8_t  lens_reserved;            /* +0x483 */
    uint8_t  lens_model_8b[8];         /* +0x484 */
    uint16_t cfg_tc_num;               /* +0x48C: $CFG+0x005804 41.3 um CoC numerator (ABI name kept) */
    uint16_t cfg_tc_den;               /* +0x48E: $CFG+0x005800 41.3 um CoC denominator (ABI name kept) */
    uint8_t  cfg_lens_opt_cal_8b[8];   /* +0x490 */

    /* Sub-Block I7: 6-Axis IBIS / OIS Hall / 16-Shot Pixel-Shift Factory DAC Cal (+0x498..+0x4FF, 104 B) */
    int16_t  ps_shift_x[16];           /* +0x498 */
    int16_t  ps_shift_y[16];           /* +0x4B8 */
    uint16_t ps_scale_u16;             /* +0x4D8 */
    uint8_t  ps_sign_u8;               /* +0x4DA */
    uint8_t  ps_settle_10ms;           /* +0x4DB */
    int16_t  hall_dac_gain_num_x;      /* +0x4DC */
    int16_t  hall_dac_gain_num_y;      /* +0x4DE */
    int16_t  hall_dac_gain_den_x;      /* +0x4E0 */
    int16_t  hall_dac_gain_den_y;      /* +0x4E2 */
    int16_t  hall_dac_off_x;           /* +0x4E4 */
    int16_t  hall_dac_off_y;           /* +0x4E6 */
    uint8_t  hall_dac_scale_a;         /* +0x4E8 */
    uint8_t  hall_dac_scale_b;         /* +0x4E9 */
    uint16_t ois_hall_raw_u16;         /* +0x4EA */
    int16_t  ibis_live_xyz[3];         /* +0x4EC */
    uint16_t ibis_ntc_adc;             /* +0x4F2 */
    int32_t  level_roll_ddeg;          /* +0x4F4 */
    int32_t  level_pitch_ddeg;         /* +0x4F8 */
    uint16_t bis_still_flags_u16;      /* +0x4FC */
    uint8_t  bis_mode_u8;              /* +0x4FE */
    uint8_t  ibis_reserved;            /* +0x4FF */

    /* Sub-Block I8: 3A AE/AWB / ISP / HW 3D LUT / Playback SMDEC (+0x500..+0x55F, 96 B) */
    uint32_t awb_solved_raw[8];        /* +0x500 */
    uint32_t ae_meter_hdr[6];          /* +0x520 */
    uint32_t ae_apex_out[4];           /* +0x538 */
    uint32_t hw_3dlut_count;           /* +0x548 */
    uint32_t hw_3dlut_active_ptr;      /* +0x54C */
    uint32_t play_active_slot;         /* +0x550 */
    uint32_t play_smdec_jdec_state;    /* +0x554 */
    uint8_t  in_rec_crop_mode;         /* +0x558 */
    uint8_t  in_perf;                  /* +0x559 */
    uint8_t  in_wb_mode;               /* +0x55A */
    uint8_t  bkup_film_sim;            /* +0x55B */
    uint32_t flicker_state_u32;        /* +0x55C */

    /* Sub-Block I9: Storage / SDHCI RAM / FileX / USB3 / BLE / Display / Eye / Touch / SubCPU / Fault-Delta (+0x560..+0x5FF, 160 B) */
    uint32_t sd_sectors_lo[2];         /* +0x560 */
    uint32_t sd_sectors_hi[2];         /* +0x568 */
    uint32_t sd_host_flags[2];         /* +0x570 */
    uint8_t  sd_is_uhs2[2];            /* +0x578 */
    uint8_t  sd_retry[2];              /* +0x57A */
    uint8_t  sd_active[2];             /* +0x57C */
    uint8_t  sd_clk_mode[2];           /* +0x57E */
    uint32_t fx_pool_size[2];          /* +0x580 */
    uint32_t fx_dyn_base[2];           /* +0x588 */
    uint32_t fx_dyn_size[2];           /* +0x590 */
    uint32_t fx_media_ptr[2];          /* +0x598 */
    uint8_t  fx_cache_caps[4];         /* +0x5A0 */
    uint8_t  usb3_dwc3_burst_out;      /* +0x5A4 */
    uint8_t  usb3_dwc3_burst_in;       /* +0x5A5 */
    uint8_t  hdmi_hpd_bit;             /* +0x5A6 */
    uint8_t  disp_phy_mode;            /* +0x5A7 */
    uint8_t  disp_pll12_state[3];      /* +0x5A8 */
    uint8_t  eye_ic_variant;           /* +0x5AB */
    uint8_t  eye_sens_state;           /* +0x5AC */
    uint8_t  eye_sens_var_b_st;        /* +0x5AD */
    uint16_t eye_pilt_u16;             /* +0x5AE */
    uint16_t eye_piht_u16;             /* +0x5B0 */
    uint8_t  touch_fsm_state;          /* +0x5B2 */
    uint8_t  touch_init_flag;          /* +0x5B3 */
    uint8_t  ble_gate_16d;             /* +0x5B4 */
    uint8_t  ble_gate_16e;             /* +0x5B5 */
    uint8_t  ble_init_flag;            /* +0x5B6 */
    uint8_t  ble_stack_flag;           /* +0x5B7 */
    uint16_t ble_bkup_3f5_u16;         /* +0x5B8 */
    uint8_t  ble_bkup_3f6_u8;          /* +0x5BA */
    uint8_t  ble_sgrip_state;          /* +0x5BB */
    uint32_t ble_mng_state_u32;        /* +0x5BC */
    uint32_t subcpu_err_cnt;           /* +0x5C0 */
    uint32_t subcpu_err_aux;           /* +0x5C4 */
    uint32_t subcpu_cache_valid_lo;    /* +0x5C8 */
    uint32_t subcpu_cache_valid_hi;    /* +0x5CC */
    uint16_t subcpu_key_regs[12];      /* +0x5D0 */
    uint32_t dw_err_ctl_status[4];     /* +0x5E8 */
    uint32_t recr_mem_chk_pa_lo;       /* +0x5F8 */
    uint32_t recr_mem_chk_pa_hi;       /* +0x5FC */

    /* Sub-Block I10: Live v0.4.20 / v0.4.21 Performance & Pipeline Counters (+0x600..+0x65F, 96 B) */
    uint32_t v420_ddr_active_calls;    /* +0x600: reserved/0 (A1 recDdrPower intentionally unhooked) */
    uint32_t v420_ddr_deferred_cnt;    /* +0x604: reserved/0 (A1 recDdrPower intentionally unhooked) */
    uint32_t v420_ddr_released_cnt;    /* +0x608: reserved/0 (A1 recDdrPower intentionally unhooked) */
    uint32_t v420_ddr_pass_off_cnt;    /* +0x60C: reserved/0 (A1 recDdrPower intentionally unhooked) */
    uint32_t v420_dvfs_peak_calls;     /* +0x610 */
    uint32_t v420_dvfs_rel_calls;      /* +0x614 */
    int32_t  v420_dvfs_last_rc;        /* +0x618 */
    uint32_t lnd_mmu_passthrough_hits; /* +0x61C */
    uint32_t lnd_mmu_remap_hits;       /* +0x620 */
    uint32_t lnd_mmu_unmap_hits;       /* +0x624 */
    uint32_t lnd_mmu_reject_hits;      /* +0x628 */
    uint32_t mfis_last_src_pa_lo;      /* +0x62C */
    uint32_t mfis_last_src_pa_hi;      /* +0x630 */
    uint32_t mfis_last_align_us;       /* +0x634 */
    uint32_t mfis_last_accum_us;       /* +0x638 */
    uint32_t mfis_last_write_us;       /* +0x63C */
    uint32_t p1_hdr_cache_hits;        /* +0x640 */
    uint32_t p1_hdr_cache_misses;      /* +0x644 */
    uint32_t p1_hdr_cache_evicts;      /* +0x648 */
    uint32_t p1_hdr_cache_bytes;       /* +0x64C */
    uint32_t v420_s2_dram_flush_saved; /* +0x650 */
    uint32_t v420_s4_sdio_dedup_hits;  /* +0x654 */
    uint32_t v420_a4_dma_mva_hits;     /* +0x658 */
    uint32_t v420_a7_uhs2_polls;       /* +0x65C */

    /* Sub-Block I11 (144 B) + Sub-Block I12 (96 B) (+0x660..+0x74F, 240 B) */
    Gxo1HwProbeWifiDiag  wifi_diag;    /* +0x660..+0x6EF */
    Gxo1HwProbeModProofs mod_proofs;   /* +0x6F0..+0x74F */
} Gxo1HwProbeBlockI;                   /* Exact size = 1,872 B (0x750) — 0 B padding! */

_Static_assert(sizeof(Gxo1HwProbeBlockI) == 1872u, "Gxo1HwProbeBlockI must be exactly 1872 B (0x750)");

typedef struct {
    /* Header: 16 bytes (+0x000..+0x00F) */
    uint32_t magic;              /* +0x000: 'HWP2' */
    uint32_t tick_10ms;          /* +0x004 */
    uint32_t probe_seq;          /* +0x008 */
    uint32_t flags;              /* +0x00C: PRO_HWP_FLAG_* */

    /* Block A: ARMv7 Silicon, Cache, VFP, Timer, Wi-Fi & MMU CP15 Fingerprint: 96 bytes (+0x010..+0x06F) */
    uint32_t midr;               /* +0x010 */
    uint32_t mpidr;              /* +0x014 */
    uint32_t ctr;                /* +0x018 */
    uint32_t clidr;              /* +0x01C */
    uint32_t id_pfr0;            /* +0x020 */
    uint32_t id_pfr1;            /* +0x024 */
    uint32_t id_dfr0;            /* +0x028 */
    uint32_t id_mmfr0;           /* +0x02C */
    uint32_t id_isar0;           /* +0x030 */
    uint32_t sctlr;              /* +0x034 */
    uint32_t actlr;              /* +0x038 */
    uint32_t cpacr;              /* +0x03C */
    uint32_t ttbr0;              /* +0x040 */
    uint32_t ttbr1;              /* +0x044 */
    uint32_t ttbcr;              /* +0x048 */
    uint32_t dacr;               /* +0x04C */
    uint32_t mvfr0;              /* +0x050 */
    uint32_t mvfr1;              /* +0x054 */
    uint32_t fpexc;              /* +0x058 */
    uint32_t tmr7_reload;        /* +0x05C */
    uint32_t ttbr0_mapped_mib;   /* +0x060 */
    uint32_t ttbr0_supersec_mib; /* +0x064 */
    uint32_t sta_ip_be;          /* +0x068 */
    uint32_t sta_gw_be;          /* +0x06C */

    /* Block B: Live Exposure Triangle, AE, Shutter, ISO, Aperture, RAW & Controls: 128 bytes (+0x070..+0x0EF) */
    int32_t  dotlcd_ss_out;      /* +0x070 */
    uint32_t dotlcd_iso_out;     /* +0x074 */
    uint32_t dotlcd_drange_out;  /* +0x078 */
    uint32_t dotlcd_exp_sts_out; /* +0x07C */
    uint32_t dotlcd_ccdraw_mode; /* +0x080 */
    uint32_t dotlcd_remain_cnt;  /* +0x084 */
    int32_t  in_shutter_speed;   /* +0x088 */
    uint32_t reccont_04;         /* +0x08C: $INPUT+0x04 (0x01C97EBC) drive/mode word (NOT RecCont; ABI name kept) */
    uint32_t in_focal_u32;       /* +0x090 */
    uint32_t recinfo_ptr;        /* +0x094 */
    uint32_t menu_tbl;           /* +0x098 */
    uint32_t menu_cur_idx;       /* +0x09C */
    uint32_t rec_target_pos;     /* +0x0A0 */
    uint32_t rec_near_pos;       /* +0x0A4 */
    uint32_t rec_far_pos;        /* +0x0A8 */
    uint32_t rec_focal_x10;      /* +0x0AC */
    uint16_t dotlcd_fnum_out;    /* +0x0B0 */
    uint16_t bkup_fnum;          /* +0x0B2 */
    uint16_t in_sens_gain_hi;    /* +0x0B4 */
    uint16_t last_scr_no;        /* +0x0B6 */
    uint16_t info_focal_u16;     /* +0x0B8 */
    uint16_t cfg_ac_thresh_u16;  /* +0x0BA */
    int8_t   in_exposure;        /* +0x0BC */
    uint8_t  bkup_exposure;      /* +0x0BD */
    uint8_t  dotlcd_exp_meter;   /* +0x0BE */
    uint8_t  info_cur_exp_ind;   /* +0x0BF */
    uint8_t  in_iso;             /* +0x0C0 */
    uint8_t  in_iso_limit;       /* +0x0C1 */
    uint8_t  bkup_iso_auto_no;   /* +0x0C2 */
    uint8_t  in_photometry;      /* +0x0C3 */
    uint8_t  in_shutter_type;    /* +0x0C4 */
    uint8_t  in_shutter_ctrl;    /* +0x0C5 */
    uint8_t  bkup_shutter_type;  /* +0x0C6 */
    uint8_t  bkup_shutter_m;     /* +0x0C7 */
    uint8_t  in_aperture_ring;   /* +0x0C8 */
    uint8_t  in_focus_mode;      /* +0x0C9 */
    uint8_t  in_drange;          /* +0x0CA */
    uint8_t  bkup_drange;        /* +0x0CB */
    uint8_t  bkup_quality;       /* +0x0CC */
    uint8_t  bkup_ccdraw;        /* +0x0CD */
    uint8_t  in_ccdraw;          /* +0x0CE */
    uint8_t  info_raf_quality;   /* +0x0CF */
    uint8_t  bkup_filmsim;       /* +0x0D0 */
    uint8_t  bkup_drive_still;   /* +0x0D1 */
    uint8_t  bkup_powoff_drive;  /* +0x0D2 */
    uint8_t  bkup_powoff_qual;   /* +0x0D3 */
    uint8_t  info_drive_dial;    /* +0x0D4 */
    uint8_t  info_sp_mode_dial;  /* +0x0D5 */
    uint8_t  info_ae_lock;       /* +0x0D6 */
    uint8_t  bkup_blur_mode;     /* +0x0D7 */
    uint8_t  dotlcd_blur;        /* +0x0D8 */
    uint8_t  in_blur_mode;       /* +0x0D9 */
    uint8_t  in_lens_blur_kind;  /* +0x0DA */
    uint8_t  in_lens_ois_mode;   /* +0x0DB */
    uint8_t  in_lens_kind;       /* +0x0DC */
    uint8_t  info_lens_power;    /* +0x0DD */
    uint8_t  info_lens_ois_err;  /* +0x0DE */
    uint8_t  info_mf_dist_flag;  /* +0x0DF */
    int8_t   in_af_area_x;       /* +0x0E0 */
    int8_t   in_af_area_y;       /* +0x0E1 */
    uint8_t  in_af_size_x;       /* +0x0E2 */
    uint8_t  in_af_size_y;       /* +0x0E3 */
    uint8_t  sw_still_movie_bit; /* +0x0E4 */
    uint8_t  ui_mode;            /* +0x0E5 */
    uint8_t  sys_mode;           /* +0x0E6 */
    uint8_t  mode_dial;          /* +0x0E7 */
    uint8_t  af_status;          /* +0x0E8 */
    uint8_t  bis_active_prof;    /* +0x0E9 */
    uint8_t  bis_err;            /* +0x0EA */
    uint8_t  bis_comm_err;       /* +0x0EB */
    uint8_t  sw_row31_movie;     /* +0x0EC */
    uint8_t  sw_row32_still;     /* +0x0ED */
    uint8_t  dotlcd_bg_flag;     /* +0x0EE */
    uint8_t  probe_reason;       /* +0x0EF */

    /* Block C: Lens Substruct (64 B) + BISCOM App (64 B) + Power/Thermal/USB/Storage (32 B): 160 B (+0x0F0..+0x18F) */
    uint8_t  lens_sub_raw[64];   /* +0x0F0..+0x12F */
    uint8_t  bis_app_raw[64];    /* +0x130..+0x16F */
    uint32_t batt_soc_pct;       /* +0x170 live 1..100 if valid, otherwise slot-0 latch */
    uint16_t batt_temp_dk;       /* +0x174 */
    uint16_t batt_vbat_adc;      /* +0x176 */
    int16_t  batt_temp_c;        /* +0x178 */
    uint8_t  batt_gauge_valid;   /* +0x17A */
    uint8_t  batt_present;       /* +0x17B */
    uint8_t  usbc_pd;            /* +0x17C legacy name, VBUS present (no negotiation inference) */
    uint8_t  usbc_chg;           /* +0x17D */
    uint8_t  usbc_packed;        /* +0x17E */
    uint8_t  batt_slot;          /* +0x17F */
    uint8_t  batt_sts;           /* +0x180 */
    uint8_t  batt_therm_sts;     /* +0x181 */
    uint8_t  temp_warn_raw[6];   /* +0x182..+0x187 */
    uint8_t  recinfo_shake_warn; /* +0x188: RecInfo+0x6A7 camera-shake warn ("手振れ", R2-P0-7) */
    uint8_t  recinfo_af_warn;    /* +0x189: RecInfo+0x6B1 AF warn status 0=OK/1=NG/2=IDLE (R2-P0-7) */
    uint8_t  usb_mode;           /* +0x18A */
    uint8_t  usb_link;           /* +0x18B */
    uint8_t  usb_cfg;            /* +0x18C */
    uint8_t  card_storing_bits;  /* +0x18D */
    uint8_t  panel_eco_bits;     /* +0x18E */
    uint8_t  sta_conn_flag;      /* +0x18F */

    /* Block D: Full Runtime Mod Health (208 B): (+0x190..+0x25F) */
    uint32_t guard_reject_total; /* +0x190 */
    uint32_t guard_last_err;     /* +0x194 */
    uint32_t guard_last_lr;      /* +0x198 */
    uint32_t guard_last_bad;     /* +0x19C */
    uint32_t guard_min_sp[4];    /* +0x1A0..+0x1AF */
    uint32_t guard_max_sp[4];    /* +0x1B0..+0x1BF */
    uint32_t guard_hook_cnt[4];  /* +0x1C0..+0x1CF */
    uint32_t v34_telem[11];      /* +0x1D0..+0x1FB */
    uint32_t lnd_telem[12];      /* +0x1FC..+0x22B */
    uint32_t mfis_stacks;        /* +0x22C */
    uint32_t mfis_kept_total;    /* +0x230 */
    uint32_t mfis_rej_total;     /* +0x234 */
    uint32_t burst_completed;    /* +0x238 */
    uint32_t burst_fires;        /* +0x23C */
    uint32_t burst_aborts;       /* +0x240 */
    uint32_t ai_dir_apply_cnt;   /* +0x244 */
    uint32_t ai_dir_packed;      /* +0x248 */
    uint32_t key_queue_ptr;      /* +0x24C */
    uint32_t wlan_hdl;           /* +0x250 */
    uint32_t dhcp_abort_u32;     /* +0x254 */
    uint32_t v47_eye_fast_skips; /* +0x258 */
    uint32_t pad_d0;             /* +0x25C */

    /* Block E: IMX461 Shadow + Driver Slice + CFGDATA + TTBR0 Samples + Safe LCDC1 (256 B): (+0x260..+0x35F) */
    uint32_t imx461_key_regs[24];/* +0x260..+0x2BF */
    uint8_t  imx_drv_raw[64];    /* +0x2C0..+0x2FF */
    uint32_t cfgdata_ptr;        /* +0x300 */
    uint32_t cfg_lcd_slots_be[5];/* +0x304..+0x317 */
    uint32_t cfg_hcg_bytes_u32;  /* +0x318 */
    uint32_t hcg_flags_u32;      /* +0x31C */
    uint32_t ttbr0_samples[12];  /* +0x320..+0x34F */
    uint32_t lcdc1_layer_en;     /* +0x350 */
    uint32_t lcdc1_osd_lo;       /* +0x354 */
    uint32_t lcdc1_vid_hi;       /* +0x358 */
    uint32_t lcdc1_vid_lo;       /* +0x35C */

    /* Block F: Complete Live 4 GiB TTBR0 L1 MMU Map Bitmap (512 B): (+0x360..+0x55F) */
    uint8_t  ttbr0_l1_bitmap[512]; /* +0x360..+0x55F */

    /* Block G: High-Value Read-Only Raw Discovery Windows (672 B): (+0x560..+0x7FF) */
    union {
        uint8_t batt_ctrl_raw[256]; /* +0x560..+0x65F */
        struct {
            uint8_t  batt_before_latch[0x54];
            uint32_t batt_soc_latch_pct; /* +0x5B4 */
            uint8_t  batt_before_live[0xE0 - 0x58];
            uint16_t batt_soc_live_pct;  /* +0x640 */
        };
    };
    uint8_t  lens_head_raw[128]; /* +0x660..+0x6DF */
    uint8_t  input_exp_raw[128]; /* +0x6E0..+0x75F */
    uint8_t  dotlcd_out_raw[160];/* +0x760..+0x7FF */

    /* Block H (F13): Read-Only Stock Fault Latches & ERR_SYSTEM_HALT Forensic Block (160 B): (+0x800..+0x89F) */
    uint8_t  cur_err_disp;           /* +0x800 */
    uint8_t  shutter_err;            /* +0x801 */
    uint8_t  shutter_err_retry;      /* +0x802 */
    uint8_t  miz_err_status;         /* +0x803 */
    uint8_t  miz_err_disp;           /* +0x804 */
    uint8_t  rec_err_flag;           /* +0x805 */
    uint8_t  still_write_err;        /* +0x806 */
    uint8_t  halt_tid;               /* +0x807 */
    uint8_t  lens_err_raw[11];       /* +0x808..+0x812 */
    uint8_t  hlog_reentry;           /* +0x813 */
    uint16_t halt_subcode;           /* +0x814 */
    uint16_t trace_cursor;           /* +0x816 offset into 16 KiB ring, 0 if unavailable */
    int32_t  last_api_err;           /* +0x818 */
    uint32_t err_disp_cmd_id;        /* +0x81C */
    uint64_t dw_err_status[2];       /* +0x820..+0x82F */
    uint64_t dw_err_disp_status[2];  /* +0x830..+0x83F */
    uint32_t halt_ms;                /* +0x840 stock whole seconds x 1000 */
    uint32_t halt_lr;                /* +0x844 */
    union {
        uint8_t halt_tag[80];        /* +0x848..+0x897 legacy byte view */
        struct {
            uint8_t  halt_text[31];  /* +0x848 ASCII text[30], NUL at +30 */
            uint8_t  stm_nonempty;   /* +0x867 former padding, nonempty slot heads */
            uint32_t halt_args[12];  /* +0x868..+0x897 unmodified binary words */
        };
    };
    uint32_t recr_mem_handle;        /* +0x898 */
    int16_t  recr_pool_tag;          /* +0x89C */
    uint8_t  bis_err_mirror;         /* +0x89E */
    uint8_t  bis_comm_err_mirror;    /* +0x89F */

    /* Block I (v0.4.21 Master Spec): Sub-Blocks I1..I12 (1,872 B): (+0x8A0..+0xFEF) */
    Gxo1HwProbeBlockI block_i;       /* +0x8A0..+0xFEF */

    /* Encrypt-then-MAC Tag: 16 bytes (+0xFF0..+0xFFF, HMAC-SHA256 "HWP2") */
    uint8_t  probe_mac[16];          /* +0xFF0..+0xFFF */
} Gxo1HwProbePayload;                /* Total = 4,096 B EXACT (4,080 B body + 16 B MAC) */

typedef Gxo1HwProbePayload Gxo1HwProbePayloadV2;

_Static_assert(__builtin_offsetof(Gxo1HwProbeBlockI, dmex_reserved) == 0x3B7u, "PB depth");
_Static_assert(__builtin_offsetof(Gxo1HwProbeBlockI, lens_reserved) == 0x483u, "PB cancel low");
_Static_assert(__builtin_offsetof(Gxo1HwProbeBlockI, ibis_reserved) == 0x4FFu, "PB cancel high");
_Static_assert(sizeof(Gxo1HwProbePayload) == 4096u, "Gxo1HwProbePayload (HWP2) must be exactly 4096 bytes");
_Static_assert(__builtin_offsetof(Gxo1HwProbePayload, batt_soc_latch_pct) == 0x5B4u, "BATT+0x54");
_Static_assert(__builtin_offsetof(Gxo1HwProbePayload, batt_soc_live_pct) == 0x640u, "BATT+0xE0");
_Static_assert(__builtin_offsetof(Gxo1HwProbePayload, halt_args) == 0x868u, "ImsHalt args at +32");
_Static_assert(__builtin_offsetof(Gxo1HwProbePayload, block_i) == 2208u, "Block I must start at +0x8A0 (2208)");
_Static_assert(__builtin_offsetof(Gxo1HwProbePayload, block_i.exte_raw_c_f64_bits) == 0xA10u, "I2 must be 16B aligned @ +0xA10");
_Static_assert(__builtin_offsetof(Gxo1HwProbePayload, block_i.wifi_diag) == 0xF00u, "I11 must start at +0xF00");
_Static_assert(__builtin_offsetof(Gxo1HwProbePayload, block_i.mod_proofs) == 0xF90u, "I12 must start at +0xF90");
_Static_assert(__builtin_offsetof(Gxo1HwProbePayload, probe_mac) == 0xFF0u, "probe_mac must be at +0xFF0");

/* ============================================================================
 * 3. Pure-Integer Host-Testable Core & Bare-Metal Collector + DMEX Hook API
 * ============================================================================ */

void gfx_pro_hw_probe_pack_halt(Gxo1HwProbePayload *p, const volatile uint8_t *text,
                                const volatile uint32_t *args, uint32_t seconds);
uint32_t gfx_pro_hw_probe_pack_power(Gxo1HwProbePayload *p, uint8_t vbus, uint8_t charging,
                                     uint8_t dc_coupler, uint32_t latch, uint16_t live);
uint32_t gfx_pro_hw_probe_check_trace(Gxo1HwProbePayload *p, const volatile uint32_t *ring,
                                      const volatile uint32_t *cursor);
uint32_t gfx_pro_hw_probe_check_stm(Gxo1HwProbePayload *p, const volatile uint8_t *slots);
void gfx_pro_hw_probe_pack_ttbr0_bitmap(const uint32_t *l1_table_4096,
                                        uint8_t out_bitmap[512],
                                        uint32_t out_samples[12],
                                        uint32_t *out_mapped_mib,
                                        uint32_t *out_supersec_mib);

void gfx_pro_hw_probe_sanitize_ascii(uint8_t *dst, const uint8_t *src, uint32_t cap);

uint32_t gfx_pro_hw_probe_fingerprint(const Gxo1HwProbePayload *p);

uint32_t gfx_pro_hw_probe_should_send(uint32_t cur_fp,
                                      uint32_t *io_probe_seq,
                                      uint32_t *io_last_fp,
                                      uint32_t *io_hb_since_send);

void gfx_pro_hw_probe_reset_throttle(void);

const uint16_t *gfx_pro_hw_probe_imx461_offs(uint32_t *out_count);

/* Host-testable safety guard & math helpers for Block I1..I12 */
int32_t  gfx_pro_hw_probe_decode_tsens_s12(uint32_t raw_reg);
uint32_t gfx_pro_hw_probe_tmr7_ticks_to_us(uint32_t tmr7_ticks);
uint32_t gfx_pro_hw_probe_tmr7_elapsed_us(uint32_t tk0, uint32_t tk1,
                                          uint32_t t0, uint32_t t1,
                                          uint32_t reload);
uint32_t gfx_pro_hw_probe_check_dhd_canary(uint32_t net_if_id, uint32_t wlan_hdl,
                                           uint32_t dhd_ptr, uint32_t dhd_self_ptr);
uint32_t gfx_pro_hw_probe_scan_stack_free_bytes(const uint32_t *stack_words, uint32_t n_words);

/* v0.4.25 Track 2 & Track 1B zero-bloat HWP2 wire packers (host-testable!) */
void     gfx_pro_hw_probe_pack_pb_a7r6(uint32_t trace_count,
                                       uint32_t last_total_us, uint32_t last_io_us,
                                       uint32_t last_jdec_us, uint32_t last_resz_axi_us,
                                       uint32_t last_ui_to_pc_us, uint32_t last_cache_flags,
                                       uint32_t last_jdec_div, uint32_t last_file_type,
                                       uint32_t last_sdhci_nukes,
                                       uint32_t arena_a2_hits, uint32_t arena_b_hits,
                                       uint32_t prefetch_hits, uint32_t div_frames,
                                       uint32_t sdhci_nc_skips, uint32_t dvfs_defer_hits,
                                       uint32_t pyramid_deferred, uint32_t prefetch_cancels,
                                       uint32_t out_i10_0_to_3[4], uint32_t *out_i10_23);
uint32_t gfx_pro_hw_probe_pack_smp_mfis(uint32_t cores_used, uint32_t wait_us,
                                        uint32_t ghost_bail_pct, uint32_t jobs_total);

uint32_t gfx_pro_hw_probe_collect_hw(Gxo1HwProbePayload *out, uint32_t tick_10ms);

/* Piggyback once-per-boot peak CPU MHz calibration during authorized 0x1E DVFS bracket */
void gfx_pro_hw_probe_note_peak_cal_once(void);

/* 2-word #if PRO_OTA_ENABLE_HW_PROBE read-only DMEX hooks (0 words in --no-hw-probe!) */
uint32_t gfx_hwp_dmex_entry_hook(uint32_t r0, uint32_t r1_cfg, uint32_t r2_inA,
                                 uint32_t r3_inB, uint32_t sp0_out);
void     gfx_hwp_dmex_sram_snap_hook(void);

#ifdef __cplusplus
}
#endif

#endif /* GFX100S_PRO_HW_PROBE_H */
