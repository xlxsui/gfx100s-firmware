/* GFX100S v2.13 read-only SD / FileX / recording activity (Z23).
 * card+0x21 only covers legacy and downgraded I/O. UHS-II and FileX also
 * fire on reads. Only the three INFO_REC flags gate playback reads. */
#ifndef GFX100S_PRO_MEDIA_BUSY_H
#define GFX100S_PRO_MEDIA_BUSY_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define PRO_FW_SD_ACTIVE_0_U8         0x018742E1u
#define PRO_FW_SD_ACTIVE_1_U8         0x01874309u
#define PRO_FW_UHS2_ACTIVE_0_U8       0x01874331u /* 0x011ED664 .. 0x011EDBC8 */
#define PRO_FW_UHS2_ACTIVE_1_U8       0x0187435Du
#define PRO_FW_FILEX_BUSY_0_U32       0x00E7D538u /* z23_media, clear at 0x00E32D14 */
#define PRO_FW_FILEX_BUSY_1_U32       0x00F7D538u /* clear at 0x00F32D14 */
#define PRO_FW_FILEX_PTR_0_U32        0x00E7D554u /* z23_open_request at 0x00E32238 */
#define PRO_FW_FILEX_PTR_1_U32        0x00F7D554u
#define PRO_FW_SD_MONITOR_U8          0x01A3C798u /* +slot, state 4 = ready */
#define PRO_SD_MONITOR_READY          4u
#define PRO_FW_MODE_MEDIA_WRITE_U8    0x01CC273Fu
#define PRO_FW_COMP_IMAGE_BUF_FLAG_U8 0x01CC0A7Eu
#define PRO_FW_COMP_IMAGE_BUF_FLAG_U16 PRO_FW_COMP_IMAGE_BUF_FLAG_U8 /* Deprecated alias */
#define PRO_FW_MOVIE_SAVE_FLAG_U8     0x01CC1412u

#define PRO_MEDIA_BUSY_BIT_SD0        (1u << 0)
#define PRO_MEDIA_BUSY_BIT_SD1        (1u << 1)
#define PRO_MEDIA_BUSY_BIT_MEDIA_WR   (1u << 2)
#define PRO_MEDIA_BUSY_BIT_COMP_BUF   (1u << 3)
#define PRO_MEDIA_BUSY_BIT_MOVIE_SAVE (1u << 4)
#define PRO_MEDIA_BUSY_BIT_UHS2_0     (1u << 5)
#define PRO_MEDIA_BUSY_BIT_UHS2_1     (1u << 6)
#define PRO_MEDIA_BUSY_BIT_FILEX_0    (1u << 7)
#define PRO_MEDIA_BUSY_BIT_FILEX_1    (1u << 8)
#define PRO_MEDIA_WRITE_ONLY_MASK \
    (PRO_MEDIA_BUSY_BIT_MEDIA_WR | PRO_MEDIA_BUSY_BIT_COMP_BUF | PRO_MEDIA_BUSY_BIT_MOVIE_SAVE)

#if defined(__arm__) && !defined(PRO_AI_HOST_TEST) && !defined(PRO_M1_HOST_TEST) && \
    !defined(PRO_OTA_HOST_TEST) && !defined(PRO_BG_WIFI_HOST_TEST) && \
    !defined(PRO_STOCK_OPT_HOST_TEST) && !defined(PRO_V47_HOST_TEST) && \
    !defined(PRO_HW_PROBE_HOST_TEST) && !defined(PRO_PB_A7R6_HOST_TEST) && !defined(PRO_MEDIA_HOST_TEST)
#define PRO_MEDIA_HW 1
#else
#define PRO_MEDIA_HW 0
#endif

/* A: and B: only. Treat internal drives, relative paths and null as unknown. */
static inline uint32_t gfx_pro_sd_path_slot(const char *path) {
    if (path && path[0] && path[1] == ':') {
        uint32_t d = (uint8_t)path[0] | 0x20u;
        if (d == 'a' || d == 'b') return d - 'a';
    }
    return 2u;
}

#if !PRO_MEDIA_HW && defined(PRO_MEDIA_HOST_TEST)
/* Tests supply the same volatile inputs without dereferencing firmware VAs. */
typedef struct {
    uint8_t monitor;
    const volatile uint8_t *mount;
    uint32_t busy;
    uint8_t legacy_active;
    uint8_t uhs2_active;
} ProMediaHostSlot;
extern ProMediaHostSlot gfx_pro_media_host_slots[2];
#endif

static inline uint32_t gfx_pro_sd_monitor_state(uint32_t slot) {
    if (slot > 1u) return 0u;
#if PRO_MEDIA_HW
    return *(const volatile uint8_t *)(uintptr_t)(PRO_FW_SD_MONITOR_U8 + slot);
#elif defined(PRO_MEDIA_HOST_TEST)
    return gfx_pro_media_host_slots[slot].monitor;
#else
    return 0u;
#endif
}

static inline const volatile uint8_t *gfx_pro_sd_mount_ptr(uint32_t slot) {
    if (slot > 1u) return (const volatile uint8_t *)0;
#if PRO_MEDIA_HW
    uint32_t ptr = *(const volatile uint32_t *)(uintptr_t)
        (slot ? PRO_FW_FILEX_PTR_1_U32 : PRO_FW_FILEX_PTR_0_U32);
    /* Same RAM bounds as p1_card_mount_fp, including null and poison guards. */
    if (ptr >= 0x00040000u && ptr < 0x80000000u) return (const volatile uint8_t *)(uintptr_t)ptr;
#elif defined(PRO_MEDIA_HOST_TEST)
    return gfx_pro_media_host_slots[slot].mount;
#endif
    return (const volatile uint8_t *)0;
}

