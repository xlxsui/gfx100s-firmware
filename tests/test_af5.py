"""用合成镜像验证 AF5 可选接点和 R15 的原有调度交接。"""
from pathlib import Path
import os,sys,struct,tempfile,unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from build_af5 import HOOKS,install,elf_image

@unittest.skipUnless(os.getenv('AF5_CLANG'),'运行 ARM 接点测试需要设置 AF5_CLANG')
class Af5Bridge(unittest.TestCase):
    """使用 Cortex-A7 指令跑过调度、局部参数和原厂尾调用。"""
    def test_r15(self):
        """确认原有调度返回值、单次定向窗、姿态掩码及关闭时让路。"""
        from unicorn import Uc,UC_ARCH_ARM,UC_MODE_ARM
        from unicorn.arm_const import UC_ARM_REG_PC,UC_ARM_REG_LR,UC_ARM_REG_SP,UC_ARM_REG_R0,UC_ARM_REG_R1,UC_ARM_REG_R2,UC_ARM_REG_R9
        with tempfile.TemporaryDirectory() as tmp:
            data=bytearray(0x4b30000)
            for at,old,_,_ in HOOKS:data[at:at+4]=bytes.fromhex(old)
            install(data,Path(tmp),os.environ['AF5_CLANG'])
            _,_,sym=elf_image(Path(tmp)/'af5.elf')
            u=Uc(UC_ARCH_ARM,UC_MODE_ARM)
            u.mem_map(0,0x5000000);u.mem_write(0,bytes(data))
            def word(at,v):
                """准备一次请求。"""
                u.mem_write(at,struct.pack('<I',v))
            def read(at):
                """读回原机结构字段。"""
                return struct.unpack('<I',u.mem_read(at,4))[0]
            def step(start,end):
                """运行到原有控制流的下一条指令。"""
                u.reg_write(UC_ARM_REG_SP,0x4800000);u.emu_start(start,end,count=50000)
                self.assertEqual(u.reg_read(UC_ARM_REG_PC),end)
            word(0x8984c0,0xe12fff1e)
            u.reg_write(UC_ARM_REG_R0,1)
            step(0x891e18,0x891e1c)
            self.assertEqual(u.reg_read(UC_ARM_REG_R0),1)
            rt=0x4930000
            u.mem_write(0x1c982b7,bytes([1,0,1]))
            for a,v in [(0,23),(24,1),(28,320<<16),(32,240<<16)]:word(rt+a,v)
            st=sym['state']
            word(st+4,320);word(st+8,240);word(st+36,31)
            u.mem_write(st+76,struct.pack('<4I',300,220,40,40))
            step(0x891e18,0x891e1c)
            self.assertEqual([read(rt+i) for i in range(64,84,4)],[1,160,120,320,240])
            u.reg_write(UC_ARM_REG_R9,0x100000)
            step(0x892e5c,0x892e60)
            self.assertEqual(read(0x100000),31<<8)
            self.assertEqual(u.reg_read(UC_ARM_REG_R0),0x6408)
            u.mem_write(0x1c982b7,bytes(3))
            for reg,v in [(UC_ARM_REG_R0,0x200000),(UC_ARM_REG_R1,0x300000),(UC_ARM_REG_R2,0x400000),(UC_ARM_REG_LR,0x410000)]:
                u.reg_write(reg,v)
            word(0x400000,0xe12fff1e)
            step(0x892ab4,0x410000)
            self.assertEqual(read(0x200000),0)
