/* SPDX-License-Identifier: GPL-2.0-only
 * 中文模块说明：为 GFX100S R34 接入独立的照片 LUT，保留原有 RA、FC、录像和 USB 行为。
 * 文件异步读取及解析来自 kevin-hoomes/GFX100S-3000LUT 5c5c5c8，基于 YutingXu v0.2。
 */
#include <stdint.h>
#include "pro_hw_lut_rawconv.h"
#include "pro_card_load.h"

enum { MODE=0x7d9, FILE_ID=0x80d, FOLDER=0x80e, MIX=0x80f, PARENT=0x340 };
static uint32_t mode, file_id, folder, pending, mix=10, active_folder, active_mix;
static volatile uint32_t load_mix=10;
static uint32_t checking, refresh;
char r35_names[64][48] = {"SELECT FOLDER"};
char r35_status[28] = "LUT FILE";
static const char *const errors[]={"LUT FILE","LUT - NO CARD","LUT - NO FILE","LUT - BAD SIZE",
    "LUT - BAD FILE","LUT - CUT OFF","LUT - IO ERROR","LUT - BUSY","LUT - LOADING"};

/* 在后台任务一次性混合恒等表与所选表。使用读卡器已有的缓存同步。 */
static int32_t finish_mix(ProCubeStream *st, ProCacheSyncStats *stats) {
    int32_t rc=pro_cube_stream_finish(st,stats);
    uint32_t strength=load_mix;
    if (!rc && strength<10) {
        for (uint32_t i=0;i<4096;i++) {
            for (uint32_t c=0;c<3;c++) {
                uint16_t *v=st->dst_lut+4*i+c;
                uint32_t identity=((i>>(4*c))&15)*273;
                *v=(*v*strength+identity*(10-strength)+5)/10;
            }
        }
        /* 上游在解析完毕时已清过缓存，混合改写后再向 ISP 发布最终值。 */
        pro_hwlut_dcache_clean_range(st->dst_lut,PRO_HWLUT_SLOT_BYTES,stats);
    }
    return rc;
}
#define pro_cube_stream_finish finish_mix
#include "pro_card_load.c"
#undef pro_cube_stream_finish

/* 原菜单调用的寄存器在不属于 R35 时由汇编跳板原样交还。 */
static int index_of(uint32_t g) {
    return g==MODE ? 0 : g==FOLDER ? 1 : g==FILE_ID ? 2 : g==MIX ? 3 : -1;
}

/* 只在用户打开 LUT 功能之后提交异步请求，复用上游文件序号协议。 */
static void request(uint32_t slot) {
    char tag[56]; tag[0]='L'; tag[1]='T'; tag[2]='*';
    uint32_t k=3;
    if (slot>=10) tag[k++]='0'+slot/10;
    tag[k]='0'+slot%10; tag[k+1]=0;
    /* 有目录快照时直接读取文件，切换强度不再遍历文件夹。 */
    if (slot<pro_card_lut_count()) lut_fill_path(tag,slot);
    load_mix=mix;
    pending=slot;
    pro_card_use(PRO_CARD_LUT,FILE_ID,slot,tag);
}

/* 将后台已完成的列表和调色表交给 UI，不在绘制或拍摄时同步读卡。 */
static void poll_files(void) {
    if (checking || !pro_card_due() || ((uint32_t(*)(void))0x57e58)()!=1) return;
    checking=1;
    pro_card_apply(1);
    uint32_t count=pro_card_lut_count();
    for (uint32_t i=0;i<count;i++) pro_card_lut_shown(i,r35_names[i],48);
    if (!count) __builtin_memcpy(r35_names[0],"NO FILE",8);
    if (refresh) {
        refresh=0;
        UI_TAKE_ALL(0);
    }
    checking=0;
}

/* 只更新可变标题，所有字符串均留在应用 RAM 中。 */
static void title(void) {
    const char *s=errors[pro_card_row(PRO_CARD_LUT)];
    unsigned i=0;
    do {r35_status[i]=s[i];} while (s[i++]);
}

/* 判定新增的四行及其选项。空文件夹仍显示状态。 */
int r35_pred(uint32_t g,uint32_t v) {
    if (g==9 && v>=PARENT && v<PARENT+4) {
        poll_files();
        if (v==PARENT+2) title();
        return 0;
    }
    if (index_of(g)<0) return -1;
    poll_files();
    if (g==FILE_ID && v>=pro_card_lut_count()) return v?3:1;
    return 0;
}

