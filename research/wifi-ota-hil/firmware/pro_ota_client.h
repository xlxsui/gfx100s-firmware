/*
 * GFX100S v2.13 Lightweight Wireless OTA Client & SD Diagnostic Logger (`pro_ota_client.h`)
 *
 * Protocol GXO1 v3 — Stealth Knock + Mutual Challenge + Ephemeral E2E Encryption:
 *   - Camera is a THIN CLIENT; VM stays 100% SILENT to scanners until a valid 32-byte
 *     authenticated Knock arrives (client_nonce[16] || HMAC-SHA256 tag[16]).
 *   - VM responds with 32-byte signed Challenge (server_nonce[16] || HMAC tag[16]).
 *   - Both sides derive independent ephemeral session keys (k_enc, k_mac) bound to
 *     (server_nonce, client_nonce); HELLO, SDLOG, DECISION, and firmware DATA_CHUNK
 *     are all encrypted with SHA-256-CTR (k_enc) + Encrypt-then-MAC (k_mac) + SHA-256!
 *   - Zero HTTP/JSON parsing on camera, zero heap/malloc, zero libc, zero NEON/D16..D31/div64.
 *   - Zero internal NOR writes, zero stock BKUP NVRAM writes.
 */

#ifndef GFX100S_PRO_OTA_CLIENT_H
#define GFX100S_PRO_OTA_CLIENT_H

#include <stdint.h>
#include "pro_bg_wifi.h"
#include "pro_media_busy.h"
#include "pro_hw_probe.h"

