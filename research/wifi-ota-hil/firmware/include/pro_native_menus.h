/*
 * GFX100S 2.13 Native Menu & NVRAM-Safe Hook Engine Public Header
 *
 * Strictly freestanding ARMv7 C (`-mfpu=vfpv4-d16` / `-mfpu=vfpv3-d16`,
 * ZERO NEON 0xF2/F3/F4, ZERO D16..D31, ZERO flash/BKUP writes).
 *
 * Exports:
 *   - All 22 extended native MenuTable addresses (13 original + 4 native
 *     Film Simulation `disp_grp=0x451` tables: Settings 0x0153A8C8, MyMenu/Custom
 *     0x0153A8E8, Fn/Quick 0x0150F970, Q-Menu 0x0152A138 + 3 native Subject/Face-Eye
 *     Detection `disp_grp=0x03FA` tables: Settings 0x01533060, MyMenu 0x01533080,
 *     Fn/Quick 0x0150DE68 + 2 main-menu DRIVE twins: 0x014FB668, 0x014FB648).
 *   - `ProMenuId` enum (54 RAM-backed Pro submenus in `0x7D5..0x80A`) + ABI-stable
 *     named getters so peer modules (`pro_osd_abgr_hook.c`, `pro_display_touch_60hz.c`,
 *     `pro_playback_fs_accel.c`, capture/LUT hooks) never depend on raw enum indices.
 */

#ifndef PRO_NATIVE_MENUS_H
#define PRO_NATIVE_MENUS_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* =========================================================================
 * Verified GFX100S 2.13 Stock MenuTable Addresses & disp_grp Constants
 * ========================================================================= */

#define FUJI_MENU_SENTINEL_VAL      0x7FFFFFFEu
#define FUJI_PROPS_SENTINEL_WORD    0xFFFFFFFFu
#define FUJI_ROOT_TBL_ID_LIMIT      432u
#define FUJI_DISP_GRP_LIMIT         2192u  /* 0x890 */