/* 原厂 UI 定期查询时接收后台结果。 */
int r35_get(uint32_t g) {
    poll_files();
    switch(g) {
        case MODE:return mode;
        case FILE_ID:return pending<pro_card_lut_count()?pending:0;
        case FOLDER:return folder;
        case MIX:return mix;
        default:return -1;
    }
}

/* 叶子只进入即时应用路径，避免把临时 LUT 值写入原厂设置。 */
int r35_gate(uint32_t kind,uint32_t g,uint32_t v) {
    if (g==9 && v>=PARENT && v<PARENT+4) return 0;
    if (index_of(g)<0) return -1;
    return kind==1 && (!r35_pred(g,v));
}

/* 菜单操作只发布请求。后台成功后由 UI 复调文件项，一次性交换缓冲。 */
int r35_commit(uint32_t g,uint32_t v) {
    if (g==9 && v>=PARENT && v<PARENT+4) return 0;
    if (index_of(g)<0) return -1;
    if (pro_card_applying()) {
        if (g==FILE_ID && pro_card_use(PRO_CARD_LUT,g,v,0)) {
            file_id=pending=v;
            active_folder=folder;
            active_mix=load_mix;
            refresh=1;
        }
        return 0;
    }
    if (g==MODE && v<=2) {
        mode=v;
        if (!mode) {
            pro_card_drop(PRO_CARD_LUT);
        } else if (!gfx_pro_hwlut_card_lut() || pending!=file_id || active_folder!=folder || active_mix!=mix) request(pending);
    } else if (g==FOLDER && v<64 && (v!=folder || !pro_card_lut_count())) {
        pro_card_drop(PRO_CARD_LUT);
        folder=v;
        pending=0;
        pro_card_lut_set_folder(v);
        if (mode) request(0);
    } else if (g==FILE_ID && v<pro_card_lut_count()) {
        pending=v;
        if(mode && (v!=file_id || folder!=active_folder || !gfx_pro_hwlut_card_lut() || pro_card_row(PRO_CARD_LUT))) request(v);
    } else if (g==MIX && v<=10 && v!=mix) {
        mix=v;
        if(mode) request(pending);
    }
    title();
    return 0;
}

/* 录像、回放、关闭和没有表时走原来的胶片路径。 */
static uint32_t use_lut(uint32_t display) {
    uint32_t dial=RD8(0x01c97eb8);
    return (mode==2 || (mode==1 && display==1)) && display<=1 &&
           dial>=33 && dial<=36 && active_folder==folder && gfx_pro_hwlut_card_lut()!=0;
}

/* 原厂的数量查询只在已发布自定义表时扩展。 */
uint32_t r35_count(void) {
    return use_lut(1)?7:5;
}

/* 旧查询跳板保留 RA 槽 3、FC 槽 4 及原厂表。 */
uint32_t r35_pointer(const uint16_t **out,uint32_t id) {
    if (id<5) return ((uint32_t(*)(const uint16_t **,uint32_t))0x870100)(out,id);
    if (id>6 || !out) return 0;
    const uint16_t *lut=gfx_pro_hwlut_card_lut();
    if (!lut) return 0;
    *out=lut;
    return 1;
}

/* 监看走槽 6，主图走槽 5；原厂转换路径仍由原有逻辑选择。 */
int r35_route(const void *ctx,uint32_t display,uint8_t *transform,uint8_t *slot) {
    if (!transform || !slot || !use_lut(display)) return -1;
    *transform=0;
    *slot=display?6:5;
    return 0;
}

/* 沿用机身 EEPROM 的 ISP 输出开关。 */
int r35_enable(const void *ctx,uint32_t display) {
    if (!use_lut(display)) return -1;
    return ((uint32_t(*)(uint32_t))0x129d2d8)(0x22034+display)?1:-1;
}

/* 上游读卡器复制一次请求记录，不依赖机身 C 运行库。 */
void __aeabi_memcpy4(void *dst,const void *src,uint32_t len) {
    uint8_t *d=dst;
    const uint8_t *s=src;
    while (len--) *d++=*s++;
}