#ifdef __cplusplus
extern "C" {
#endif

/* ============================================================================
 * 1. Verified GFX100S v2.13 Firmware Addresses (pure 2.13 RAM disassembly)
 * ============================================================================ */

#define PRO_OTA_SHARED_ADDR         0x0089B000u /* 1 KiB: ProOtaSharedState (0x0089B000..0x0089B3FF) */
#define PRO_OTA_IO_BUF_ADDR         0x0089C000u /* 4 KiB: static network & SD chunk buffer (0x0089C000..0x0089CFFF) */
#define PRO_OTA_IO_BUF_SIZE         4096u
/* v0.4.16: Relocated out of 0x0089D000..0x0089EFFF so gfx-ota stack NEVER overlaps
 * PRO_FMT_MOV_EXT_STATE (0x0089E000) or PRO_VID_BR_MODE_PTR..PRO_MOV_FMT_MODE_PTR (0x0089E100..03)! */
#define PRO_OTA_STACK_ADDR          0x04B10000u /* 16 KiB: permanent task stack (0x04B10000..0x04B13FFF) */
#define PRO_OTA_STACK_SIZE          16384u
#define PRO_OTA_TX_COALESCE_ADDR    0x04B18000u /* 8 KiB verified-free Bank-0 SDRAM TX coalesce buf (0x04B18000..0x04B19FFF) */

#define PRO_OTA_RTOS_TASK_ID        202u
#define PRO_OTA_RTOS_TASK_PRIO      13u

/* Verified v2.13 RTOS APIs */
#define PRO_OTA_FW_FLG_CREATE       0x0004B154u /* int cre_flg(uint32_t flgid, const uint32_t pk_cflg[2]) */
#define PRO_OTA_FW_TASK_CREATE      0x0004C270u
#define PRO_OTA_FW_TASK_AFFINITY    0x00056408u /* int set_task_affinity(uint32_t tid, uint32_t core_mask) */
#define PRO_OTA_FW_TASK_NAME        0x00059578u
#define PRO_OTA_FW_DVFS_SET         0x011F76A0u /* int dvfs_set(uint32_t slot_id, uint32_t mode) */
#define PRO_OTA_DVFS_CUSTOM_SLOT    0x1Eu       /* Slot 30: proven 100% unused across all 85 stock callers */
#define PRO_OTA_FW_DLY_TSK          0x012B7B58u
#define PRO_OTA_FW_TICK_GET         0x012B7148u
#define PRO_OTA_FW_TMR7_CUR         0xFFF3C348u /* 54 MHz free-running hardware counter */

/* Verified v2.13 FileX Synchronous SD Card APIs */
#define PRO_OTA_FW_FS_DRIVE_LETTER  0x012B2DA8u
#define PRO_OTA_FW_FS_OPEN          0x012B38B8u
#define PRO_OTA_FW_FS_CLOSE         0x012B39B4u
#define PRO_OTA_FW_FS_READ          0x012B3A20u
#define PRO_OTA_FW_FS_WRITE         0x012B3B08u
#define PRO_OTA_FW_FS_SEEK          0x012B3BF0u

/* Verified v2.13 Treck/Elmic KASAGO BSD Socket APIs */
#define PRO_OTA_FW_INET_ADDR        0x043BBE40u
#define PRO_OTA_FW_HTONS            0x043BBDF0u
#define PRO_OTA_FW_HTONL            0x043BBDBCu
#define PRO_OTA_FW_SOCKET           0x043BBE70u
#define PRO_OTA_FW_CONNECT          0x043BC050u
#define PRO_OTA_FW_SELECT           0x043BC030u
#define PRO_OTA_FW_RECV             0x043BBFA0u
#define PRO_OTA_FW_SEND             0x043BBF90u
#define PRO_OTA_FW_SETSOCKOPT       0x043BC010u /* int setsockopt(int s, int lvl, int opt, const void *val, int len) */
typedef int (*ProOtaSetSockOpt)(int, int, int, const void *, int);
void pro_ota_tune_tcp(int fd, ProOtaSetSockOpt set_opt);
#define PRO_OTA_FW_CLOSE_SOCK       0x043BC060u
#define PRO_OTA_FW_SET_BLOCKING     0x043BC070u
#define PRO_OTA_FW_GET_SOCK_ERR     0x043BC080u
#define PRO_OTA_FW_GET_IP_CFG       0x043BC134u /* void *tfGetIpConfig(u32 wlan_hdl, u32 idx) -> +0x0C ip, +0x14 gw */
#define PRO_OTA_FW_WLAN_HANDLE_ADDR 0x03BC52D8u
#define PRO_OTA_FW_STA_CONN_FLAG    0x03B0FA69u /* u8: [0x03B0F9D4 + 0x95], 1 = STA joined & DHCP done */
#define PRO_OTA_FW_DHCP_ABORT_ADDR  0x03B7B230u /* u32: 0 = normal, !=0 = DHCP cancel flag */

/* Verified v2.13 Hook Sites & Expected Original Opcodes */
#define PRO_OTA_HOOK_UI_BOOT_ADDR   0x020AC5F8u /* exp 0xE92D48F0, 1-word B, resume +4 */
#define PRO_OTA_HOOK_AP_START_ADDR  0x04395964u /* exp 0xE92D4870, 2-word LDR PC, resume +8 */
#define PRO_OTA_HOOK_AP_STOP_ADDR       0x04395A44u /* exp 0xE92D4800, 2-word LDR PC, resume +8 */
#define PRO_OTA_HOOK_STA_JOIN_ADDR      0x0438EF54u /* exp 0xE92D4FF0, 2-word LDR PC, resume +8 */
#define PRO_OTA_HOOK_WLAN_DN_APSTA_ADDR 0x043BC294u /* exp 0xE92D4800, 2-word LDR PC, resume +8 -> 0x043BC29C (bl 0x044A6BF4) */
#define PRO_OTA_HOOK_WLAN_DN_ADDR       0x043BC2CCu /* exp 0xE92D4800, 2-word LDR PC, resume +8 */

/* Verified v2.13 Hardware Telemetry, Card-Busy & Read-Only IBIS/Level Addresses
 * R2-P0-1: Dead 0x0186DA30/0x0186DC80 replaced by pro_media_busy.h! */
#define PRO_OTA_FW_BATT_SOC_PCT     0x01C5F134u
#define PRO_OTA_FW_BATT_TEMP_C      0x01C5F1A8u
#define PRO_OTA_FW_UI_MODE          0x01CBFC98u
#define PRO_OTA_FW_SYS_MODE         0x01CBFC9Du

/* Verified v2.13 section5 BSS Read-Only IBIS (TSK_BISCOM) & Level (TSK_LEVELSENS) Windows */
#define PRO_OTA_FW_LEVELSENS_ADDR   0x018798D0u /* 304 B: Roll/Pitch/Accel3/Orient */
#define PRO_OTA_FW_BIS_FLAGS_ADDR   0x01879CB0u /* 128 B: BISCOM flags & config bytes */
#define PRO_OTA_FW_BIS_CTRL_ADDR    0x01BE6480u /*  64 B: TSK_BISCOM ctrl block */
#define PRO_OTA_FW_BIS_LIVE_ADDR    0x01C66974u /* 512 B: TSK_BISCOM SPI2 live state */

/* KASAGO constants */
#define PRO_OTA_AF_INET             2
#define PRO_OTA_SOCK_STREAM         1
#define PRO_OTA_MSG_DONTWAIT        0x80
#define PRO_OTA_ERR_WOULDBLOCK      235
#define PRO_OTA_ERR_INPROGRESS      236

/* SD Card Log & OTA safety limits */
#define PRO_OTA_SDLOG_MAX_BYTES     (128u * 1024u)
#define PRO_OTA_FFBOOT_MAX_BYTES    (2u * 1024u * 1024u)
#define PRO_OTA_FFINIT_MAX_BYTES    (128u * 1024u)
#define PRO_OTA_HYB2_OFFSET         0x00040000u
#define PRO_OTA_HYB2_MAGIC          0x32425948u /* "HYB2" */

/* ============================================================================
 * 2. GXO1 v3 Binary Wire Protocol (Stealth Knock + SHA-256-CTR + Encrypt-then-MAC)
 * ============================================================================ */

#define GXO1_MAGIC                  0x314F5847u /* 'GXO1' */
#define GXO1_PROTO_VER              3u
#define GXO1_DEFAULT_PORT           18765u
#define GXO1_MAX_CHUNK              4096u
#define GXO1_NONCE_LEN              16u
#define GXO1_MAC_LEN                16u         /* 128-bit truncated HMAC-SHA256 */
#define GXO1_KNOCK_LEN              32u         /* client_nonce[16] || knock_mac[16] */
#define GXO1_CHALLENGE_LEN          32u         /* server_nonce[16] || chal_mac[16] */
#define GXO1_SHA256_LEN             32u
#define GXO1_SECRET_LEN             32u

/* Unique CTR stream IDs per session (never reuse (k_enc, stream_id, offset)!) */
enum {
    GXO1_STREAM_HELLO         = 1u,
    GXO1_STREAM_SDLOG         = 2u,
    GXO1_STREAM_DECISION      = 3u,
    GXO1_STREAM_DATA_PRIMARY  = 4u, /* HOTSWAP slot OR SD_OTA ffboot.bin */
    GXO1_STREAM_DATA_FFINIT   = 5u, /* SD_OTA ffinit.bin */
    GXO1_STREAM_BIS_SNAP      = 6u, /* Read-only BISCOM + LEVELSENS telemetry */
    GXO1_STREAM_DIAG_EXT      = 7u, /* Extended M1 + M2 + M3 heartbeat diagnostics */
    GXO1_STREAM_AI_FRAME      = 8u, /* Encrypted 320x240 live/playback JPEG upload */
    GXO1_STREAM_HUD_OVERLAY   = 9u, /* Encrypted 4-bit RLE Chinese HUD download */
    GXO1_STREAM_HIL_RES       = 11u,
    GXO1_STREAM_HW_PROBE      = 10u /* [TEMP-HW-PROBE] Read-only HW/FW capability probe */
};

enum {
    GXO1_CMD_HELLO        = 1u,
    GXO1_CMD_PUSH_SDLOG   = 2u,
    GXO1_CMD_SDLOG_END    = 3u,
    GXO1_CMD_DECISION     = 4u,
    GXO1_CMD_DATA_CHUNK   = 5u,
    GXO1_CMD_ACK          = 6u,
    GXO1_CMD_ERR          = 7u,
    GXO1_CMD_PUSH_BIS     = 8u,
    GXO1_CMD_PUSH_DIAG_EXT= 9u,
    GXO1_CMD_AI_FRAME     = 10u,
    GXO1_CMD_AI_END       = 11u,
    GXO1_CMD_PUSH_HW_PROBE= 12u,
    GXO1_CMD_PUSH_HIL_RES = 13u
};

enum {
    GXO1_ACT_IDLE         = 0u,
    GXO1_ACT_HOTSWAP      = 1u,
    GXO1_ACT_SD_OTA       = 2u,
    GXO1_ACT_CLEAR_SDLOG  = 3u,
    GXO1_ACT_HUD_OVERLAY  = 4u,
    GXO1_ACT_HIL_TEST     = 5u
};

enum {
    GXO1_OK               = 0u,
    GXO1_ERR_BAD_MAGIC    = 1u,
    GXO1_ERR_BAD_CRC      = 2u,
    GXO1_ERR_BAD_LEN      = 3u,
    GXO1_ERR_BAD_SLOT     = 4u,
    GXO1_ERR_SD_OPEN      = 5u,
    GXO1_ERR_SD_IO        = 6u,
    GXO1_ERR_VERIFY_FAIL  = 7u,
    GXO1_ERR_HYB2_MAGIC   = 8u,
    GXO1_ERR_CARD_BUSY    = 9u,
    GXO1_ERR_IO_TIMEOUT   = 10u,
    GXO1_ERR_AUTH_FAIL    = 11u
};

typedef struct {
    uint32_t magic;      /* 'GXO1' */
    uint16_t cmd;        /* GXO1_CMD_* */
    uint16_t flags;      /* action / status */
    uint32_t seq;        /* sequence or byte offset */
    uint32_t total_len;  /* total payload length */
    uint32_t chunk_len;  /* payload length in this frame (0..4096) */
    uint32_t crc32;      /* IEEE CRC-32 of payload bytes */
} Gxo1Header;

typedef struct {
    uint32_t test_id, op;
    union {
        struct { uint32_t arg0, arg1, arg2; };
        uint32_t args[3];
    };
    uint32_t arm_magic, max_temp_c, reserved;
} Gxo1HilTestReq;
typedef struct {
    uint32_t magic, test_id, op, status, done_steps, elapsed_ms;
    uint32_t min_us, p50_us, p95_us, max_us, die_c_x10, aux[5];
    uint8_t mac[16];
} Gxo1HilTestRes;
_Static_assert(sizeof(Gxo1HilTestReq)==32 && sizeof(Gxo1HilTestRes)==80, "HIL wire ABI");

/* Payload of GXO1_CMD_HELLO (1640 bytes = 1624 encrypted body + 16-byte EtM HMAC-SHA256)
 * On the wire, bytes [0..0x657] are encrypted with SHA-256-CTR(k_enc, STREAM_HELLO, 0),
 * and hello_mac[16] = HMAC-SHA256(k_mac, "HLLO" || ciphertext[0..0x657])[0..15]. */
typedef struct {
    uint32_t proto_ver;       /* +0x00: GXO1_PROTO_VER (3) */
    uint32_t build_tag;       /* +0x04: e.g. 0x00000201 for v0.2.1 */
    uint32_t active_slot;     /* +0x08: 0=A, 1=B */
    uint32_t generation;      /* +0x0C: ProAbHeader.generation */
    uint32_t slot_a_base;     /* +0x10 */
    uint32_t slot_b_base;     /* +0x14 */
    uint32_t slot_cap;        /* +0x18 */
    uint32_t wifi_mode;       /* +0x1C: 0=none, 1=AP, 2=STA */
    uint32_t batt_soc_pct;    /* +0x20 */
    int32_t  batt_temp_c;     /* +0x24 */
    uint32_t usbc_pd;         /* +0x28 legacy wire name, VBUS or active charging */
    uint32_t ui_sys_mode;     /* +0x2C */
    uint32_t ota_sessions;    /* +0x30 */
    uint32_t ota_hotswaps;    /* +0x34 */
    uint32_t ota_sd_writes;   /* +0x38 */
    uint32_t ota_last_err;    /* +0x3C */
    uint32_t sdlog_bytes;     /* +0x40 */
    uint32_t tick_10ms;       /* +0x44 */
    uint32_t session_nonce[4];/* +0x48: 128-bit fresh per-session challenge nonce */
    uint32_t abm1_raw[16];    /* +0x58: 64 B ProAbHeader */
    uint32_t crsh_raw[32];    /* +0x98: 128 B ProDiagCrash */
    uint32_t prot_raw[16];    /* +0x118: 64 B ProLcdcShadow */
    uint32_t prf1_raw[48];    /* +0x158: 192 B ProPerfRing */
    uint32_t dlog_raw[272];   /* +0x218: 1088 B ProDiagRing */
    uint8_t  hello_mac[16];   /* +0x658: HMAC-SHA256(k_mac, "HLLO" || ciphertext[0..0x657])[0..15] */
} Gxo1HelloPayload;           /* Total = 1640 bytes */

/* Every GXO1_CMD_DECISION payload begins with 16-byte Encrypt-then-MAC:
 *   HMAC-SHA256(k_mac, "DECN" || u16(cmd) || u16(flags) || body_ct)[0..15]
 * Followed by body_ct encrypted with SHA-256-CTR(k_enc, STREAM_DECISION, 0):
 *   - ACT_IDLE / ACT_CLEAR_SDLOG: 0-byte body (total chunk_len = 16)
 *   - ACT_HOTSWAP: Gxo1HotSwapMeta (1088 bytes, total chunk_len = 1104)
 *   - ACT_SD_OTA:  Gxo1SdOtaMeta   (80 bytes,   total chunk_len = 96) */
typedef struct {
    uint32_t target_slot;      /* 0=A, 1=B (must != active_slot) */
    uint32_t slot_len;         /* 1..524288 */
    uint32_t slot_crc32;       /* IEEE CRC-32 */
    uint32_t disp_crc32;       /* IEEE CRC-32 of dispatch_words[256] */
    uint8_t  slot_sha256[32];  /* Full cryptographic SHA-256 of slot binary */
    uint32_t reserved[4];
    uint32_t dispatch_words[256]; /* 1024-byte target dispatch table */
} Gxo1HotSwapMeta;             /* 1088 bytes */

typedef struct {
    uint32_t ffboot_len;
    uint32_t ffboot_crc32;
    uint32_t ffinit_len;
    uint32_t ffinit_crc32;
    uint8_t  ffboot_sha256[32];
    uint8_t  ffinit_sha256[32];
} Gxo1SdOtaMeta;               /* 80 bytes */

#define GXO1_BIS_SNAP_MAGIC         0x53534942u /* 'BISS' */
#define GXO1_DIAG_EXT_MAGIC         0x31545844u /* 'DXT1' */

/* Payload of GXO1_CMD_PUSH_DIAG_EXT (352 bytes = 336 B encrypted body + 16 B EtM MAC)
 * Encrypted with SHA-256-CTR(k_enc, GXO1_STREAM_DIAG_EXT, 0),
 * ext_mac[16] = HMAC-SHA256(k_mac, "DXT1" || ciphertext[0..335])[0..15]. */
typedef struct {
    uint32_t magic;                /* +0x00: 'DXT1' */
    uint32_t tick_10ms;            /* +0x04 */
    /* Live LCDC1 Video Plane & UI State */
    uint32_t layer_en;             /* +0x08 */
    uint32_t vid_addr_hi;          /* +0x0C */
    uint32_t vid_addr_lo;          /* +0x10 */
    uint32_t vid_pitch_bytes;      /* +0x14 */
    uint16_t vid_w;                /* +0x18 */
    uint16_t vid_h;                /* +0x1A */
    uint16_t osd_w;                /* +0x1C */
    uint16_t osd_h;                /* +0x1E */
    uint8_t  ui_mode;              /* +0x20 */
    uint8_t  sys_mode;             /* +0x21 */
    uint8_t  stock_menu;           /* +0x22 */
    uint8_t  mode_dial;            /* +0x23 */
    uint8_t  af_status;            /* +0x24 */
    uint8_t  mf_mode;              /* +0x25 */
    uint8_t  hud_mode;             /* +0x26 */
    uint8_t  ibis_grade;           /* +0x27 */
    /* Live M1 IBIS & Level Telemetry */
    int16_t  ibis_x;               /* +0x28 */
    int16_t  ibis_y;               /* +0x2A */
    int16_t  ibis_roll;            /* +0x2C */
    uint8_t  ibis_margin_pct;      /* +0x2E */
    uint8_t  tilt_warn;            /* +0x2F */
    int16_t  level_roll_ddeg;      /* +0x30 */
    int16_t  level_pitch_ddeg;     /* +0x32 */
    uint32_t light_sleep_triggers; /* +0x34 */
    uint32_t light_bl_toggles;     /* +0x38 */
    uint32_t zero_shake_waits;     /* +0x3C */
    uint32_t zero_shake_improved;  /* +0x40 */
    uint32_t last_s2_wait_ms;      /* +0x44 */
    /* Live Image Metrics & Local Blur Fuse */
    uint32_t sharpness;            /* +0x48 */
    uint8_t  luma_mean;            /* +0x4C */
    uint8_t  shadow_clip_pct;      /* +0x4D */
    uint8_t  hl_clip_pct;          /* +0x4E */
    uint8_t  contrast_span;        /* +0x4F */
    uint32_t shots_checked;        /* +0x50 */
    uint32_t blur_alerts_total;    /* +0x54 */
    uint8_t  blur_alert_active;    /* +0x58 */
    uint8_t  last_blur_reason;     /* +0x59 */
    uint16_t s2_ibis_peak;         /* +0x5A */
    uint32_t pre_shot_sharpness;   /* +0x5C */
    uint32_t last_post_sharpness;  /* +0x60 */
    /* M2 AI Pipeline & Fn3 Diagnostics */
    uint32_t ai_req_pending;       /* +0x64 */
    uint32_t ai_fast_reqs;         /* +0x68 */
    uint32_t ai_deep_live_reqs;    /* +0x6C */
    uint32_t ai_deep_play_reqs;    /* +0x70 */
    uint32_t ai_ok_cnt;            /* +0x74 */
    uint32_t ai_err_cnt;           /* +0x78 */
    uint32_t ai_last_err;          /* +0x7C */
    uint32_t ai_last_rtt_ms;       /* +0x80 */
    uint32_t ai_last_jpeg_bytes;   /* +0x84 */
    uint32_t ai_last_overlay_seq;  /* +0x88 */
    uint8_t  ai_last_scene_id;     /* +0x8C */
    uint8_t  ai_auto_fast_en;      /* +0x8D */
    uint16_t s2_ibis_vel;          /* +0x8E */
    uint32_t fn3_short_live_cnt;   /* +0x90 */
    uint32_t fn3_short_play_cnt;   /* +0x94 */
    uint32_t fn3_long_hud_cnt;     /* +0x98 */
    uint32_t eye_trigger_cnt;      /* +0x9C */
    /* M3 Handheld-Aligned SW-DGO Diagnostics */
    uint32_t dgo_armed;            /* +0xA0 */
    uint32_t dgo_frames_fused;     /* +0xA4 */
    int16_t  dgo_last_dx;          /* +0xA8 */
    int16_t  dgo_last_dy;          /* +0xAA */
    uint32_t dgo_last_sad_before;  /* +0xAC */
    uint32_t dgo_last_sad_after;   /* +0xB0 */
    uint32_t dgo_last_hl_recov;    /* +0xB4 */
    uint32_t dhash_lo;             /* +0xB8 */
    uint32_t dhash_hi;             /* +0xBC */
    /* v0.4.2 Pro Telemetry (48 bytes @ +0xC0..+0xEF, exact replacement of reserved[12]) */
    uint8_t  hist16[16];           /* +0xC0..+0xCF: 16-bin luma histogram (0..100%) */
    uint8_t  luma_p98;             /* +0xD0: 98th-percentile luminance (0..255) */
    uint8_t  ettr_state;           /* +0xD1: PRO_AI_ETTR_* (0=OK, 1=CLIP!, 2=+EV) */
    uint8_t  pb_af_valid;          /* +0xD2: 1 if live Playback MakerNote AF parsed */
    uint8_t  pb_focus_mode;        /* +0xD3: 0=Auto, 1=Manual */
    uint16_t pb_af_mode;           /* +0xD4: 0=No, 1=Single, 256=Zone, 512=Wide/Track */
    uint16_t pb_focus_x;           /* +0xD6: MakerNote FocusPixel X */
    uint16_t pb_focus_y;           /* +0xD8: MakerNote FocusPixel Y */
    uint16_t pb_img_w;             /* +0xDA: Full-res image width */
    uint16_t pb_img_h;             /* +0xDC: Full-res image height */
    uint8_t  pb_face_cnt;          /* +0xDE: MakerNote detected faces */
    uint8_t  pb_eye_cnt;           /* +0xDF: MakerNote detected eyes */
    uint32_t rail_fast_skips;      /* +0xE0: S1 pre-energize 5ms shutter-rail skips */
    uint32_t rail_us_saved;        /* +0xE4: Cumulative shutter-lag us saved */
    uint8_t  lcd60_mode;           /* +0xE8: Rear LCD refresh setting (0=50, 1=60, 2=59.94) */
    uint8_t  pro_flags;            /* +0xE9: active optimization feature bitmask */
    uint16_t mfis_kept_rej;        /* +0xEA: v0.4.8 lo8=last_kept, hi8=last_rejected */
    uint32_t pb_meta_gen;          /* +0xEC: Monotonic Playback EXIF generation */
    /* v0.4.7 Pro Stills Telemetry (64 bytes @ +0xF0..+0x12F) */
    uint16_t focal_mm_x10;         /* +0xF0: Decoded live focal length (mm * 10, e.g. 450..1000) */
    uint16_t fnum_x10;             /* +0xF2: Decoded live F-number (F * 10, e.g. 40, 80, 110) */
    uint32_t focus_dist_mm;        /* +0xF4: Decoded focus distance (mm, 0xFFFFFFFF = INF) */
    uint32_t dof_near_mm;          /* +0xF8: Computed medium-format near DOF limit (mm) */
    uint32_t dof_far_mm;           /* +0xFC: Computed medium-format far DOF limit (mm, 0xFFFFFFFF=INF) */
    uint32_t hyperfocal_mm;        /* +0x100: Computed medium-format hyperfocal distance (mm) */
    uint16_t raw_fl_info;          /* +0x104: Raw 0x01CC04FE ($INFO uhFocalLength) */
    uint16_t raw_fl_x10;           /* +0x106: Raw *(0x01A45F60)+0x1A50 */
    uint16_t raw_fnum_dotlcd;      /* +0x108: Raw 0x01C7415C ($BACKUP uhDotlcd_FNumber_Output) */
    uint16_t raw_fnum_bkup;        /* +0x10A: Raw 0x01C734C8 ($BACKUP hFNumber) */
    uint32_t raw_dist_target;      /* +0x10C: Raw *(0x01A45F60)+0x19A4 (uwTargetPos) */
    uint32_t raw_dist_near;        /* +0x110: Raw *(0x01A45F60)+0x19A8 (uwNearPos) */
    uint32_t raw_dist_far;         /* +0x114: Raw *(0x01A45F60)+0x19AC (uwFarPos) */
    uint32_t eye_retry_attempts;   /* +0x118: 40x40 missing-eye retry attempts */
    uint32_t eye_retry_hits;       /* +0x11C: 40x40 missing-eye retry recoveries */
    uint8_t  ibis_boost_enabled;   /* +0x120: 1 if Static IS MODE BOOST enabled in menu */
    uint8_t  ibis_boost_active;    /* +0x121: 1 while BISCOM profile 6 active */
    uint8_t  ibis_boost_faulted;   /* +0x122: 1 if permanently self-disarmed by BISCOM error */
    uint8_t  ibis_active_profile;  /* +0x123: Live *(u8*)0x01812729 BISCOM profile byte */
    uint32_t ibis_boost_engages;   /* +0x124: Successful S1 Boost engages */
    uint32_t ibis_boost_restores;  /* +0x128: Clean restores to Still Normal (profile 1) */
    uint16_t bis_err_bits;         /* +0x12C: bit0=boBisErr, bit1=boBisCommErr, hi8=rc */
    uint8_t  dgo_last_is_16b;      /* +0x12E: 1 if last aligned SW-DGO shot was 16-bit RAW */
    uint8_t  dof_flags;            /* +0x12F: b0=valid, b1=dist_valid, b2=hyperfocal, b3=scale */
    /* Gate 5: On-Camera Self-Check Watchdog + Block 4 AI UX Telemetry (32 B @ +0x130..+0x14F) */
    uint32_t self_check_anomalies; /* +0x130: PRO_SC_ANOM_* bitmask (0x01..0x80) */
    uint16_t self_check_counts[8]; /* +0x134..+0x143: Per-bit anomaly counts */
    uint32_t ai_ux_packed;         /* +0x144: lo12=active_req_id, b12..15=ux_phase, b16..23=toast, b24..31=disp_kind */
    uint32_t self_check_hud_cnt;   /* +0x148: Live LCDC1 HUD render heartbeat counter */
    uint32_t self_check_reserved;  /* +0x14C: v0.4.24 packed telemetry ([7:0] ettr_ev_thirds, [14:8] best_score, [15] cull_valid, [20:16] rank, [25:21] count, [29:26] blur_delta>>2, [31:30] auto_fast_mode) */
#ifdef PRO_STILLS
    uint8_t stills_wire[296];
#endif
    uint8_t  ext_mac[16];          /* +0x150..+0x15F */
} Gxo1DiagExtPayload;              /* Total = 352 bytes (336 B encrypted body + 16 B EtM MAC) */

#ifdef PRO_STILLS
#include "pro_stills_diag.h"
_Static_assert(sizeof(Gxo1DiagExtPayload) == 352u + sizeof(StillsDiag), "stills wire size");
#else
_Static_assert(sizeof(Gxo1DiagExtPayload) == 352u, "Gxo1DiagExtPayload must be 352 bytes");
#endif

typedef struct {
    uint32_t ovl_len;              /* Byte length of ProAiHudWireHdr + RLE stream */
    uint32_t ovl_crc32;            /* IEEE CRC-32 of plaintext overlay blob */
    uint8_t  ovl_sha256[32];       /* Full SHA-256 of plaintext overlay blob */
    uint32_t scene_id;             /* PRO_AI_SCENE_* */
    uint32_t reserved;
} Gxo1HudOtaMeta;                  /* Total = 48 bytes */

/* Payload of GXO1_CMD_PUSH_BIS (1040 bytes = 1024 B encrypted body + 16 B EtM MAC)
 * Encrypted with SHA-256-CTR(k_enc, GXO1_STREAM_BIS_SNAP, 0),
 * bis_mac[16] = HMAC-SHA256(k_mac, "BISS" || ciphertext[0..1023])[0..15]. */
typedef struct {
    uint32_t magic;              /* +0x000: 'BISS' */
    uint32_t tick_10ms;          /* +0x004: RTOS 10ms tick */
    uint32_t tmr7_54mhz;         /* +0x008: 54 MHz hardware timer */
    uint32_t flags;              /* +0x00C: reserved / source bitmask */
    uint8_t  bis_ctrl_raw[64];   /* +0x010: 0x01BE6480 (64 B) */
    uint8_t  bis_flags_raw[128]; /* +0x050: 0x01879CB0 (128 B) */
    uint8_t  levelsens_raw[304]; /* +0x0D0: 0x018798D0 (304 B) */
    uint8_t  bis_live_raw[512];  /* +0x200: 0x01C66974 (512 B) */
    uint8_t  bis_mac[16];        /* +0x400: 16-byte EtM HMAC-SHA256 */
} Gxo1BisSnapPayload;            /* Total = 1040 bytes */

_Static_assert(sizeof(Gxo1Header) == 24u, "Gxo1Header must be 24 bytes");
_Static_assert(sizeof(Gxo1HelloPayload) == 1640u, "Gxo1HelloPayload must be 1640 bytes");
_Static_assert(sizeof(Gxo1BisSnapPayload) == 1040u, "Gxo1BisSnapPayload must be 1040 bytes");
/* Gxo1DiagExtPayload size (352 B) already verified by _Static_assert at struct definition */
_Static_assert(sizeof(Gxo1HotSwapMeta) == 1088u, "Gxo1HotSwapMeta must be 1088 bytes");
_Static_assert(sizeof(Gxo1SdOtaMeta) == 80u, "Gxo1SdOtaMeta must be 80 bytes");
_Static_assert(sizeof(Gxo1HudOtaMeta) == 48u, "Gxo1HudOtaMeta must be 48 bytes");

/* ============================================================================
 * 3. Permanent Shared State @ 0x0089B000 (survives Slot A <-> Slot B swaps!)
 * ============================================================================ */

#define PRO_OTA_STATE_MAGIC         0x41544F50u /* 'POTA' */

typedef struct {
    uint32_t magic;
    uint32_t task_started;
    uint32_t wifi_up;
    uint32_t wifi_mode;        /* 0=none, 1=AP, 2=STA */
    uint32_t cfg_loaded;
    uint32_t cfg_ip_be;
    uint16_t cfg_port;
    uint16_t candidate_idx;
    uint32_t last_dlog_seq;
    uint32_t sdlog_bytes;
    uint32_t sdlog_sent_off;
    uint32_t poll_divider;
    uint32_t cooldown_ticks;
    uint32_t sessions_ok;
    uint32_t hotswaps_ok;
    uint32_t sd_otas_ok;
    uint32_t last_err;
    uint32_t last_stage;
    uint32_t connect_attempts;
    uint32_t nonce_seq;        /* Monotonic PRNG mixer for fresh session_nonce */
    uint32_t in_sock_io;       /* v0.4.17: 1 while gfx-ota holds/dials a live KASAGO socket fd */
    uint32_t wlan_closing;     /* Number of active yield, close and stock down barriers */
    uint32_t task_flag_created; /* only set by our own successful cre_flg */
    int32_t  task_flag_rc;
    union {
        uint32_t reserved[8];
        struct {
            uint32_t generation; /* all writers use the nested wlan_closing barrier */
            uint32_t link_generation, link_handle;
            uint8_t link_kind, link_ui, validated, settle;
            uint32_t log_mount, log_drive;
            uint32_t drain_timeouts, log_epoch;
        };
    };
    /* v0.4.23 S-2 & Block 4 tail extensions (appended at end -> 0 ABI shift!) */
    uint32_t last_hud_meta_reserved; /* Echoed Gxo1HudOtaMeta.reserved (lo12=req_id, b16..19=req_kind) */
    uint32_t last_shot_seq;          /* Last shots_checked seen by OTA loop (0-tick wakeup on shot!) */
    uint32_t last_decision_active;   /* 1 if last OTA session delivered a non-IDLE decision */
} ProOtaSharedState;
_Static_assert(sizeof(ProOtaSharedState) == 136u, "OTA shared ABI");
_Static_assert(__builtin_offsetof(ProOtaSharedState, last_hud_meta_reserved) == 124u, "OTA tail ABI");

enum { OTA_DENIED, OTA_BG, OTA_STOCK_DISCOVERY, OTA_STOCK_ESTABLISHED };
enum { OTA_POLL, OTA_PROBE, OTA_PUBLISH, OTA_SESSION, OTA_SOCKET, OTA_INSTALL };
enum {
    OTA_OK, OTA_UNLOADED, OTA_CLOSING, OTA_STOP, OTA_HW, OTA_TIMEOUT, OTA_OWNER,
    OTA_ASLEEP, OTA_CAPTURE, OTA_MEDIA, OTA_FIXED, OTA_STOCK, OTA_MODE, OTA_ASSOC,
    OTA_HANDLE, OTA_YIELD, OTA_LATCH, OTA_CHANGED, OTA_UNSTABLE, OTA_NO_IP,
    OTA_SETTLE, OTA_NOT_UP, OTA_BACKOFF, OTA_DRAIN
};
enum { OTA_LINK_BG = 1, OTA_LINK_LEGACY, OTA_LINK_PCSS };
enum { OTA_LOG_OK, OTA_LOG_BUSY, OTA_LOG_SLOT, OTA_LOG_OPEN, OTA_LOG_SEEK,
       OTA_LOG_WRITE, OTA_LOG_CLOSE, OTA_LOG_MOUNT, OTA_LOG_NO_RING };
typedef struct {
    uint32_t version, tick, generation, depth, dropped, drain_timeouts;
    uint32_t head, cursor, pending, log_failures, log_lost, log_epoch, log_retries;
    uint16_t media;
    uint8_t reason, phase, path, up, mode, link_kind, settle, log_rc, drive, flags;
} ProOtaDiag;
_Static_assert(sizeof(ProOtaDiag) <= 64u, "OTA snapshot budget");
uint32_t gfx_pro_ota_get_diag_snapshot(ProOtaDiag *out);

typedef struct {
    ProBgWifiRadioStatus radio;
    uint32_t handle, now, media;
    uint8_t active, linked, l2, sleeping, capture, sta_ok;
} ProOtaRadio;
typedef struct {
    void (*sample)(ProOtaRadio *s, void *ctx);
    uint32_t (*ip_config)(uint32_t handle, uint32_t *ip, uint32_t *gw, void *ctx);
    void *ctx;
} ProOtaLinkOps;
uint32_t pro_ota_radio_allowed(ProOtaSharedState *st, ProBgWifiSharedState *bg,
                               const ProOtaLinkOps *ops, uint32_t phase);
uint32_t gfx_pro_ota_probe_link(ProOtaSharedState *st, ProBgWifiSharedState *bg,
                                const ProOtaLinkOps *ops);
uint32_t gfx_pro_ota_drain(ProOtaSharedState *st, void (*delay)(uint32_t, void *), void *ctx);
ProOtaSharedState *gfx_pro_ota_transition_begin(void);

/* A stock WLAN down hook may run inside wifi_close, itself inside a yield.
 * Publish link-down before draining in_sock_io. Only the last release
 * permits passive probing again. Never wrap zero on an unmatched release. */
static inline void pro_ota_wlan_close_begin(ProOtaSharedState *st) {
    __atomic_fetch_add(&st->wlan_closing, 1u, __ATOMIC_SEQ_CST);
    __atomic_fetch_add(&st->generation, 1u, __ATOMIC_SEQ_CST);
    __atomic_store_n(&st->wifi_up, 0u, __ATOMIC_SEQ_CST);
}

#if defined(__arm__) && !defined(PRO_WIFI_DEFINE_SHARED)
void pro_ota_wlan_close_end(ProOtaSharedState *st);
#else
PRO_WIFI_IMPL void pro_ota_wlan_close_end(ProOtaSharedState *st) {
    uint32_t depth = __atomic_load_n(&st->wlan_closing, __ATOMIC_ACQUIRE);
    while (depth != 0u && !__atomic_compare_exchange_n(&st->wlan_closing, &depth, depth - 1u,
                                                      0, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
        /* Retry with the depth observed by the failed exchange. */
    }
}

#endif

/* Z21 raw cre_flg (0x0004B154) returns zero on success. E_OBJ (-41)
 * doesn't establish ownership or TA_CLR. Keep a flag we created ourselves
 * across a failed cre_tsk so the next launch can safely retry. */
typedef int32_t (*ProOtaCreateFn)(uint32_t, const void *);
static inline int32_t pro_ota_create_worker(ProOtaSharedState *st, const uint32_t desc[6],
                                             ProOtaCreateFn create_flag, ProOtaCreateFn create_task) {
    if (st->task_flag_created != 1u) {
        const uint32_t flag_desc[2] = {4u, 0u};
        int32_t flag_rc = create_flag(PRO_OTA_RTOS_TASK_ID, flag_desc);
        st->task_flag_rc = flag_rc;
        if (flag_rc != 0) {
            __atomic_store_n(&st->task_started, 0u, __ATOMIC_RELEASE);
            return flag_rc;
        }
        st->task_flag_created = 1u;
    }
    int32_t rc = create_task(PRO_OTA_RTOS_TASK_ID, desc);
    if (rc != 0) __atomic_store_n(&st->task_started, 0u, __ATOMIC_RELEASE);
    return rc;
}

/* ============================================================================
 * 4. Abstract HAL Ops & Crypto Primitives
 * ============================================================================ */

typedef struct {
    uint32_t h[8];
    uint32_t total_lo;
    uint32_t total_hi;
    uint32_t buf_len;
    uint8_t  buf[64];
} OtaSha256Ctx;

typedef struct {
    int32_t  (*sock_connect)(uint32_t ip_be, uint16_t port, volatile uint32_t *wifi_up_flag, void *ctx);
    int32_t  (*sock_send_all)(int32_t fd, const void *buf, uint32_t len, volatile uint32_t *wifi_up_flag, void *ctx);
    int32_t  (*sock_recv_all)(int32_t fd, void *buf, uint32_t len, volatile uint32_t *wifi_up_flag, void *ctx);
    void     (*sock_close)(int32_t fd, void *ctx);

    uint32_t (*fs_open)(const char *path, uint32_t mode, void *ctx);
    int32_t  (*fs_read)(uint32_t h, uint32_t len, void *buf, void *ctx);
    int32_t  (*fs_write)(uint32_t h, uint32_t len, const void *buf, void *ctx);
    int32_t  (*fs_seek)(uint32_t h, uint64_t off, uint32_t whence, void *ctx);
    int32_t  (*fs_close)(uint32_t h, void *ctx);
    uint8_t  (*fs_drive_letter)(void *ctx);
    uint32_t (*is_card_busy)(void *ctx);

    void     (*fill_hello)(Gxo1HelloPayload *out, const ProOtaSharedState *st, void *ctx);
    void     (*fill_bis_snap)(Gxo1BisSnapPayload *out, void *ctx);
    uint32_t (*fill_diag_ext)(Gxo1DiagExtPayload *out, void *ctx);
    uint32_t (*fill_hw_probe)(Gxo1HwProbePayload *out, void *ctx); /* [TEMP-HW-PROBE] optional */
    /* Optional M2 AI Vision hooks (NULL in ota_minimal) */
    uint32_t (*take_ai_frame)(uint32_t *out_req_kind, uint8_t **out_jpeg_ptr, uint32_t *out_jpeg_len, void *ctx);
    uint8_t *(*get_hud_stage_buf)(uint32_t *out_cap, void *ctx);
    uint32_t (*apply_hud_overlay)(const uint8_t *wire_buf, uint32_t wire_len, uint32_t scene_id, uint32_t rtt_ms, void *ctx);
    uint32_t (*get_tick_10ms)(void *ctx);
    void     (*get_secret)(uint8_t out_secret[32], void *ctx);
    uint32_t (*get_entropy32)(void *ctx);
    void    *(*get_slot_ptr)(uint32_t slot_idx, void *ctx);
    void    *(*get_disp_ptr)(uint32_t slot_idx, void *ctx);
    void    *(*get_commit_req_ptr)(void *ctx);
    void     (*dcache_clean)(void *addr, uint32_t len, void *ctx);
    uint32_t (*get_active_slot)(void *ctx);
    uint32_t (*get_dlog_ring)(const void **out_ring, void *ctx);
    void    *ctx;
    uint8_t  skip_sdlog; /* P4-6B: Skip SDLOG upload on urgent Fn3 sessions WITHOUT nulling fs_open! */
    uint32_t (*link_alive)(void *ctx); /* after staging, before the live pair */
    uint32_t (*mount_id)(uint8_t drive, void *ctx);
} ProOtaHalOps;

/* Pure-integer IEEE CRC-32 & SHA-256 / HMAC-SHA256 */
uint32_t gfx_pro_ota_crc32_init(void);
uint32_t gfx_pro_ota_crc32_update(uint32_t crc, const uint8_t *data, uint32_t len);
uint32_t gfx_pro_ota_crc32_final(uint32_t crc);
uint32_t gfx_pro_ota_crc32(const void *data, uint32_t len);

void     gfx_pro_ota_sha256_init(OtaSha256Ctx *ctx);
void     gfx_pro_ota_sha256_update(OtaSha256Ctx *ctx, const uint8_t *data, uint32_t len);
void     gfx_pro_ota_sha256_final(OtaSha256Ctx *ctx, uint8_t out32[32]);
void     gfx_pro_ota_hmac_sha256(const uint8_t key[32],
                                 const uint8_t *a, uint32_t a_len,
                                 const uint8_t *b, uint32_t b_len,
                                 uint8_t out32[32]);
void     gfx_pro_ota_ctr_xor(const uint8_t key[32],
                             uint32_t stream_id,
                             uint32_t byte_offset,
                             uint8_t *buf,
                             uint32_t len);

uint32_t gfx_pro_ota_parse_endpoint(const char *text, uint32_t len,
                                    uint32_t *out_ip_be, uint16_t *out_port);

uint32_t gfx_pro_ota_run_session(ProOtaSharedState *st,
                                 uint8_t *io_buf,
                                 uint32_t io_cap,
                                 const ProOtaHalOps *hal,
                                 uint32_t ip_be,
                                 uint16_t port);

#ifdef PRO_OTA_HOST_TEST
uint32_t pro_ota_test_sd_pass(ProOtaSharedState *st, const ProOtaHalOps *hal,
                              uint32_t copy, uint32_t crc, const uint8_t sha[32]);
#endif
uint32_t pro_ota_install_ready(ProOtaSharedState *st, ProBgWifiSharedState *bg,
                               const ProOtaLinkOps *ops, void (*delay)(uint32_t, void *));
uint32_t pro_ota_defer_file_io(ProOtaSharedState *st, uint8_t *buf,
                               const ProOtaHalOps *hal, uint32_t config);
uint32_t gfx_pro_ota_flush_sdlog(ProOtaSharedState *st,
                                 uint8_t *io_buf,
                                 const ProOtaHalOps *hal);

uint32_t gfx_pro_ota_passive_sta_allowed(const ProOtaSharedState *st,
                                         uint32_t bgw_magic,
                                         uint32_t bgw_state,
                                         uint32_t bgw_owned,
                                         uint32_t bgw_in_hw_op,
                                         uint32_t wlan_hdl);

/* v0.4.22 P1-1: Host-testable OTA tick gate:
 *   0 = sleeping (skip BOTH GFXDIAG.LOG SD flush and TCP I/O!)
 *   1 = active capture/burst/RAW stack (skip starting blocking TCP I/O!)
 *   2 = idle/safe for full OTA TCP check-in */
uint32_t gfx_pro_ota_tick_policy(uint32_t is_sleeping,
                                 uint32_t v49_burst_state,
                                 uint32_t lnd_armed,
                                 uint32_t lnd_busy,
                                 uint32_t lnd_frames_done,
                                 uint16_t last_scr_no,
                                 uint32_t card_storing);

/* v0.4.23 S-2 & P4-6: Host-testable adaptive OTA cooldown, CTR DVFS gate & pre-grab validator */
#define PRO_OTA_CTR_DVFS_MIN_BYTES  4096u /* Raise 256 B -> 4096 B (-85% spurious 665 MHz boosts!) */
#define PRO_OTA_AI_RETRY_COOLDOWN   20u   /* 1.0 s @ 20 Hz retry cooldown after connect fail w/ pending AI */
uint32_t gfx_pro_ota_adaptive_cooldown_ticks(uint32_t urgent,
                                             uint32_t last_decision_active,
                                             uint32_t ui_mode);
uint32_t gfx_pro_ota_pregrab_matches(uint8_t pregrab_valid,
                                     uint32_t pregrab_raw_req,
                                     uint16_t pregrab_req_id,
                                     uint8_t pregrab_ui_mode,
                                     uint32_t cur_raw_req,
                                     uint16_t cur_req_id,
                                     uint8_t cur_ui_mode);
uint32_t gfx_pro_ota_eval_take_ai_policy(uint8_t pregrab_matches,
                                         uint32_t req_tick,
                                         uint32_t pregrab_tick,
                                         uint32_t now_tick,
                                         uint32_t queue_max_ticks,
                                         uint32_t offline_timeout_ticks);
uint32_t gfx_pro_ota_pack_v424_diag_ext(int8_t ettr_ev_thirds,
                                        uint8_t pb_cull_best_score,
                                        uint8_t pb_cull_valid,
                                        uint8_t pb_cull_rank_1based,
                                        uint8_t pb_cull_count,
                                        uint8_t pb_cull_blur_delta,
                                        uint8_t auto_fast_enabled);

uint32_t gfx_pro_ota_tick(void);
void     gfx_pro_ota_ensure_task_started(void);
void     gfx_pro_ota_task_entry(uint32_t arg);

uint32_t gfx_pro_ota_hook_ui_boot(uint32_t r0, uint32_t r1, uint32_t r2, uint32_t r3);
uint32_t gfx_pro_ota_hook_ap_start(uint32_t r0, uint32_t r1, uint32_t r2, uint32_t r3);
uint32_t gfx_pro_ota_hook_ap_stop(uint32_t r0, uint32_t r1, uint32_t r2, uint32_t r3);
uint32_t gfx_pro_ota_hook_sta_join(uint32_t r0, uint32_t r1, uint32_t r2, uint32_t r3);
uint32_t gfx_pro_ota_hook_wlan_down_apsta(uint32_t r0, uint32_t r1, uint32_t r2, uint32_t r3);
uint32_t gfx_pro_ota_hook_wlan_down(uint32_t r0, uint32_t r1, uint32_t r2, uint32_t r3);

#ifdef __cplusplus
}
#endif

#endif /* GFX100S_PRO_OTA_CLIENT_H */