/* 37 Stock MenuTable RAM addresses (verified in target firmware 2.13 RAM) */
#define FUJI_TBL_DRIVE_ADDR         0x015012C8u  /* tbl=3,   root=3,   kind=13, dgrp=0x608 */
#define FUJI_TBL_PIXEL_SHIFT_ADDR   0x015012A8u  /* tbl=117, root=3,   kind=13, dgrp=0x60F */
#define FUJI_TBL_IQ_ADDR            0x0153BA48u  /* tbl=93,  root=93,  kind=0,  dgrp=0x009 */
#define FUJI_TBL_AFMF_ADDR          0x01537B58u  /* tbl=94,  root=94,  kind=0,  dgrp=0x009 */
#define FUJI_TBL_SHOOTING_ADDR      0x015537B8u  /* tbl=95,  root=95,  kind=0,  dgrp=0x009 */
#define FUJI_TBL_FLASH_ADDR         0x015373B0u  /* tbl=96,  root=96,  kind=0,  dgrp=0x009 */
#define FUJI_TBL_MOVIE_ADDR         0x0151A098u  /* tbl=100, root=100, kind=0,  dgrp=0x009 */
#define FUJI_TBL_AUDIO_ADDR         0x01517B28u  /* tbl=103, root=103, kind=0,  dgrp=0x009 */
#define FUJI_TBL_PLAYBACK_ADDR      0x01526030u  /* tbl=108, root=107, kind=0,  dgrp=0x009 */
#define FUJI_TBL_SCREEN_SETUP_ADDR  0x017DFA9Cu  /* tbl=425, root=144, kind=8,  dgrp=0x009 */
#define FUJI_TBL_BUTTON_DIAL_ADDR   0x017DCDCCu  /* tbl=426, root=145, kind=8,  dgrp=0x009 */
#define FUJI_TBL_CONNECTION_ADDR    0x017DCFACu  /* tbl=429, root=148, kind=8,  dgrp=0x1DF */
#define FUJI_TBL_POWER_MGMT_ADDR    0x017DF20Cu  /* tbl=427, root=146, kind=8,  dgrp=0x12D */
/* 4 Native Film Simulation MenuTables (disp_grp=0x451; 0x0153A8E8 shares ent/prp with 0x0153A8C8) */
#define FUJI_TBL_FS_SETTINGS_ADDR   0x0153A8C8u  /* tbl=363, root=93,  kind=3,  dgrp=0x451 */
#define FUJI_TBL_FS_MYMENU_ADDR     0x0153A8E8u  /* tbl=232, root=93,  kind=3,  dgrp=0x451 */
#define FUJI_TBL_FS_FN_QUICK_ADDR   0x0150F970u  /* tbl=20,  root=20,  kind=3,  dgrp=0x451 */
#define FUJI_TBL_FS_QMENU_ADDR      0x0152A138u  /* tbl=146, root=4,   kind=2,  dgrp=0x451 */
/* 3 Native Face/Eye -> Subject Detection MenuTables (disp_grp=0x3FA; 0x01533080 shares with 0x01533060) */
#define FUJI_TBL_FACE_EYE_ADDR      0x01533060u  /* tbl=392, root=130, kind=8,  dgrp=0x3FA */
#define FUJI_TBL_FACE_EYE_MYMENU_ADDR 0x01533080u /* tbl=261, root=130, kind=8, dgrp=0x3FA */
#define FUJI_TBL_FACE_EYE_FN_ADDR   0x0150DE68u  /* tbl=32,  root=32,  kind=3,  dgrp=0x3FA */
/* 2 Main-Menu DRIVE SETTING twins (0x014FC740 -> 0x014FB668 -> 0x014FB648; PS_ALT shares 0x015012A8 pool) */
#define FUJI_TBL_DRIVE_ALT_ADDR     0x014FB668u  /* tbl=451, root=3,   kind=13, dgrp=0x608 */
#define FUJI_TBL_PS_ALT_ADDR        0x014FB648u  /* tbl=708, root=3,   kind=13, dgrp=0x60F */
/* 4 Native DYNAMIC RANGE tables (disp_grp=0x469: DR800 +3EV, DR800 AUTO) */
#define FUJI_TBL_DRANGE_ADDR        0x01537120u  /* tbl=369, root=93,  kind=0,  dgrp=0x469 */
#define FUJI_TBL_DRANGE_MYMENU_ADDR 0x01537140u  /* tbl=238, root=93,  kind=0,  dgrp=0x469 (shares pool!) */
#define FUJI_TBL_DRANGE_FN_ADDR     0x0150D5E8u  /* tbl=17,  root=17,  kind=3,  dgrp=0x469 */
#define FUJI_TBL_DRANGE_QMENU_ADDR  0x01528488u  /* tbl=137, root=4,   kind=2,  dgrp=0x469 */
/* 4 Native D RANGE PRIORITY tables (disp_grp=0x473: AREA OPTIMAL, AREA STRONG) */
#define FUJI_TBL_DRP_ADDR           0x01558C20u  /* tbl=370, root=93,  kind=0,  dgrp=0x473 */
#define FUJI_TBL_DRP_MYMENU_ADDR    0x01558C40u  /* tbl=239, root=93,  kind=0,  dgrp=0x473 (shares pool!) */
#define FUJI_TBL_DRP_FN_ADDR        0x015130C0u  /* tbl=19,  root=19,  kind=3,  dgrp=0x473 */
#define FUJI_TBL_DRP_QMENU_ADDR     0x0152F978u  /* tbl=139, root=4,   kind=2,  dgrp=0x473 */
/* 4 Native SMOOTH SKIN EFFECT tables (disp_grp=0x0FF: AI SKIN PRO) */
#define FUJI_TBL_SKIN_ADDR          0x01554960u  /* tbl=368, root=93,  kind=0,  dgrp=0x0FF */
#define FUJI_TBL_SKIN_MYMENU_ADDR   0x01554980u  /* tbl=237, root=93,  kind=0,  dgrp=0x0FF (shares pool!) */
#define FUJI_TBL_SKIN_FN_ADDR       0x01511FE0u  /* tbl=25,  root=25,  kind=3,  dgrp=0x0FF */
#define FUJI_TBL_SKIN_QMENU_ADDR    0x0152E9B8u  /* tbl=151, root=4,   kind=2,  dgrp=0x0FF */
/* Native RAW RECORDING & RAW BIT DEPTH tables */
#define FUJI_TBL_RAW_REC_ADDR       0x015533D8u  /* tbl=565, root=122, kind=4,  dgrp=0x5E5 */
#define FUJI_TBL_RAW_BIT_ADDR       0x01553230u  /* tbl=566, root=122, kind=4,  dgrp=0x5E6 */
/* Native BUTTON/DIAL -> TOUCH SCREEN SETTING table (hosts TOUCH IN MENUS, default ON!) */
#define FUJI_TBL_TOUCH_SET_ADDR     0x01582A28u  /* tbl=677, root=210, kind=8,  dgrp=0x571 */
/* Native MOVIE AF/MF parent + Movie FACE/EYE -> Subject Detection (disp_grp=0x3FB; 0x01533040 shares 0x01533020) */
#define FUJI_TBL_MOV_AFMF_ADDR          0x01517E20u  /* tbl=102, root=102, kind=0, dgrp=0x009 */
#define FUJI_TBL_MOV_FACE_EYE_ADDR      0x01533020u  /* tbl=488, root=163, kind=8, dgrp=0x3FB */
#define FUJI_TBL_MOV_FACE_EYE_MYMENU_ADDR 0x01533040u /* tbl=325, root=163, kind=8, dgrp=0x3FB */
#define FUJI_TBL_MOV_FACE_EYE_FN_ADDR   0x0150DE48u  /* tbl=33,  root=33,  kind=3, dgrp=0x3FB */
/* Native Still & Movie MF ASSIST tables (0x0154ED28 shares 0x0154ED08; 0x0154E7B0 shares 0x0154E790) */
#define FUJI_TBL_MF_ASSIST_ADDR         0x0154ED08u  /* tbl=394, root=131, kind=8, dgrp=0x55A */
#define FUJI_TBL_MF_ASSIST_MYMENU_ADDR  0x0154ED28u  /* tbl=263, root=131, kind=8, dgrp=0x55A */
#define FUJI_TBL_MOV_MF_ASSIST_ADDR     0x0154E790u  /* tbl=489, root=164, kind=8, dgrp=0x55B */
#define FUJI_TBL_MOV_MF_ASSIST_MYMENU_ADDR 0x0154E7B0u /* tbl=326, root=164, kind=8, dgrp=0x55B */
/* Native MOVIE MODE 3-column pickers & FILE FORMAT tables (0x406/0x408/0x40B/0x40D) */
#define FUJI_TBL_MOV_PIXEL_ADDR     0x0154F510u  /* tbl=709, root=151, kind=4,  dgrp=0x406 */
#define FUJI_TBL_MOV_PIXEL_Q_ADDR   0x0152C628u  /* tbl=173, root=4,   kind=2,  dgrp=0x406 */
#define FUJI_TBL_MOV_FPS_ADDR       0x0154F2F8u  /* tbl=710, root=151, kind=4,  dgrp=0x408 */
#define FUJI_TBL_MOV_FPS_Q_ADDR     0x0152C4F0u  /* tbl=174, root=4,   kind=2,  dgrp=0x408 */
#define FUJI_TBL_MOV_BITRATE_ADDR   0x0154F150u  /* tbl=711, root=151, kind=4,  dgrp=0x40B */
#define FUJI_TBL_MOV_BITRATE_Q_ADDR 0x0152C348u  /* tbl=175, root=4,   kind=2,  dgrp=0x40B */
#define FUJI_TBL_MOV_FMT_ADDR       0x0154EFF8u  /* tbl=453, root=152, kind=11, dgrp=0x40D */
#define FUJI_TBL_MOV_FMT_MYMENU_ADDR 0x0154F018u /* tbl=293, root=152, kind=11, dgrp=0x40D (shares pool!) */

