"""录像对焦研究模块的 ARM 编译器参数与本地输出目录。"""
import subprocess
from pathlib import Path
OUT = Path(__file__).resolve().parents[3] / ".build" / "focus"
OUT.mkdir(parents=True, exist_ok=True)
FLAGS = [
    "clang",
    "--target=arm-none-eabi",
    "-mcpu=cortex-a7",
    "-marm",
    "-mfloat-abi=soft",
    "-Oz",
    "-ffreestanding",
    "-fno-builtin",
    "-mno-unaligned-access",
    "-nostdlib",
    "-fno-stack-protector",
    "-ffunction-sections",
    "-fdata-sections",
]


def tool(*args):
    """仅在独立构建目录运行本地编译器和链接工具。"""
    subprocess.run(args, cwd=OUT, check=True)