static inline uint32_t gfx_pro_sd_slot_live(uint32_t slot) {
    if (gfx_pro_sd_monitor_state(slot) != PRO_SD_MONITOR_READY) return 0u;
    const volatile uint8_t *mount = gfx_pro_sd_mount_ptr(slot);
    return mount && *mount == 1u;
}

static inline uint32_t gfx_pro_filex_busy(uint32_t slot) {
    if (slot > 1u) return 1u; /* Never reclaim a DMA buffer for an unknown drive. */
#if PRO_MEDIA_HW
    return *(const volatile uint32_t *)(uintptr_t)
        (slot ? PRO_FW_FILEX_BUSY_1_U32 : PRO_FW_FILEX_BUSY_0_U32);
#elif defined(PRO_MEDIA_HOST_TEST)
    return gfx_pro_media_host_slots[slot].busy;
#else
    return 0u;
#endif
}

static inline uint8_t gfx_pro_media_busy_bits_from_vals(uint8_t sd0, uint8_t sd1,
                                                        uint8_t mode_media_write,
                                                        uint8_t comp_image_buf_flag,
                                                        uint8_t movie_save_flag) {
    uint8_t bits = 0u;
    if (sd0 != 0u)                 bits |= PRO_MEDIA_BUSY_BIT_SD0;
    if (sd1 != 0u)                 bits |= PRO_MEDIA_BUSY_BIT_SD1;
    if (mode_media_write != 0u)    bits |= PRO_MEDIA_BUSY_BIT_MEDIA_WR;
    if (comp_image_buf_flag != 0u) bits |= PRO_MEDIA_BUSY_BIT_COMP_BUF;
    if (movie_save_flag != 0u)     bits |= PRO_MEDIA_BUSY_BIT_MOVIE_SAVE;
    return bits;
}

static inline uint32_t gfx_pro_media_transfer_bits(uint8_t uhs0, uint8_t uhs1,
                                                   uint32_t fx0, uint32_t fx1) {
    return (uhs0 ? PRO_MEDIA_BUSY_BIT_UHS2_0 : 0u) |
           (uhs1 ? PRO_MEDIA_BUSY_BIT_UHS2_1 : 0u) |
           (fx0 ? PRO_MEDIA_BUSY_BIT_FILEX_0 : 0u) |
           (fx1 ? PRO_MEDIA_BUSY_BIT_FILEX_1 : 0u);
}

static inline uint32_t gfx_pro_media_recording_bits(void) {
#if PRO_MEDIA_HW
    return gfx_pro_media_busy_bits_from_vals(0u, 0u,
        *(const volatile uint8_t *)(uintptr_t)PRO_FW_MODE_MEDIA_WRITE_U8,
        *(const volatile uint8_t *)(uintptr_t)PRO_FW_COMP_IMAGE_BUF_FLAG_U8,
        *(const volatile uint8_t *)(uintptr_t)PRO_FW_MOVIE_SAVE_FLAG_U8);
#else
    return 0u;
#endif
}

/* UHS-II error paths after 0x011ED664 can leave the transfer byte set
 * across hot removal. Trust either controller only for its own live card. */
static inline uint32_t gfx_pro_sd_active_bits(uint32_t slot) {
    if (!gfx_pro_sd_slot_live(slot)) return 0u;
#if PRO_MEDIA_HW
    uint8_t sd = *(const volatile uint8_t *)(uintptr_t)
        (slot ? PRO_FW_SD_ACTIVE_1_U8 : PRO_FW_SD_ACTIVE_0_U8);
    uint8_t uhs = *(const volatile uint8_t *)(uintptr_t)
        (slot ? PRO_FW_UHS2_ACTIVE_1_U8 : PRO_FW_UHS2_ACTIVE_0_U8);
#elif defined(PRO_MEDIA_HOST_TEST)
    uint8_t sd = gfx_pro_media_host_slots[slot].legacy_active;
    uint8_t uhs = gfx_pro_media_host_slots[slot].uhs2_active;
#else
    uint8_t sd = 0u, uhs = 0u;
#endif
    return (sd ? (slot ? PRO_MEDIA_BUSY_BIT_SD1 : PRO_MEDIA_BUSY_BIT_SD0) : 0u) |
           (uhs ? (slot ? PRO_MEDIA_BUSY_BIT_UHS2_1 : PRO_MEDIA_BUSY_BIT_UHS2_0) : 0u);
}

static inline uint32_t gfx_pro_media_activity_bits(void) {
    /* FileX can still own buffers while the monitor reports removal. */
    return gfx_pro_media_recording_bits() | gfx_pro_sd_active_bits(0u) |
           gfx_pro_sd_active_bits(1u) |
           gfx_pro_media_transfer_bits(0u, 0u, gfx_pro_filex_busy(0u), gfx_pro_filex_busy(1u));
}

/* HWP2 card_storing_bits is one byte. Keep its ABI and fold either FileX
 * slot into bit 7 only here. Internal consumers retain all nine bits. */
static inline uint8_t gfx_pro_media_write_busy_bits(void) {
    uint32_t bits = gfx_pro_media_activity_bits();
    return (uint8_t)(bits | ((bits & PRO_MEDIA_BUSY_BIT_FILEX_1) >> 1u));
}

static inline uint32_t gfx_pro_is_media_write_busy(void) {
    return gfx_pro_media_activity_bits() != 0u;
}

#ifdef __cplusplus
}
#endif

#endif /* GFX100S_PRO_MEDIA_BUSY_H */
