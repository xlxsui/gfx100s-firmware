"""GFX100S 2.13 录像对焦适配。复用 R34 留给主测量分派的代码区，镜头命令由原厂控制。"""
import struct
from keystone import Ks, KS_ARCH_ARM, KS_MODE_ARM


def apply(ram):
    """仅在 OG 高速专用入口释放单次分流，普通与 OG 高速单次沿用 AF-C 的复测筛选。"""
    arm = Ks(KS_ARCH_ARM, KS_MODE_ARM)
    # R26 入口已检查录像、格式 8、OG、速率 5/6、读出 92/91 及完整几何。
    # 原厂已经决定转备用的情况在到达本段之前就返回了。
    dispatcher = """
        ldr r1,=0x3546708
        ldrh r2,[r1]
        movw r1,#0x10e
        cmp r2,r1
        cmpne r2,#0x38
        beq #0x86f33c
        ldr r1,=0x86eff0
        b #0x86f32c
    """
    # 复测入口已确认当前命令为 0x38。共用后半段的格式、画幅、速率与读出筛选。
    # OG 低速使用原厂 4/5 组查表。切换时还会沿用取景的 7/8/9 组，两条入口同步恢复。
    slow = """
        push {r0, r1, r2, lr}
        bl check
        pop {r0, r1, r2, lr}
        bne #0x2553d28
        b #0x25b589c
        push {r0, r1, r2, lr}
        bl check
        pop {r0, r1, r2, lr}
        bne #0x25b52d0
        bx lr
    check:
        ldr r0,=0x1c97f24
        ldrb r1,[r0]
        cmp r1,#8
        ldrbeq r1,[r0,#4]
        cmpeq r1,#0
        bxne lr
        ldrb r1,[r0,#2]
        cmp r1,#4
        cmpne r1,#1
        ldreq r2,=0x2a449b8
        ldrbeq r2,[r2]
        cmpeq r2,#2
        bx lr
    """
    changes = ((0x86e060, dispatcher, 0xe59f1014), (0x86e358, "b #0x86e370", 0xe59f1074),
               (0x25b5878,"beq #0x86e088",0x0afe792a), (0x86e088,slow,0),
               (0x889114,"blo #0x86e088",0x3a732b03), (0x889154,"blo #0x86e09c",0x3a74b05d))
    regions = []
    for addr, text, expected in changes:
        patch = bytes(arm.asm(text, addr)[0])
        if struct.unpack_from("<I", ram, addr)[0] != expected:
            raise ValueError(f"缺少 R34 录像对焦分派 {addr:x}")
        ram[addr:addr+len(patch)] = patch
        regions.append([addr, len(patch)])
    return regions