/* Stock disp_grp IDs */
#define FUJI_DGRP_MENUCOM_ITEM      0x0009u
#define FUJI_DGRP_SMOOTH_SKIN       0x00FFu
#define FUJI_DGRP_POWER             0x012Du
#define FUJI_DGRP_CONN              0x01DFu
#define FUJI_DGRP_FACE_EYE          0x03FAu
#define FUJI_DGRP_MOV_FACE_EYE      0x03FBu
#define FUJI_DGRP_EYE_PRIO          0x03FEu
#define FUJI_DGRP_MOV_EYE_PRIO      0x03FFu
#define FUJI_DGRP_MOVIE_PIXEL       0x0406u
#define FUJI_DGRP_MOVIE_FPS         0x0408u
#define FUJI_DGRP_MOVIE_BITRATE     0x040Bu
#define FUJI_DGRP_MOVIE_FMT         0x040Du
#define FUJI_DGRP_FILM_SIM          0x0451u
#define FUJI_DGRP_FILM_SIM_ACROS    0x0452u
#define FUJI_DGRP_FILM_SIM_MONO     0x0453u
#define FUJI_DGRP_DRANGE            0x0469u
#define FUJI_DGRP_DRP               0x0473u
#define FUJI_DGRP_MF_ASSIST         0x055Au
#define FUJI_DGRP_MOV_MF_ASSIST     0x055Bu
#define FUJI_DGRP_TOUCH_SET         0x0571u
#define FUJI_DGRP_RAW_REC           0x05E5u
#define FUJI_DGRP_RAW_BIT           0x05E6u
#define FUJI_DGRP_DRV_MENU          0x0608u
#define FUJI_DGRP_DRV_PIXEL_SHIFT   0x060Fu

