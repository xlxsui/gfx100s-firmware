"""R35 录像 AF-S 的 OG 单次搜索分派和时序修正。热测试与 SD 构建共用一份指令。"""
from keystone import Ks, KS_ARCH_ARM, KS_MODE_ARM
import struct

def programs():
    """在 R26、R29 已有槽的剩余空间生成三个短函数。"""
    arm=Ks(KS_ARCH_ARM,KS_MODE_ARM)
    # OG30 在 R29 的规格过滤后加入。进入此处之前已经核对录像状态、格式和画幅。
    def asm(addr,src):
        """按实际 RAM 运行地址生成当前固定对照模块。"""
        return bytes(arm.asm(src,addr)[0])
    ext=asm(0x870f68,"""cmp lr,#4
        cmpeq r3,#0
        bne normal
        ldr r1,=0x3546708
        ldrh r1,[r1]
        cmp r1,#0x38
        ldreq r1,=0x33cf428
        ldrbeq r1,[r1]
        cmpeq r1,#0x5b
        beq #0x86d2fc
    normal:
        sub r1,lr,#7
        b #0x86d2e0""")
    # OG30 以当前录制格式和单次命令分派。高速分支保留其独立的裁切几何判断。
    early=asm(0x86f360,"""cmp r3,#4
        ldreq r2,=0x3546708
        ldrheq r2,[r2]
        cmpeq r2,#0x38
        beq #0x86e060
        sub r3,r3,#5
        b #0x86f2f0""")
    assert len(early)==32
    code=asm(0x86dbb0,"""ldr ip,=0x1c97f28
        ldrb r2,[ip]
        cmp r2,#0
        ldrbeq r2,[r6,#0x7b]
        cmpeq r2,#0
        bne done
        ldrb r2,[r0,#0xa]
        cmp r2,#4
        blo done
        ldrb r2,[r6,#0x86]
        cmp r2,#1
        shadd16ne r4,r4,r8
        ldrb r2,[ip,#-2]
        cmp r2,#6
        shadd16eq r4,r4,r8
        shadd16 r8,r4,r8
    done:
        mov r2,#6
        b #0x870da0""")
    assert len(ext)<=56 and len(code)<=80
    return asm,early,ext,code

def arrival():
    """OG30/50 近向首扫采用与 OG60 一样的峰位反馈权重，回扫及远向维持原样。"""
    asm=programs()[0]
    # 入口承接已有 rate==6 的条件码，r4、r8 分别是预测位置和实际反馈。
    code=asm(0xedef00,"""beq blend
        cmp r2,#4
        blo done
        cmp r2,#5
        bhi done
        ldrb r2,[r6,#0x86]
        cmp r2,#1
        bne done
        sub r2,r4,r8
        cmp r2,#0x100
        ble done
    blend:
        shadd16 r4,r4,r8
    done:
        b #0x86dbec""")
    return code,asm(0x86dbe8,"b #0xedef00")

def apply_sweep(ram):
    """将实测的 43 和 63 号组合放进 AF37 应用，保留普通 4K 及 AF-C。"""
    asm,early,ext,code=programs()
    changes=((0x86e070,0x13520038,asm(0x86e070,"nop")),
             (0x86f2ec,0xe2433005,asm(0x86f2ec,"b #0x86f360")),
             (0x86d2dc,0xe24e1007,asm(0x86d2dc,"b #0x870f68")),
             (0x870d9c,0xe3a02006,asm(0x870d9c,"b #0x86dbb0")),
             (0x86f360,0,early),(0x870f68,0,ext),(0x86dbb0,0,code))
    regions=[]
    for addr,expected,payload in changes:
        original=struct.pack('<I',expected) if expected else bytes(len(payload))
        if ram[addr:addr+len(payload)]!=original:
            raise ValueError(f'AF37 原指令或槽位不匹配 {addr:x}')
        ram[addr:addr+len(payload)]=payload
        regions.append([addr,len(payload)])
    return regions

