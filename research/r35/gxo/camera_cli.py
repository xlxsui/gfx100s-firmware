"""GFX100S 真机 CI 入口。复用模拟器的 button、wait、screenshot、run 语法，通过本机 GXO1 执行。"""

import argparse
import io
import json
from pathlib import Path
import struct
import sys
import time
from urllib.request import Request, urlopen
from gxo_hub import HOME, request, action

BUTTONS = {
    "shutterHalf": "half",
    "half": "half",
    "afOn": "afon",
    "afon": "afon",
    "menu": "menu",
    "back": "back",
    "play": "play",
    "playback": "play",
}


# 扩展操作的编号与 ci_actions.h 对应，电脑只提交动作名。
CI_KEYS = (
    "state",
    "up",
    "down",
    "left",
    "right",
    "center",
    "rearPress",
    "rearLeft",
    "rearRight",
    "frontPress",
    "frontLeft",
    "frontRight",
    "q",
    "fn1",
    "fn2",
    "upRight",
    "downRight",
    "downLeft",
    "upLeft",
    "record",
)
CI_MAGIC = 0x434933
CI_BUILDS = ("v0.35.3", "v0.35.4", "v0.35.5", "v0.35.6", "v0.35.7")
MOVIE_AF = 20
POINT, AIM, RACK = 21, 22, 23
SCREEN_ACTIONS = {"returnLive": 24, "display": 25}
MEDIA = 26
LCD_BUILDS = ("v0.35.2", *CI_BUILDS)


def ci_command(name, ms=0):
    """构造菜单与本地定时录像的固定动作。"""
    if name=="media":
        return dict(action="hil_test",op=5,arg0=CI_MAGIC,arg1=MEDIA,arg2=ms)
    if name in SCREEN_ACTIONS:
        return dict(action="hil_test", op=5, arg0=CI_MAGIC, arg1=SCREEN_ACTIONS[name], arg2=0)
    if name in ("point", "aim", "rack"):
        key = {"point": POINT, "aim": AIM, "rack": RACK}[name]
        if name == "point":
            return dict(action="hil_test", op=5, arg0=CI_MAGIC, arg1=key, arg2=0)
        x, y = ms
        if not 0 <= x < 256 or not 0 <= y < 192:
            raise ValueError("目标坐标超出 256×192 背屏缩略图")
        return dict(action="hil_test", op=5, arg0=CI_MAGIC, arg1=key, arg2=x | (y << 8))
    if name == "movieAF":
        if not 5000 <= ms <= 30000:
            raise ValueError("录像半按测试范围 5 至 30 秒")
        return dict(action="hil_test", op=5, arg0=CI_MAGIC, arg1=MOVIE_AF, arg2=ms)
    if name == "record" and not 1000 <= ms <= 30000:
        raise ValueError("录像范围 1 至 30 秒")
    return dict(
        action="hil_test", op=5, arg0=CI_MAGIC, arg1=CI_KEYS.index(name), arg2=ms
    )


def green_box(path):
    """定位绿色线框四边，排除侧边状态图标及整块绿色背景。坐标使用缩略图像素。"""
    import numpy as np
    from PIL import Image

    with Image.open(path) as img:
        rgb = np.asarray(img.convert("RGB"), dtype=np.int16)
    mask = rgb[:, :, 1] - np.maximum(rgb[:, :, 0], rgb[:, :, 2]) >= 160
    # 四条边需形成闭合矩形，允许取样导致的少量间断。
    for y in np.flatnonzero(mask.sum(axis=1) >= 8):
        line = np.flatnonzero(mask[y])
        for group in np.split(line, np.where(np.diff(line) > 2)[0] + 1):
            if len(group) < 8:
                continue
            left, right = int(group[0]), int(group[-1])
            for bottom in np.flatnonzero(mask[:, left] & mask[:, right]):
                if bottom - y < 7:
                    continue
                box = mask[y : bottom + 1, left : right + 1]
                if (
                    min(
                        box[0].mean(),
                        box[-1].mean(),
                        box[:, 0].mean(),
                        box[:, -1].mean(),
                    )
                    >= 0.75
                    and box[2:-2, 2:-2].mean() < 0.3
                ):
                    return [left, int(y), right, int(bottom)]
    return None