#define FUJI_DRV_VAL_PIXEL_SHIFT    0x000Eu
#define FUJI_DRV_STOCK_VAL_MAX      0x000Eu  /* Closed stock DRIVE allowlist: 0x00..0x0E */
#define FUJI_FSIM_STOCK_VAL_MAX     0x0017u  /* Closed stock Film Sim allowlist: 0x00..0x17 */
#define FUJI_FACE_EYE_STOCK_VAL_MAX 0x0001u  /* Closed stock FACE/EYE allowlist: 0=ON, 1=OFF */
#define FUJI_DRANGE_STOCK_VAL_MAX   0x0003u  /* Stock DR: 0=AUTO,1=100,2=200,3=400 */
#define FUJI_DRP_STOCK_VAL_MAX      0x0004u  /* Stock DRP: 0,2,3,4 */
#define FUJI_SKIN_STOCK_VAL_MAX     0x0002u  /* Stock Skin: 0,1,2 */
#define FUJI_MF_ASSIST_STOCK_VAL_MAX 0x0003u /* Stock MF ASSIST: 0=STD,1=SPLIT,2=MICRO,3=PEAK */
#define FUJI_RAW_REC_STOCK_VAL_MAX  0x0002u  /* Stock RAW rec: 0,1,2 */
#define FUJI_RAW_BIT_STOCK_VAL_MAX  0x0001u  /* Stock RAW bit: 0=14b,1=16b */
#define FUJI_MOV_PIX_STOCK_VAL_MAX  0x0003u  /* Stock MOVIE PIXEL: 0..3 */
#define FUJI_MOV_FPS_STOCK_VAL_MAX  0x0005u  /* Stock MOVIE FPS: 0..5 */
#define FUJI_MOV_BR_STOCK_VAL_MAX   0x0003u  /* Stock MOVIE BITRATE: 0=400M,1=200M,2=100M,3=50M */
#define FUJI_MOV_FMT_STOCK_VAL_MAX  0x0003u  /* Stock FILE FORMAT: 0,1,3 */

/* Custom NVRAM-safe disp_grp range: 55 IDs in 0x7D5..0x80B (< 2192, > 0x7D1) */
#define PRO_DGRP_BASE               0x07D5u
#define PRO_DGRP_COUNT              55u
#define PRO_DGRP_LAST               (PRO_DGRP_BASE + PRO_DGRP_COUNT - 1u) /* 0x80B */

/* Custom item_val ranges (strictly disjoint from all stock item_vals) */
#define PRO_ITEM_VAL_BASE           0x0300u  /* Under dgrp=0x009 (stock max = 0x1F8) */
#define PRO_ITEM_VAL_LAST           (PRO_ITEM_VAL_BASE + PRO_DGRP_COUNT - 1u)
#define PRO_DRV_VAL_BASE            0x0020u  /* Under dgrp=0x608 (stock max = 0x00E) */
#define PRO_DRV_VAL_COUNT           2u       /* LIVE ND (0x20), LIVE GND (0x21) */
#define PRO_DRV_VAL_LAST            (PRO_DRV_VAL_BASE + PRO_DRV_VAL_COUNT - 1u)
#define PRO_PS_VAL_BASE             5u       /* Under dgrp=0x60F (stock = 0..4, +2 Pro = 7 <= 7!) */
#define PRO_PS_VAL_COUNT            2u
#define PRO_PS_VAL_LAST             (PRO_PS_VAL_BASE + PRO_PS_VAL_COUNT - 1u)
#define PRO_CONN_VAL_BASE           0x0020u  /* Under dgrp=0x1DF (stock = 0,2,6,7,8,12,14) */
#define PRO_CONN_VAL_COUNT          2u
#define PRO_CONN_VAL_LAST           (PRO_CONN_VAL_BASE + PRO_CONN_VAL_COUNT - 1u)
#define PRO_PWR_VAL_BASE            0x0020u  /* Under dgrp=0x12D (stock = 0,3,4,5,8) */
#define PRO_PWR_VAL_COUNT           5u       /* +0x24 = SOFT SLEEP */
#define PRO_PWR_VAL_LAST            (PRO_PWR_VAL_BASE + PRO_PWR_VAL_COUNT - 1u)
#define PRO_DR_VAL_BASE             0x0020u  /* Under dgrp=0x469: 0x20=DR800 +3EV, 0x21=DR800 AUTO */
#define PRO_DR_VAL_COUNT            2u
#define PRO_DR_VAL_LAST             (PRO_DR_VAL_BASE + PRO_DR_VAL_COUNT - 1u)
#define PRO_DRP_VAL_BASE            0x0020u  /* Under dgrp=0x473: 0x20=AREA OPTIMAL, 0x21=AREA STRONG */
#define PRO_DRP_VAL_COUNT           2u
#define PRO_DRP_VAL_LAST            (PRO_DRP_VAL_BASE + PRO_DRP_VAL_COUNT - 1u)
#define PRO_SKIN_VAL_BASE           0x0020u  /* Under dgrp=0x0FF: 0x20=AI SKIN PRO */
#define PRO_SKIN_VAL_COUNT          1u
#define PRO_SKIN_VAL_LAST           (PRO_SKIN_VAL_BASE + PRO_SKIN_VAL_COUNT - 1u)
#define PRO_RAW_REC_VAL_BASE        0x0020u  /* Under dgrp=0x5E5: 0x20=COMPACT 45MB, 0x21=12B FAST */
#define PRO_RAW_REC_VAL_COUNT       2u
#define PRO_RAW_REC_VAL_LAST        (PRO_RAW_REC_VAL_BASE + PRO_RAW_REC_VAL_COUNT - 1u)
#define PRO_RAW_BIT_VAL_BASE        0x0020u  /* Under dgrp=0x5E6: 0x20=16-BIT(DGO), 0x21=12B FAST, 0x22=COMPACT */
#define PRO_RAW_BIT_VAL_COUNT       3u
#define PRO_RAW_BIT_VAL_LAST        (PRO_RAW_BIT_VAL_BASE + PRO_RAW_BIT_VAL_COUNT - 1u)
#define PRO_TOUCH_SET_VAL           0x0020u  /* Under dgrp=0x571: TOUCH IN MENUS */
#define PRO_MOV_PIX_VAL_BASE        0x0020u  /* Under dgrp=0x406: 0x20=4K 4:3 OG, 0x21=2.9K 4:3, 0x22=4K 1:1 CROP */
#define PRO_MOV_PIX_VAL_COUNT       3u
#define PRO_MOV_PIX_VAL_LAST        (PRO_MOV_PIX_VAL_BASE + PRO_MOV_PIX_VAL_COUNT - 1u)
#define PRO_MOV_FPS_VAL_BASE        0x0020u  /* Under dgrp=0x408: 0x20=75P (FHD), 0x21=120P (720P) */
#define PRO_MOV_FPS_VAL_COUNT       2u
#define PRO_MOV_FPS_VAL_LAST        (PRO_MOV_FPS_VAL_BASE + PRO_MOV_FPS_VAL_COUNT - 1u)
#define PRO_MOV_BR_VAL_BASE         0x0020u  /* Under dgrp=0x40B: 0x20=500M, 0x21=600M, 0x22=720M, 0x23=50M, 0x24=75M */
#define PRO_MOV_BR_VAL_COUNT        5u
#define PRO_MOV_BR_VAL_LAST         (PRO_MOV_BR_VAL_BASE + PRO_MOV_BR_VAL_COUNT - 1u)
#define PRO_MOV_FMT_VAL_BASE        0x0020u  /* Under dgrp=0x40D: 0x20=MJPEG 4:2:2, 0x21=12b RAW DNG */
#define PRO_MOV_FMT_VAL_COUNT       2u
#define PRO_MOV_FMT_VAL_LAST        (PRO_MOV_FMT_VAL_BASE + PRO_MOV_FMT_VAL_COUNT - 1u)
#define PRO_MFA_VAL_BASE            0x0020u  /* Under dgrp=0x55A/0x55B: 0x20=ALL LENS, 0x21=EYE ONLY, 0x22=PDAF METER */
#define PRO_MFA_VAL_COUNT           3u
#define PRO_MFA_VAL_LAST            (PRO_MFA_VAL_BASE + PRO_MFA_VAL_COUNT - 1u)
#define PRO_FSIM_VAL_BASE           0x0020u  /* Under dgrp=0x451 (stock max = 0x017) */
#define PRO_FSIM_VAL_COUNT          4u       /* OPEN REAL, CHROMA PRO, WARM NEG+, USER .CUBE LUT */
#define PRO_FSIM_VAL_LAST           (PRO_FSIM_VAL_BASE + PRO_FSIM_VAL_COUNT - 1u)

