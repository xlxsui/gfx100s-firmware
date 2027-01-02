"""R35 真机调试。等待取景，采集半按前、中、后的独立图像及机身测量，保存同轮报告。"""

import argparse
from datetime import datetime
import json
from pathlib import Path
import time

from camera_cli import Camera, HOME, ci_command


def wait_ready(camera, timeout):
    """等拍照或视频待机，进入测试时从普通菜单返回取景，沿用已有的设备会话。"""
    end = time.monotonic() + timeout
    backed = False
    while True:
        state = camera.status()
        s = state["sample"]
        latest = state["build"]=="v0.35.7"
        if state["online"] and latest and s["ui"]==5 and not backed:
            backed = True
            camera.issue(ci_command("returnLive"))
            continue
        standby = not s.get("movie") or (latest and s["movie"]==1)
        if state["online"] and s["ui"] == 3 and standby and not s["half"]:
            camera.session = s["session"]
            return state
        if time.monotonic() >= end:
            raise TimeoutError(
                "等待取景超时" if state["online"] else "等待相机上线超时"
            )
        time.sleep(0.5)


def focus_lamp(frame):
    """读取 v0.35.5 拍照布局左下角指示灯，记录独立于镜头动作的显示信号。"""
    from PIL import Image

    with Image.open(frame["file"]) as img:
        # R3G3B2 调色板的黄绿色实心点，当前取景中覆盖 36 个像素。
        lamp = img.crop((21, 166, 28, 172)).convert("RGB")
        return dict((rgb, count) for count, rgb in lamp.getcolors()).get((109, 255, 0), 0) >= 24


def summarize(frames):
    """分别提取按键回执、镜头行程和松手后位置变化。只对半按帧读取动作字段。"""
    mid = frames.get("half", {})
    if "half_status" not in mid:
        return {}
    m = mid["sample"]
    stats = dict(
        half_status=mid["half_status"],
        green_box=mid.get("green_box"),
        new_green_box=bool(
            mid.get("green_box") and not frames["before"].get("green_box")
        ),
        lens_moved=bool(m["max_travel"]),
        phase=m["phase"],
        hold_ms=m["elapsed"] * 10,
        capture_ms=mid["at_ms"],
        lens_at_frame=mid.get("lens_at_frame"),
        half_at_frame=mid.get("half_at_frame"),
        first_motion_ms=m["first_motion_ms"] or None,
        before=m["before"],
        release=m["after"],
        travel=m["max_travel"],
        peak_score=m["peak_score"],
        peak_ms=m["peak_ms"] or None,
    )
    if all(frames.get(name, {}).get("file") for name in ("before", "half", "after")):
        lamps = [focus_lamp(frames[name]) for name in ("before", "half", "after")]
        stats["lamp_sequence"] = lamps
        stats["lamp_pulse"] = lamps == [False, True, False]
        # 独立报告实机响应，保留原始半按回执和严格测试结果。
        stats["action_observed"] = stats["lamp_pulse"] or stats["lens_moved"]
        if stats["lamp_pulse"] and stats["first_motion_ms"]:
            stats["lamp_before_motion"] = stats["capture_ms"] < stats["first_motion_ms"]
    if "file" in frames.get("after", {}):
        later = frames["after"]["sample"]
        stats.update(
            later=later["position_raw"],
            delta_after=later["position_raw"] - m["after"],
            sample_gap_ms=((later["tick"] - m["tick"]) % (1 << 32)) * 10,
        )
    return stats


def smoke(camera, out, wait=60, half_ms=600):
    """一次只半按一次。回执为阶段五时继续取松手后画面，始终保留已采集的步骤。"""
    folder = Path(out) / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    folder.mkdir(parents=True)
    frames = {}
    report = dict(
        directory=str(folder.resolve()), requested_ms=half_ms, frames=frames, ok=False
    )
    try:
        initial = wait_ready(camera, wait)
        report.update(
            build=initial["build"], session=camera.session, initial=initial["sample"]
        )
        for label, hold in (("before", 0), ("half", half_ms), ("after", 0)):
            item = camera.screenshot(folder / (label + ".png"), hold)
            frames[label] = item
            if not item["ok"] and not (
                label == "half"
                and item.get("phase") == 5
                and item.get("half_status") == 7
            ):
                report["error"] = f"{label} 任务异常，状态 {item['result']['status']}"
                break
        else:
            report["ok"] = frames["half"]["ok"]
            if not report["ok"]:
                report["error"] = "半按位未置位，已保留松手后样本"
    except (RuntimeError, OSError, ValueError) as exc:
        report["error"] = str(exc)
    report["metrics"] = summarize(frames)
    (folder / "report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False), encoding="utf8"
    )
    return report


def main():
    """输出适合持续集成读取的摘要，保留原始机身回执到测试目录。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=HOME / "smoke")
    parser.add_argument("--wait", type=float, default=60)
    parser.add_argument("--half-ms", type=int, default=600)
    args = parser.parse_args()
    if not 200 <= args.half_ms <= 1500:
        parser.error("半按范围 200 至 1500 ms")
    result = smoke(Camera(), args.out, args.wait, args.half_ms)
    print(
        json.dumps(
            {k: v for k, v in result.items() if k not in ("initial", "frames")},
            ensure_ascii=False,
        )
    )
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
