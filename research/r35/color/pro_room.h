/* SPDX-License-Identifier: GPL-2.0-only
 * Extra room for code and data beside the two A/B slots (GFX100S 2.13).
 *
 *   Room A 0x00DA0000..0x00DDFFFF  code, data and bss linked with slot A
 *   Room B 0x00DE0000..0x00E1FFFF  the same, linked with slot B
 *   Shared 0x00F00000..0x00F1FFFF  work buffers, one copy for both slots
 *
 * Stock 2.13 leaves both holes unused: 0x00DA0000 follows the 8 x 128 KiB flash
 * resource pack that ends there and precedes SD module 3, 0x00F00000 follows
 * slot A and precedes SD module 4. See docs/ROOM.md for the evidence.
 *
 * Whole files go to the room through ROOM_SOURCES in features.py. These
 * attributes move one function or object of a file that stays in the slot.
 */
#ifndef GFX100S_PRO_ROOM_H
#define GFX100S_PRO_ROOM_H

#define PRO_ROOM_A_BASE       0x00DA0000u
#define PRO_ROOM_B_BASE       0x00DE0000u
#define PRO_ROOM_CAP_BYTES    0x00040000u
#define PRO_ROOM_END          0x00E20000u
#define PRO_ROOM_SHARED_BASE  0x00F00000u
#define PRO_ROOM_SHARED_BYTES 0x00020000u

#if defined(__arm__) && defined(PRO_ROOM)
#define PRO_ROOM_CODE    __attribute__((section(".text.pro_room"), noinline))
#define PRO_ROOM_DATA    __attribute__((section(".data.pro_room")))
#define PRO_ROOM_BSS     __attribute__((section(".bss.pro_room"), aligned(64)))
#define PRO_ROOM_SCRATCH __attribute__((section(".bss.pro_shared_room"), aligned(64)))
#else
#define PRO_ROOM_CODE
#define PRO_ROOM_DATA
#define PRO_ROOM_BSS     __attribute__((aligned(64)))
#define PRO_ROOM_SCRATCH __attribute__((aligned(64)))
#endif

#endif /* GFX100S_PRO_ROOM_H */