/* Pro Film Simulation item_val codes (under native dgrp=0x451) */
#define PRO_FSIM_VAL_REALA_ACE      (PRO_FSIM_VAL_BASE + 0u) /* 0x20 */
#define PRO_FSIM_VAL_FORTE_CHROME   (PRO_FSIM_VAL_BASE + 1u) /* 0x21 */
#define PRO_FSIM_VAL_NOSTALGIC_PLUS (PRO_FSIM_VAL_BASE + 2u) /* 0x22 */
#define PRO_FSIM_VAL_USER_CUBE_LUT  (PRO_FSIM_VAL_BASE + 3u) /* 0x23 */

/* Pro Subject Detection item_val codes (under native FACE/EYE dgrp=0x03FA).
 * item_val - 0x20 maps 1:1 to gfx_pro_native_menus_get_ai_subject_af() (1..5),
 * matching pro_osd_abgr_hook.c kAiLabels[]: 1=AUTO, 2=HUMAN+EYE, 3=BIRD, 4=ANIMAL, 5=VEHICLE. */
#define PRO_SUBJ_VAL_BASE           0x0021u  /* 0x21..0x25 -> ai_subject_af 1..5 */
#define PRO_SUBJ_VAL_COUNT          5u       /* HUMAN+EYE, ANIMAL, BIRD, VEHICLE, AUTO AI */
#define PRO_SUBJ_VAL_LAST           (PRO_SUBJ_VAL_BASE + PRO_SUBJ_VAL_COUNT - 1u) /* 0x25 */
#define PRO_SUBJ_VAL_AUTO_AI        (PRO_SUBJ_VAL_BASE + 0u) /* 0x21 -> mode 1 (AUTO 80CLS) */
#define PRO_SUBJ_VAL_HUMAN_EYE      (PRO_SUBJ_VAL_BASE + 1u) /* 0x22 -> mode 2 (HUMAN+EYE) */
#define PRO_SUBJ_VAL_BIRD           (PRO_SUBJ_VAL_BASE + 2u) /* 0x23 -> mode 3 (BIRD) */
#define PRO_SUBJ_VAL_ANIMAL         (PRO_SUBJ_VAL_BASE + 3u) /* 0x24 -> mode 4 (ANIMAL) */
#define PRO_SUBJ_VAL_VEHICLE        (PRO_SUBJ_VAL_BASE + 4u) /* 0x25 -> mode 5 (VEHICLE) */

