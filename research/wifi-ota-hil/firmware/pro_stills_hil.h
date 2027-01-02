#pragma once
#include "pro_ota_client.h"

/* Private UI mailbox event. Its subcode must match the outstanding test. */
#define HIL_EVT_SLEEP 0x7e01u
extern uint32_t hil_enter_sleep_req;

enum {
    HIL_ST_OK, HIL_ST_RUNNING, HIL_ST_ERR_DUP, HIL_ST_ERR_BUSY,
    HIL_ST_ERR_THERMAL, HIL_ST_ERR_BATT, HIL_ST_ERR_MAGIC,
    HIL_ST_ERR_MODE, HIL_ST_ERR_TIMEOUT, HIL_ST_ERR_ARG
};
uint32_t gfx_pro_stills_hil_submit(const Gxo1HilTestReq *req);
void gfx_pro_stills_hil_tick(void);
uint32_t gfx_pro_stills_hil_desk_standby_poll_ok(void);
uint32_t gfx_pro_stills_hil_usbc_pd(void);
uint32_t gfx_pro_stills_hil_running(void);
const Gxo1HilTestRes *gfx_pro_stills_hil_has_unsent_result(void);
void gfx_pro_stills_hil_mark_sent(void);
uint32_t stills_now_us(void);
void stills_hil_woke(void);
