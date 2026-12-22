"""GFX100S R15 的 AF5 可选构建。仅操作未压缩的派生 RAM 镜像。"""
from pathlib import Path
import argparse,subprocess,struct,json,sys
from compile import elf_image
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'src'))
from gfx_sd.packing import PackedImage
from gfx_sd.loader import SdLoader
SRC=ROOT/'src/face_detection/af5'
HOOKS=[(0x891e18,'a81900eb','af5_plan',True),(0x892e5c,'080406e3','af5_mask',True),(0x892ab4,'12ff2fe1','af5_pool',False)]
def install(image,folder,clang):
    """编译并在已知 R15 调用点安装，保留原始应用及其他模块。"""
    folder.mkdir(parents=True,exist_ok=True)
    elf=folder/'af5.elf'
    subprocess.run([clang,'--target=armv7-none-eabi','-mcpu=cortex-a7','-marm','-mfloat-abi=soft',
        '-Os','-ffreestanding','-fno-builtin','-fno-stack-protector','-nostdlib','-fuse-ld=lld',
        '-Wl,-T,'+str(SRC/'r15.ld'),'-Wl,-e,af5_pool',SRC/'af5.c',SRC/'r15.c',SRC/'mask.S','-o',elf],check=True)
    raw,segments,symbols=elf_image(elf)
    regions=[];hooks=[]
    for typ,offset,va,_,size,mem,flags,_ in segments:
        if typ!=1:continue
        if va+mem>len(image) or any(image[va:va+mem]):raise ValueError(f'AF5 地址已占用 {va:#x}')
        image[va:va+size]=raw[offset:offset+size]
        regions.append(dict(address=va,file_bytes=size,memory_bytes=mem,flags=flags))
    for site,old,name,link in HOOKS:
        if image[site:site+4].hex()!=old:raise ValueError(f'需要 R15 tracking19 布局 {site:#x}')
        dest=symbols[name]
        value=(0xeb000000 if link else 0xea000000)|(((dest-site-8)//4)&0xffffff)
        struct.pack_into('<I',image,site,value)
        hooks.append(dict(address=site,old_bytes=old,new_bytes=image[site:site+4].hex(),target=dest))
    return dict(name='af5-rc1',regions=regions,hooks=hooks)
def main():
    """选择原有完整功能镜像，在新目录输出 Fast 启动文件。"""
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source',type=Path);parser.add_argument('output',type=Path)
    parser.add_argument('--clang',default='clang')
    args=parser.parse_args()
    if args.source.resolve()==args.output.resolve():raise ValueError('请使用独立的输出目录')
    image=bytearray((args.source/'ffboot.bin').read_bytes())
    module=install(image,args.output,args.clang)
    init=bytearray((args.source/'ffinit.bin').read_bytes())
    struct.pack_into('<I',init,0x478c,0x0a300000)
    config=json.loads((ROOT/'configs/gfx100s-2.13.json').read_text('utf8'))
    init,packed,stage=PackedImage(ROOT).pack(init,image)
    init=SdLoader(ROOT,config).fast(init,stage)
    (args.output/'FFBOOT.BIN').write_bytes(packed)
    (args.output/'FFINIT.BIN').write_bytes(init)
    (args.output/'af5.json').write_text(json.dumps(module,indent=2))
    print(module)
if __name__=='__main__':main()