/* =========================================================================
 * Exact GFX100S 2.13 Native Menu Structs
 * ========================================================================= */

struct FujiMenuTable;

typedef struct {
    uint32_t item_val;
    const struct FujiMenuTable *sub_tbl;
} FujiMenuEntry;

typedef struct {
    uint32_t w[12];
} FujiMenuItemProps;

typedef struct FujiMenuTable {
    uint16_t root_tbl_id;               /* +0x00: must be < 432 */
    uint16_t menu_type;                 /* +0x02: kind (0=STD, 2=Q, 3=FSIM, 8=SUB, 13=DRV) */
    uint16_t disp_grp;                  /* +0x04: UI_SETP_* (< 2192) */
    uint16_t pad06;                     /* +0x06 */
    uint32_t items_per_page;            /* +0x08 */
    uint32_t flags;                     /* +0x0C */
    const struct FujiMenuTable *parent; /* +0x10 */
    const FujiMenuEntry *entries;       /* +0x14 */
    const FujiMenuItemProps *props48;   /* +0x18 */
    uint32_t tbl_id;                    /* +0x1C */
} FujiMenuTable;

/* =========================================================================
 * Pro Native Menu Indices (0..53 -> disp_grp 0x7D5..0x80A across 22 Tables)
 * ========================================================================= */