def apply_s2(ram, phase="s2"):
    """用实测的定点采样与方向模块生成独立 AF-S 包，移除热测量数据出口。"""
    import json
    from pathlib import Path
    from build_gxo import tool,FLAGS,OUT
    asm=programs()[0]
    changes=apply_sweep(ram)
    def put(addr,old,new):
        """核对实验区边界和基线指令，再写本次应用副本。"""
        if ram[addr:addr+len(new)]!=old:
            raise ValueError(f'AF-S 区域占用 {addr:x}')
        ram[addr:addr+len(new)]=new
        changes.append([addr,len(new)])
    def module(name,entry,start,limit,layout,*options):
        """编译 SD 专用段，留出下一段及无线双槽。"""
        (OUT/'s2.ld').write_text(f"ENTRY({entry}) SECTIONS {{ . = {start}; .text : {{ {layout} *(.text*) *(.rodata*) *(.data*) }} /DISCARD/ : {{ *(.ARM.exidx*) *(.comment*) }} }}")
        tool(*FLAGS,'-DAF_SD',*options,Path(__file__).parent/name,'-Wl,-T,s2.ld','-o','s2.elf')
        tool('llvm-objcopy','-O','binary','s2.elf','s2.bin')
        data=(OUT/'s2.bin').read_bytes()
        assert len(data)<=limit-start
        put(start,bytes(len(data)),data)
    module('af_probe_direction.c','pick',0xedd000,0xedd800,'*(.probe) . = 0xedd400; *(.turn)')
    base='s6' if phase in ('s6c1','s6c2','s6c3') else phase
    if base in ("s4","s5","s6"):
        module('af_transfer.c','transfer',0xede400,0xede800,'*(.transfer)','-DAF_DEEP_DROP',*(['-DAF_WEAK_SUBJECT'] if base=='s6' else []))
        module('af_wait.c','start',0xede800,0xedef00,'*(.start)','-DAF_ALL_OG')
        wait,probe=0xede800,0xede400
    else:
        module('af_wait.c','start',0xedd800,0xede000,'*(.start)')
        wait,probe=0xedd800,0xedd000
    for a,v,inst in [(0x86d96c,0xea6ee47f,f'b #{wait:#x}'),(0x86d984,0xeb000abd,f'bl #{probe:#x}'),(0x86d9c8,0xeb000b9d,'bl #0xedd400')]:
        put(a,struct.pack('<I',v),asm(a,inst))
    if base in ("s5","s6"):
        arrival_code,jump=arrival()
        assert len(arrival_code)<=256
        put(0xedef00,bytes(len(arrival_code)),arrival_code)
        put(0x86dbe8,struct.pack('<I',0x06344f18),jump)
    if base in ("s3","s4","s5","s6"):
        # 两段与真机 RAM 版使用完全相同的入口。省去 S2 的旧画笔。
        module('af_sweep_end.c','select_peak',0xede000,0xede400,'*(.near)')
        put(0x86d730,struct.pack('<I',0xeb000cb3),asm(0x86d730,'bl #0xede000'))
        pen=0x4003dc0
        options=['-DAF_FIRST_FRAME']
    else:
        pen=0x4003c00
        options=[]
    module('af_focus_color.c','paint',pen,0x4004000,'*(.paint)',*options)
    put(0x3fce4c0,struct.pack('<I',0xe1d0c0b0),asm(0x3fce4c0,f'bl #{pen:#x}'))
    if phase in ('s6c1','s6c2','s6c3'):
        # 在 SD 应用副本中接到父任务的原查询点，使用 S6 已移出的旧等待区。
        module('afc_resume.c','select_action',0xeddc00,0xeddf00,'*(.entry)')
        site=0x23c4330
        put(site,asm(site,'bl #0x241b4e4'),asm(site,'bl #0xeddc00'))
    if phase in ('s6c2','s6c3'):
        unit='afc_confidence.c' if phase=='s6c3' else 'afc_consensus.c'
        module(unit,'select_action',0xedd800,0xeddc00,'*(.entry)')
        site=0x2429544
        put(site,asm(site,'bl #0x23d9834'),asm(site,'bl #0xedd800'))
    (OUT/f'{phase}.json').write_text(json.dumps(changes))
    return changes