def png(pixels):
    """按 R3 G3 B2 色表展开缩略图，返回 PNG 文件内容。"""
    from PIL import Image

    img = Image.frombytes("P", (256, 192), pixels)
    img.putpalette(
        [
            v
            for x in range(256)
            for v in ((x >> 5) * 255 // 7, ((x >> 2) & 7) * 255 // 7, (x & 3) * 85)
        ]
    )
    out = io.BytesIO()
    img.save(out, "PNG")
    return out.getvalue()


class Camera:
    """复用已配对机身和本机队列，串行运行有回执的单步测试。"""

    def __init__(self, web=18767, token=None):
        """只从本机获取管理令牌。"""
        self.web = web
        self.token = token or (HOME / "gxo.token").read_text()
        self.session = None

    def status(self):
        """返回最新相机样本及其年龄。"""
        c = request(self.web, self.token).get("last_camera") or {}
        r = c.get("r35") or {}
        age = round(time.time() - r["time"], 2) if r else None
        return dict(
            build=c.get("build_tag"),
            online=age is not None and age < 15,
            age=age,
            sample=r,
        )

    def issue(self, cmd):
        """匹配本次请求和同一次开机的回报；不自动重发按键。"""
        status = self.status()
        if not status["online"]:
            raise RuntimeError("相机离线")
        session = status["sample"]["session"]
        if self.session is not None and self.session != session:
            raise RuntimeError("机身已重新启动")
        self.session = session
        if cmd["op"] == 4 and status["build"] not in LCD_BUILDS:
            raise RuntimeError("当前机身版本未提供截图，请使用 GXO1 LCD 调试版")
        extended = cmd.get("arg0") == CI_MAGIC
        if extended and status["build"] not in CI_BUILDS:
            raise RuntimeError("此操作需要 v0.35.3 至 v0.35.7 CI 调试版")
        if extended and cmd["arg1"] >= MOVIE_AF and status["build"] not in ("v0.35.6", "v0.35.7"):
            raise RuntimeError("录像半按测试需要 v0.35.6")
        if extended and cmd["arg1"] in SCREEN_ACTIONS.values() and status["build"]!="v0.35.7":
            raise RuntimeError("返回取景和显示层诊断需要 v0.35.7")
        self.paired_build = status["build"]
        job = request(self.web, self.token, cmd)["pending"]
        timed=extended and cmd["arg1"] in (CI_KEYS.index("record"),MOVIE_AF)
        for _ in range(120 + (cmd["arg2"] // 250 if timed else 0)):
            time.sleep(0.25)
            s = request(self.web, self.token)
            ack = s.get("last_hil_ack") or {}
            # 重连后原件已有同号回执时，重复确认码 2 只表示已收件。继续等原任务结果，不重发按键。
            if ack.get("test_id") == job["test_id"] and ack["status"] not in (0, 2):
                raise RuntimeError(ack)
            result = s.get("last_hil_result") or {}
            r = (s.get("last_camera") or {}).get("r35") or {}
            if (
                result.get("test_id") == job["test_id"]
                and r.get("session") == session
                and r["test"] == job["test_id"]
            ):
                answer = dict(ok=result["status"] == 0, result=result, sample=r)
                if extended:
                    a, b, c, d, e = result["aux"]
                    if cmd["arg1"]==MEDIA:
                        answer["media"]=decode_media(result["aux"])
                    elif cmd["arg1"] == SCREEN_ACTIONS["display"]:
                        answer["display"] = dict(layers=hex(a), base=hex(b), stride=c,
                                                 size=[d&65535,d>>16], scale=[e&65535,e>>16])
                    elif cmd["arg1"] in (POINT, AIM):
                        answer["point"] = dict(
                            xy=[a & 255, a >> 8] if a else None, grid=list(struct.unpack("<bb", b.to_bytes(2, "little"))),
                            position=c, screen=d, format=[e & 255, e >> 8 & 255],
                        )
                    elif cmd["arg1"] == RACK:
                        answer["rack"] = dict(
                            point_a=[a & 255, a >> 8 & 255], point_b=[a >> 16 & 255, a >> 24],
                            position_a=c, before_b=r["before"], position_b=r["after"],
                            before_stop=d >> 16, after_stop=r["position_raw"], recorded_ms=b,
                            af_s=bool(e & 0x10000), af_c=bool(e & 0x20000), refresh_fired=e >> 18,
                            travel_b=r["max_travel"], first_motion_b_ms=r["first_motion_ms"],
                        )
                        # 双点 CI 回执的测速字段在绿框观测开启时记录第二次半按。
                        if result.get("max_us"):
                            first, last = result["min_us"], result["p50_us"]
                            answer["focus_display"] = {
                                "samples": result["max_us"],
                                "green_start_ms": (first & 65535)*10 if first else None,
                                "green_position": (first >> 16) if first else None,
                                "green_last_ms": (last & 65535)*10 if last else None,
                                "green_peak_pixels": result["p95_us"] & 65535,
                            }
                    elif cmd["arg1"] in (CI_KEYS.index("record"), MOVIE_AF):
                        answer["record"] = dict(
                            start_ms=a,
                            recorded_ms=b,
                            stop_ms=c,
                            mode=d & 65535,
                            format=[e & 255, e >> 8 & 255],
                        )
                        if cmd["arg1"] == MOVIE_AF and r["phase"] == 6:
                            answer["movie_af"] = dict(
                                af_s=bool(e & 0x10000), af_c=bool(e & 0x20000),
                                refresh_fired=e >> 18,
                                before=r["before"], release=r["after"], before_stop=d >> 16,
                                after_stop=r["position_raw"], hold_ms=r["elapsed"] * 10,
                                first_motion_ms=r["first_motion_ms"] or None,
                                max_travel=r["max_travel"], peak_score=r["peak_score"],
                                peak_ms=r["peak_ms"] or None,
                            )
                    else:
                        answer["menu"] = dict(
                            screen=a,
                            id=b,
                            cursor=c,
                            count=d,
                            format=[e & 255, e >> 8 & 255],
                            mode=e >> 16,
                        )
                return answer
        raise TimeoutError(f"等待任务 {job['test_id']} 回执超时")

    def dump(self):
        """按同一次开机聚合机身状态、当前页面、镜头和显示层信息。"""
        status=self.status()
        if not status["online"]:
            return dict(ok=False, **status)
        state=self.issue(ci_command("state"))
        info=dict(ok=state["ok"], build=status["build"], sample=state["sample"], menu=state["menu"])
        if status["build"]=="v0.35.7":
            display=self.issue(ci_command("display"))
            info.update(display=display["display"],ok=info["ok"] and display["ok"])
        return info

    def wait_page(self, expected, seconds=8):
        """只轮询菜单状态，等指定页面或光标出现，全程不重发按键。"""
        deadline=time.monotonic()+seconds
        while True:
            info=self.issue(ci_command("state"))
            if info["ok"] and all(info["menu"][key]==value for key,value in expected.items()):
                return info
            if time.monotonic()>=deadline:
                return dict(info,ok=False,expected=expected)
            time.sleep(0.15)

    def screenshot(self, path, half_ms=0):
        """只取本轮 PNG。联测时截图结果和半按回执分开呈现。"""
        info = self.issue(dict(action("screenshot"), arg1=half_ms))
        if not info["ok"]:
            return info
        test = info["result"]["test_id"]
        route = f"http://127.0.0.1:{self.web}/cli/screenshot/{self.session}/{test}.png"
        with urlopen(
            Request(route, headers={"X-OTA-Token": self.token}), timeout=5
        ) as res:
            image = res.read()
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(image)
        data = dict(
            ok=True,
            file=str(path.resolve()),
            green_box=green_box(path),
            width=256,
            height=192,
            bytes=len(image),
            test=test,
            sample=info["sample"],
            result=info["result"],
        )
        if half_ms:
            sample = info["sample"]
            status, at = info["result"]["aux"][:2]
            if at and getattr(self, "paired_build", "") in ("v0.35.5", "v0.35.6", "v0.35.7"):
                data["lens_at_frame"], data["half_at_frame"] = info["result"]["aux"][3:5]
            data.update(
                ok=status == 0,
                half_status=status,
                at_ms=at,
                phase=sample["phase"],
                before=sample["before"],
                after=sample["after"],
                travel=sample["max_travel"],
            )
        return data

    def run(self, steps):
        """检查脚本兼容性后逐步执行，未收到动作确认时保留原始状态码。"""
        plan = []
        for step in steps:
            if "button" in step and step["button"] in BUTTONS:
                name = BUTTONS[step["button"]]
                ms = step.get(
                    "hold_ms", 600 if name == "half" else 500 if name == "afon" else 60
                )
                if name == "half" and not 200 <= ms <= 1500:
                    raise ValueError("半按范围 200 至 1500 ms")
                if name != "half" and ms != (500 if name == "afon" else 60):
                    raise ValueError("此版机身仅支持 AF-ON 500 ms，其他按键 60 ms")
                plan.append(
                    ("button", action(name, ms), step.get("settle_ms", 1000) / 1000)
                )
            elif step.get("button") in CI_KEYS[1:-1]:
                plan.append(("button", ci_command(step["button"]), 0))
            elif "waitPage" in step:
                plan.append(("waitPage",step["waitPage"],0))
            elif step.get("cmd") in SCREEN_ACTIONS:
                plan.append(("button", ci_command(step["cmd"]), 0))
            elif "state" in step or step.get("cmd") == "state":
                plan.append(("button", ci_command("state"), 0))
            elif "record" in step:
                plan.append(
                    (
                        "button",
                        ci_command("record", round(float(step["record"]) * 1000)),
                        0,
                    )
                )
            elif "wait" in step:
                plan.append(("wait", None, float(step["wait"])))
            elif "screenshot" in step and step.get("surface", "main") == "main":
                plan.append(
                    ("screenshot", (step["screenshot"], step.get("half_ms", 0)), 0)
                )
            else:
                raise ValueError(f"真机暂未接入此步骤 {step}")
        if (
            any(x[0] == "screenshot" for x in plan)
            and self.status()["build"] not in LCD_BUILDS
        ):
            raise RuntimeError("任务包含截图，需要 GXO1 LCD 调试版")
        for op, arg, delay in plan:
            if op == "wait":
                info = dict(ok=True, wait=delay)
            elif op == "waitPage":
                info = self.wait_page(arg)
            elif op == "screenshot":
                info = self.screenshot(*arg)
            else:
                info = self.issue(arg)
            if delay:
                time.sleep(delay)
            yield info
            if not info["ok"]:
                break


def decode_media(words):
    """按机身 DCF 目录和文件编号复原相册项目，沿用机身返回的扩展名。"""
    raw=struct.pack("<5I",*words).decode("ascii")
    if raw[0]=="\0":
        return None
    folder,stem,ext=raw[1:9],raw[9:17],raw[17:20]
    name=f"{stem}.{ext}"
    return dict(path=f"{raw[0]}:/DCIM/{folder}/{name}",name=name,
                id=(ord(raw[0])<<24) | int(folder[:3]+stem[4:]))


def media_command(camera,operation,names=(),limit=None):
    """遍历相机当前回放卡。删除按列出的项目逐一交给原厂单张删除，完成后接着读下一项。"""
    def send(value):
        """同步取得相册当前项目，机身返回失败时保留原始错误码。"""
        res=camera.issue(ci_command("media",value))
        if not res["ok"]:
            raise RuntimeError(f"相册动作失败，机身状态 {res['result']['status']}")
        return res["media"]
    item=send(0)
    if item is None:
        # 刚进回放时 UI 已切换，首项的 DCF 路径可能还没有装载。
        time.sleep(0.35)
        item=send(0)
    if operation in ("current","prev","next"):
        if item and operation!="current":
            item=send(1 if operation=="prev" else 2)
        return dict(ok=True,current=item)
    wanted={name.replace(chr(92),"/").upper() for name in names}
    # 列表光标可能停在旧片。按目标编号选一次方向，直到找到或完成一圈。
    direction=1
    if item and wanted:
        numbers=[int(n[-8:-4]) for n in wanted if n[-8:-4].isdigit()]
        if numbers and min(numbers)>int(item["name"][4:8]):
            direction=2
    seen=set()
    items=[]
    while item and item['path'] not in seen:
        path=item['path']
        if operation=="list":
            items.append(item)
            if limit and len(items)>=limit:
                break
        elif wanted.intersection((path.upper(),item["name"].upper())):
            item=send(item["id"])
            items.append(path)
            wanted.discard(path.upper())
            wanted.discard(path.split('/')[-1].upper())
            if not wanted:
                break
            # 删除后原厂可能将光标移到刚经过的后一项。
            seen.clear()
            continue
        seen.add(path)
        item=send(direction)
    if operation=="list":
        return dict(ok=True,items=items)
    report=dict(ok=not wanted,deleted=items,missing=sorted(wanted))
    if items:
        # 原厂删除完成后停在下一张的确认页，结束一批后退出回放。
        report["exit_playback"]=camera.issue(action("play"))["ok"]
    return report


def main():
    """用命令行直接执行单步或模拟器 JSON 场景。"""
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("state")
    sub.add_parser("dump")
    album=sub.add_parser("media",help="原厂回放，按机身相册项目管理照片和视频").add_subparsers(dest="operation",required=True)
    for command in ("current","prev","next"):
        album.add_parser(command)
    album.add_parser("list").add_argument("--limit",type=int)
    album.add_parser("delete",help="按相册文件名或完整路径单张删除，关联文件遵循机身设置").add_argument("names",nargs="+")
    for name in SCREEN_ACTIONS:
        sub.add_parser(name)
    sub.add_parser("record").add_argument("record", type=float)
    btn = sub.add_parser("button")
    btn.add_argument("button", choices=[*BUTTONS, *CI_KEYS[1:-1]])
    btn.add_argument("--hold-ms", type=int, default=argparse.SUPPRESS)
    btn.add_argument("--settle-ms", type=int, default=1000)
    sub.add_parser("wait").add_argument("wait", type=float)
    screen = sub.add_parser("screenshot")
    screen.add_argument("screenshot")
    screen.add_argument("--half-ms", type=int, default=0)
    sub.add_parser("run").add_argument("file", type=Path)
    args = p.parse_args()
    camera = Camera()
    if args.cmd=="media":
        info=media_command(camera,args.operation,getattr(args,"names",()),getattr(args,"limit",None))
        print(json.dumps(info,ensure_ascii=False))
        sys.exit(0 if info["ok"] else 1)
    if args.cmd in ("status","dump"):
        info = camera.status() if args.cmd=="status" else camera.dump()
        print(json.dumps(info, ensure_ascii=False))
        if args.cmd=="dump" and not info["ok"]:
            sys.exit(1)
        return
    steps = (
        json.loads(args.file.read_text(encoding="utf-8-sig"))["steps"]
        if args.cmd == "run"
        else [vars(args)]
    )
    for item in camera.run(steps):
        print(json.dumps(item, ensure_ascii=False), flush=True)
        if not item["ok"]:
            sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, RuntimeError) as e:
        raise SystemExit(str(e))