typedef enum {
    /* 1. DRIVE (tbl=3, 0x015012C8) — 2 Pro modes (0x7D5..0x7D6) */
    PRO_MENU_LIVE_ND          = 0,  /* 0x7D5 */
    PRO_MENU_LIVE_GND         = 1,  /* 0x7D6 */

    /* 2. I.Q. (tbl=93, 0x0153BA48) — 9 streamlined Pro submenus (0x7D7..0x7DF)
     *    (JPEG ULTRA + ULTRA HDR/HIF consolidated into PRO JPEG / HDR;
     *     FILM SIM PRO folded natively into FILM SIMULATION 0x451!) */
    PRO_MENU_PRO_JPEG_HDR     = 2,  /* 0x7D7: STOCK/ULTRA Q98/MAX Q99/ULTRA HDR/HLG HIF 10B/Q99+HDR+HIF */
    PRO_MENU_FAST_COMPACT_RAW = 3,  /* 0x7D8 */
    PRO_MENU_CUSTOM_3D_LUT    = 4,  /* 0x7D9 */
    PRO_MENU_CUSTOM_RECIPES   = 5,  /* 0x7DA */
    PRO_MENU_DR800_EXTENDED   = 6,  /* 0x7DB */
    PRO_MENU_AREA_OPTIMAL_DR  = 7,  /* 0x7DC */
    PRO_MENU_ASYNC_CLARITY    = 8,  /* 0x7DD */
    PRO_MENU_HIGH_ISO_AI_NR   = 9,  /* 0x7DE: OFF / 4F AI NR / SW DGO HDR */
    PRO_MENU_SMOOTH_SKIN_PRO  = 10, /* 0x7DF */

    /* 3. AF/MF (tbl=94, 0x01537B58) — 3 Pro submenus (0x7E0..0x7E2)
     *    (AI SUBJECT AF folded natively into SUBJECT DETECTION SETTING 0x01533060 dgrp=0x3FA;
     *     read via gfx_pro_native_menus_get_ai_subject_af() -> 0..5!) */
    PRO_MENU_MF_GREEN_PDAF    = 11, /* 0x7E0 */
    PRO_MENU_CANON_MF_GUIDE   = 12, /* 0x7E1 */
    PRO_MENU_SNAP_FOCUS       = 13, /* 0x7E2 */

    /* 4. SHOOTING (tbl=95, 0x015537B8) — 9 Pro submenus (0x7E3..0x7EB) */
    PRO_MENU_DUAL_GAIN_SW_DGO = 14, /* 0x7E3: AUTO / LCG BASE / HCG LOW-NOISE / SW DGO HDR */
    PRO_MENU_EXT_SHUTTER      = 15, /* 0x7E4 */
    PRO_MENU_BULB_TIMER       = 16, /* 0x7E5 */
    PRO_MENU_ES_FAST_PRESHOT  = 17, /* 0x7E6 */
    PRO_MENU_PS_BKT_COMBO     = 18, /* 0x7E7 */
    PRO_MENU_FOCUS_STACK      = 19, /* 0x7E8 */
    PRO_MENU_STAR_TRAILS      = 20, /* 0x7E9 */
    PRO_MENU_IBIS_HORIZON     = 21, /* 0x7EA */
    PRO_MENU_ADAPTED_LENSES   = 22, /* 0x7EB */

    /* 5. FLASH SETTING (tbl=96, 0x015373B0) — 1 Pro submenu (0x7EC) */
    PRO_MENU_PRO_FLASH_ES     = 23, /* 0x7EC */

    /* 6. MOVIE (tbl=100, 0x0151A098) — 7 Pro submenus (0x7ED..0x7F3) */
    PRO_MENU_PRO_RECORD_MODE  = 24, /* 0x7ED */
    PRO_MENU_PRO_VID_BITRATE  = 25, /* 0x7EE */
    PRO_MENU_OPEN_GATE_43     = 26, /* 0x7EF */
    PRO_MENU_FLOG2_GAMUT      = 27, /* 0x7F0 */
    PRO_MENU_SHUTTER_ANGLE    = 28, /* 0x7F1 */
    PRO_MENU_SYNCHRO_SCAN     = 29, /* 0x7F2 */
    PRO_MENU_ANAMORPHIC_DESQ  = 30, /* 0x7F3 */

    /* 7. AUDIO SETTING (tbl=103, 0x01517B28) — 1 Pro submenu (0x7F4) */
    PRO_MENU_AUDIO_PRO_DSP    = 31, /* 0x7F4 */

    /* 8. PLAY BACK MENU (tbl=108, 0x01526030) — 3 Pro submenus (0x7F5..0x7F7) */
    PRO_MENU_PB_FOCUS_POINT   = 32, /* 0x7F5 */
    PRO_MENU_PB_FAST_CACHE    = 33, /* 0x7F6 */
    PRO_MENU_FAST_RAW_PREV    = 34, /* 0x7F7 */

    /* 9. SCREEN SET-UP (tbl=425, 0x017DFA9C) — 11 Pro submenus (0x7F8..0x802) */
    PRO_MENU_GLASS_EFFECT     = 35, /* 0x7F8 */
    PRO_MENU_STARLIGHT_MODE   = 36, /* 0x7F9 */
    PRO_MENU_REAR_LCD_REFRESH = 37, /* 0x7FA */
    PRO_MENU_DISPLAY_PROFILE  = 38, /* 0x7FB */
    PRO_MENU_TOP_LCD_PRO_HUD  = 39, /* 0x7FC */
    PRO_MENU_LEVEL_TELEM_HUD  = 40, /* 0x7FD */
    PRO_MENU_SURROUND_VIEW    = 41, /* 0x7FE */
    PRO_MENU_CINEMA_SCOPES    = 42, /* 0x7FF */
    PRO_MENU_DIRECTORS_PIP    = 43, /* 0x800 */
    PRO_MENU_LEICA_KEYSTONE   = 44, /* 0x801 */
    PRO_MENU_STABILITY_TARGET = 45, /* 0x802 */

    /* 10. BUTTON/DIAL (tbl=426, 0x017DCDCC) — 2 Pro submenus (0x803..0x804) */
    PRO_MENU_TOUCH_IN_MENUS   = 46, /* 0x803 */
    PRO_MENU_PRO_FN_SHORTCUTS = 47, /* 0x804 */

    /* 11. CONNECTION SETTING (tbl=429, 0x017DCFAC) — 2 Pro submenus (0x805..0x806) */
    PRO_MENU_WIFI_3X_TURBO    = 48, /* 0x805 */
    PRO_MENU_USBC_TETHER_UVC  = 49, /* 0x806 */

    /* 12. POWER MANAGEMENT (tbl=427, 0x017DF20C) — 4 Pro submenus (0x807..0x80A) */
    PRO_MENU_SYSTEM_TURBO     = 50, /* 0x807 */
    PRO_MENU_FAST_WAKE_CACHE  = 51, /* 0x808 */
    PRO_MENU_SAFE_PWR_CLEAN   = 52, /* 0x809 */
    PRO_MENU_RUNTIME_GUARD    = 53, /* 0x80A */
    PRO_MENU_SOFT_SLEEP       = 54, /* 0x80B: DRAM-preserving Soft-Sleep (default ON) */

    PRO_MENU_COUNT            = 55
} ProMenuId;

/* Back-compat aliases */
#define PRO_MENU_JPEG_ULTRA     PRO_MENU_PRO_JPEG_HDR
#define PRO_MENU_DUAL_GAIN_ISO  PRO_MENU_DUAL_GAIN_SW_DGO

/* =========================================================================
 * RAM-Resident Pro Menu State (ZERO BKUP / NVRAM Flash Writes!)
 * ========================================================================= */

#define PRO_MENU_STATE_MAGIC 0x47465839u /* "GFX9" */

