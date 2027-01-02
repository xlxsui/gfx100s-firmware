/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef PRO_UI_STYLE_H
#define PRO_UI_STYLE_H

/* Menu type, in layout units of 1.28 px on the 1024 x 768 rear panel.
 * Stock message text uses plain U+0020..U+007E, the proportional face. The
 * converter at 0x03FCBD94 moves ASCII pointers to U+E100, a fixed-pitch face.
 * Labels from this mod use the proportional one. Its letter widths are read
 * from the camera's font at run time and are not stored here. */
#define PRO_UI_EM 36u
#define PRO_UI_LINE_STEP 48u
#define PRO_UI_ADVANCE 20u /* fixed face, and the estimate used when planning a label */
/* Rows and popups have 400 units for a label. A longer one is drawn narrower,
 * as stock does with the x percentage in its message line records. */
#define PRO_UI_LABEL_WIDTH 400u

/* Interface colours for everything drawn over a picture, R G B in the top bytes.
 * The values are stock's own. Add the opacity and pass the result through
 * pro_live_tint(), as in pro_live_tint(UI_C_TEXT | 255u). docs/DESIGN_SYSTEM.md
 * says when to use which, and packer/ui_rules.py checks it. */
#define UI_C_TEXT   0xFFFFFF00u
#define UI_C_QUIET  0xC3C3C300u /* frames and scales that wait */
#define UI_C_ACTIVE 0x8CC8FF00u /* being changed or followed */
#define UI_C_LOCKED 0x00FF0000u
#define UI_C_WARN   0xE8A80000u
#define UI_C_ALERT  0xFF000000u
#define UI_C_BACK   0x00000000u /* backing behind text */
/* Entries of the stock theme palette, for gfx_pro_hook_theme_palette(). */
#define UI_PAL_TILE 30u       /* dark value box, grey 55 */
#define UI_PAL_TILE_LABEL 35u /* its label, grey 110 */
#define UI_PAL_TILE_INK 24u   /* text in the box, grey 160 */

/* Shared by the menu, icon renderer and live displays. */
#define UI_REALA "REALA ACE"
#define UI_FORTE "FORTE CHROME"
#define UI_WARM "WARM NEG+"
#define UI_CUBE "USER .CUBE LUT"
#define UI_NATURAL "NATURAL"
#define UI_REPRO "NATURAL REPRO"
#define UI_HUMAN "HUMAN / EYE"
#define UI_ANIMAL "ANIMAL"
#define UI_BIRD "BIRD"
#define UI_VEHICLE "VEHICLE"

#define UI_RATE_75 "75P"
#define UI_RATE_120 "120P"
#define UI_BR_500 "500"
#define UI_BR_600 "600"
#define UI_BR_720 "720"
#define UI_BR_50 "50"
#define UI_BR_75 "75"
#endif