def apply_s3(ram):
    """五档单点框色同步，OG60 增加第二轮扫描末端的峰值复核。"""
    return apply_s2(ram,"s3")

def apply_s4(ram):
    """OG 三档复用起步等待，换点时对弱方向试探追加近处优先判断。"""
    return apply_s2(ram,"s4")

def apply_s5(ram):
    """OG30 和 OG50 在近向首扫的预测超前时提高同期镜头反馈权重。"""
    return apply_s2(ram,"s5")

def apply_s6(ram):
    """强失焦换点时降低小步远景误导，沿用 S5 落点和绿框反馈。"""
    return apply_s2(ram,"s6")

def apply_s6c1(ram):
    """基于 S6 增加 OG 高速待机旧点复查移交。"""
    return apply_s2(ram,"s6c1")

def apply_s6c2(ram):
    """在 S6C1 基础上复核 OG 视频待机时缺少分组支持的大跳变。"""
    return apply_s2(ram,"s6c2")

def apply_s6c3(ram):
    """在 S6C1 基础上复核无分组估计和无对应调焦目标的反馈跳变。"""
    return apply_s2(ram,"s6c3")

def apply_media(ram):
    """保持 S6C3 的热测地址，在原等待模块尾部加入相册动作 26。"""
    from pathlib import Path
    import json
    from build_gxo import OUT,tool,FLAGS
    changes=apply_s6c3(ram)
    asm=programs()[0]
    start=0xedea20
    def put(addr,expected,data):
        """仅在 AF37 对应的 CI 指令或空闲区安装，登记成包差异。"""
        assert ram[addr:addr+len(data)]==expected,hex(addr)
        ram[addr:addr+len(data)]=data
        changes.append([addr,len(data)])
    # 两个入口仅扩展调试台本身，保留原校验与原动作的跳转条件。
    valid=asm(start,"""blo #0xec3384
        cmp r1,#2
        moveq lr,#1
        beq #0xec3464
        b #0xec3354""")
    run=asm(start+len(valid),"""cmp r0,#26
        bne normal
        ldr r0,[sl,#0x68]
        bl #0xedea60
        mov r7,r0
        b #0xec3e9c
    normal:
        cmp r0,#25
        b #0xec3904""")
    (OUT/'media.ld').write_text("ENTRY(media) SECTIONS { . = 0xedea60; .text : { *(.media) *(.text*) *(.rodata*) } /DISCARD/ : { *(.ARM.exidx*) *(.comment*) } }")
    tool(*FLAGS,Path(__file__).parent/'ci_media.c','-Wl,-T,media.ld','-o','media.elf')
    tool('llvm-objcopy','-O','binary','media.elf','media.bin')
    body=(valid+run).ljust(64,b'\0')+(OUT/'media.bin').read_bytes()
    assert len(valid+run)<=64 and start+len(body)<=0xedef00
    put(start,bytes(len(body)),body)
    put(0xec3350,asm(0xec3350,'blo #0xec3384'),asm(0xec3350,f'b #{start}'))
    put(0xec3900,asm(0xec3900,'cmp r0,#25'),asm(0xec3900,f'b #{start+len(valid)}'))
    (OUT/'s6c3m1.json').write_text(json.dumps(changes))
    return changes

stages={"s1":apply_sweep,"s2":apply_s2,"s3":apply_s3,"s4":apply_s4,"s5":apply_s5,"s6":apply_s6,"s6c1":apply_s6c1,"s6c2":apply_s6c2,"s6c3":apply_s6c3,"s6c3m1":apply_media}