typedef struct {
    uint32_t magic;
    uint32_t installed;
    uint32_t commit_count;
    uint32_t dirty_mask[2];                 /* 64-bit bitmask (2x u32 = zero libatomic!) */
    uint8_t  values[PRO_DGRP_COUNT];        /* RAM-only option values [0..54] (55 bytes) */
    uint8_t  pro_drive_mode;                /* 0 = stock, or 0x0E (Pro PS) / 0x20..0x23 */
    uint8_t  pro_ps_mode;                   /* 0 = stock, or 5..6 */
    uint8_t  pro_film_sim_mode;             /* 0 = stock, or 0x20..0x23 (native 0x451) */
    uint8_t  pro_subject_af;                /* 0 = stock Face/Eye, or 1..5 (native 0x3FA) */
    uint8_t  pro_dr_mode;                   /* 0 = stock DR, or 0x20..0x21 (native 0x469) */
    uint8_t  pro_drp_mode;                  /* 0 = stock DRP, or 0x20..0x21 (native 0x473) */
    uint8_t  pro_skin_mode;                 /* 0 = stock Skin, or 0x20 (native 0x0FF) */
    uint8_t  pro_raw_rec_mode;              /* 0 = stock RAW rec, or 0x20..0x21 (native 0x5E5) */
    uint8_t  pro_raw_bit_mode;              /* 0 = stock RAW bit, or 0x20 (native 0x5E6) */
} ProNativeMenuState;                       /* 20 + 55 + 9 = 84 bytes (4-byte aligned!) */

typedef struct {
    uint32_t hook_addr;
    uint32_t resume_addr;
    uint32_t tramp_addr;
    uint32_t expected_prologue[4];
} ProMenuHookDesc;

extern ProNativeMenuState g_pro_menu_state;

/* Lifecycle & Inspection API */
uint32_t gfx_pro_native_menus_install(void);
uint32_t gfx_pro_native_menus_uninstall(void);
const ProNativeMenuState *gfx_pro_native_menus_state(void);
const FujiMenuTable *gfx_pro_native_menus_get_child_table(uint32_t menu_id);

/* ABI-Stable Setting Getters (Lock-Free Atomic Acquire + Range Clamped) */
uint32_t gfx_pro_native_menus_get_val(uint32_t menu_id);
uint32_t gfx_pro_native_menus_get_mf_green(void);
uint32_t gfx_pro_native_menus_get_glass(void);
uint32_t gfx_pro_native_menus_get_starlight(void);
uint32_t gfx_pro_native_menus_get_lcd_refresh(void);
uint32_t gfx_pro_native_menus_get_display_profile(void);
uint32_t gfx_pro_native_menus_get_toplcd_hud(void);
uint32_t gfx_pro_native_menus_get_telem_level(void);
uint32_t gfx_pro_native_menus_get_touch_menu(void);
uint32_t gfx_pro_native_menus_get_pb_focus_point(void);
uint32_t gfx_pro_native_menus_get_ai_subject_af(void);
uint32_t gfx_pro_native_menus_get_dual_gain(void);
uint32_t gfx_pro_native_menus_get_sw_dgo(void);
uint32_t gfx_pro_native_menus_get_jpeg_hdr(void);
uint32_t gfx_pro_native_menus_get_film_sim_pro(void);
uint32_t gfx_pro_native_menus_get_soft_sleep(void);
uint32_t gfx_pro_native_menus_get_vid_bitrate(void);
uint32_t gfx_pro_native_menus_get_open_gate(void);
uint32_t gfx_pro_native_menus_get_record_mode(void);

/* 4 NVRAM-Safe Menu Hook Dispatchers (C Core + ARMv7 Naked Trampolines) */
uint32_t gfx_pro_hook_menu_pred(uint16_t disp_grp, uint32_t item_val, uint32_t *out_ret);
uint32_t gfx_pro_hook_menu_get(uint16_t disp_grp, uint32_t *out_ret);
uint32_t gfx_pro_hook_menu_gate(uint32_t mode, uint16_t disp_grp, uint32_t item_val, uint32_t *out_ret);
uint32_t gfx_pro_hook_menu_commit(uint16_t disp_grp, uint32_t item_val);

#if defined(__arm__)
void gfx_pro_tramp_menu_pred(void);
void gfx_pro_tramp_menu_get(void);
void gfx_pro_tramp_menu_gate(void);
void gfx_pro_tramp_menu_commit(void);
uint32_t gfx_pro_wrap_pwr_conn_rt1(void);
uint32_t gfx_pro_wrap_pwr_ok_alt(void);
uint32_t gfx_pro_wrap_pwr_conn_okrt2(void);
uint32_t gfx_pro_wrap_pwr_ok(void);
uint32_t gfx_pro_native_menus_get_hooks(ProMenuHookDesc *out_hooks, uint32_t max_hooks);
#endif

#ifdef __cplusplus
}
#endif

#endif /* PRO_NATIVE_MENUS_H */
