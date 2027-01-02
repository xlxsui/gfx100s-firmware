"""本地 R35 实验台，直接使用 PR #6 的 GXO1 Hub、TCP 服务、HTTP API 和队列。"""

import argparse
import ipaddress
import json
import os
from pathlib import Path
import secrets
import struct
import webbrowser
import sys
import threading
import time
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from contextlib import contextmanager
REPORT = struct.Struct("<10Ihh11I")
NAMES = "tick ui movie half position_raw focus score lost volume offset write_error close_error test phase before after elapsed session segment skipped first_motion_ms peak_score max_travel".split()

ROOT = Path(__file__).resolve().parents[2]
PR = Path(os.environ.get("GXO_PR", ROOT / "wifi-ota-hil"))
sys.path.insert(0, str(PR / "server"))
import gfx_ota_server as upstream

HOME = Path.home() / ".gfx-r35"
RELEASES = HOME / "releases"
EXTRA = struct.Struct("<I i I I i I")
MAGIC = 0x523335


class Lab(upstream.HubState):
    """把 R35 报告解包为结构化记录，将二进制日志按源偏移还原。"""

    def __init__(self, *args):
        """复用原服务状态和去重，附加本机任务有效期。"""
        super().__init__(*args)
        self.until = 0
        self.bound = None
        self.sample = None
        self.screen = None
        self.bound_generation = 0
        self.submitting = threading.Lock()

    def save_camera_log(self, peer, hello, sdlog_bytes, **fields):
        """先写原始数据再回执，掉线重发覆盖相同偏移。"""
        is_screen = sdlog_bytes.startswith(b"RSC1")
        if not is_screen and not sdlog_bytes.startswith(b"RLG1"):
            return super().save_camera_log(peer, hello, sdlog_bytes, **fields)
        r = dict(zip(NAMES, REPORT.unpack_from(sdlog_bytes, 4)))
        r.update(
            zip(
                (
                    "battery",
                    "battery_c",
                    "stack_free",
                    "measure_rev",
                    "die_c_x10",
                    "peak_ms",
                ),
                EXTRA.unpack_from(sdlog_bytes, 4 + REPORT.size),
            )
        )
        data = sdlog_bytes[4 + REPORT.size + EXTRA.size :]
        if len(data) != hello["sdlog_bytes"]:
            raise ValueError("日志批次长度")
        with self._log_write_lock:
            d = self.logs_dir / f"run-{r['session']:08x}"
            d.mkdir(exist_ok=True)
            if is_screen:
                test, layers = struct.unpack_from("<II", data)
                if test != r["test"] or len(data) != 8 + 256 * 192:
                    raise ValueError("截图任务或尺寸不符")
                # 只保留最近一张，CLI 按拍摄任务号取回，避免误用旧图。
                self.screen = (r["session"], test, layers, data[8:])
                data = b""
            if data:
                suffix = f"-{r['segment']:08x}" if r["segment"] else ""
                p = d / f"AF{r['volume']:06d}{suffix}.LOG"
                with p.open("r+b" if p.exists() else "wb") as stream:
                    if stream.seek(0, 2) < r["offset"]:
                        raise ValueError("日志缺口")
                    stream.seek(r["offset"])
                    stream.write(data)
            entry = dict(
                time=time.time(),
                slot=hello["active_slot"],
                generation=hello["generation"],
                bytes=len(data),
                hil=fields.get("hil_result"),
                **r,
            )
            with (d / "samples.jsonl").open("a", encoding="utf8") as f:
                f.write(json.dumps(entry) + "\n")
            self.sample = entry
            hello["r35"] = entry
        if fields.get("hil_result") or fields.get("hw_probe"):
            return super().save_camera_log(peer, hello, b"", **fields)
        return d.name

    def pop_pending(self):
        """只向当前这一轮开机投递，超时或重启丢弃过期操作。"""
        with self.lock:
            if self.pending and (
                time.monotonic() > self.until
                or self.bound != (self.sample or {}).get("session")
            ):
                self.pending = None
            # 丢失最后一条 ACK 时，以相机下一次报告的实际代数结束队列，避免重复交换。
            if (
                self.pending
                and self.pending.get("action") == "hotswap"
                and self.sample["generation"] != self.bound_generation
            ):
                self.pending = None
            return dict(self.pending) if self.pending else None


def handler(hub):
    """控制面仅绑定本机，保留上游读接口与 RAM 热切换，限制写入类型。"""

    class Local(upstream.make_http_handler(hub, use_tls=False)):
        """在上游校验和排队前限定开发版支持的动作。"""

        def do_GET(self):
            """从回环地址提供本地控制台，其余读接口沿用上游。"""
            if self.path.startswith("/cli/screenshot/"):
                if not secrets.compare_digest(
                    self.headers.get("X-OTA-Token", "").encode(), hub.web_token.encode()
                ):
                    return self._send_json({"error": "授权失败"}, 401)
                image = hub.screen
                if (
                    not image
                    or self.path != f"/cli/screenshot/{image[0]}/{image[1]}.png"
                ):
                    return self._send_json({"error": "此轮未收到截图"}, 404)
                from camera_cli import png

                content = png(image[3])
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)
                return
            if self.path != "/":
                return super().do_GET()
            content = Path(__file__).with_name("panel.html").read_bytes()
            self.send_response(200)
            self._send_sec_headers()
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def do_POST(self):
            """同一时刻只接受一个有配对的相机任务。"""
            with hub.submitting:
                self.submit()

        def submit(self):
            """序列化桌面面板和命令行的请求，防止同时覆盖上一项。"""
            import io

            if self.path != "/api/queue" or not secrets.compare_digest(
                self.headers.get("X-OTA-Token", "").encode(), hub.web_token.encode()
            ):
                return self._send_json({"error": "授权失败"}, 401)
            try:
                n = int(self.headers.get("Content-Length", "0"))
                if not 0 < n <= upstream.MAX_POST_BODY:
                    raise ValueError
                raw = self.rfile.read(n)
                body = json.loads(raw)
                if not isinstance(body, dict):
                    raise ValueError
            except ValueError:
                return self._send_json({"error": "无效请求"}, 400)
            if body.get("action") not in ("hotswap", "hil_test", "cancel"):
                return self._send_json({"error": "仅开放测试及 RAM 切换"}, 400)
            if body["action"] != "cancel":
                if (
                    hub.pop_pending()
                    or not hub.sample
                    or time.time() - hub.sample["time"] > 15
                ):
                    return self._send_json({"error": "相机忙或未连接"}, 409)
                hub.until = time.monotonic() + 60
                hub.bound = hub.sample["session"]
                hub.bound_generation = hub.sample["generation"]
            self.rfile = io.BytesIO(raw)
            return super().do_POST()

    return Local


@contextmanager
def serve(lab, ip, port, web):
    """相机连接局域网地址，管理 API 单独监听回环地址。"""
    with upstream.Gxo1TcpServer(
        (ip, port), lab
    ) as tcp, upstream.TLSThreadingHTTPServer(
        ("127.0.0.1", web), handler(lab), None, lab
    ) as api:
        for server in (tcp, api):
            threading.Thread(
                target=server.serve_forever, args=(0.05,), daemon=True
            ).start()
        try:
            yield tcp.server_address[1], api.server_address[1]
        finally:
            for server in (tcp, api):
                server.shutdown()


def request(web, token, cmd=None):
    """通过上游状态和队列接口收发本机任务。"""
    path = "queue" if cmd else "status"
    req = Request(
        f"http://127.0.0.1:{web}/api/{path}",
        json.dumps(cmd).encode() if cmd else None,
        headers={"X-OTA-Token": token, "Content-Type": "application/json"},
    )
    with urlopen(req, timeout=5) as resp:
        return json.load(resp)


def action(name, ms=600, count=1):
    """将中文使用说明中的按键名称映射到固定 HIL 操作。"""
    if name == "cancel":
        return {"action": "cancel"}
    if name.startswith("measure-"):
        return dict(action="hotswap", release=name)
    base = dict(action="hil_test")
    if name == "screenshot":
        return dict(base, op=4, arg0=0x3144434C)
    if name == "half":
        return dict(base, op=2, arg0=count, arg1=ms, arg2=400)
    if name == "play":
        return dict(base, op=1)
    if name == "photo":
        return dict(base, op=3, arm_magic=0x53485554)
    if name in ("menu", "back", "afon"):
        return dict(
            base, op=6 if name == "afon" else 5, arg0=MAGIC, arg1=int(name == "back")
        )
    raise ValueError(name)


def suite(web, token):
    """等待上一轮松手后的结果再开始下一轮。"""
    for ms in [300, 600, 1200]:
        job = request(web, token, action("half", ms))["pending"]
        for _ in range(120):
            time.sleep(0.25)
            s = request(web, token)
            ack = s.get("last_hil_ack") or {}
            if ack.get("test_id") == job["test_id"] and ack["status"]:
                raise RuntimeError(ack)
            result = s.get("last_hil_result") or {}
            if result.get("test_id") == job["test_id"]:
                print(ms, result, flush=True)
                if result["status"]:
                    raise RuntimeError(result)
                break
        else:
            raise TimeoutError(job["test_id"])


def main():
    """复用旧配对信息，手动启动独立实验服务。"""
    cli = argparse.ArgumentParser()
    cli.add_argument(
        "cmd",
        choices="serve panel status suite half play menu back afon photo measure-1 measure-2 cancel".split(),
    )
    cli.add_argument("--ip", default="127.0.0.1")
    cli.add_argument("--port", type=int, default=18765)
    cli.add_argument("--web", type=int, default=18767)
    cli.add_argument("--ms", type=int, default=600)
    cli.add_argument("--count", type=int, default=1)
    args = cli.parse_args()
    tokenfile = HOME / "gxo.token"
    if args.cmd == "serve":
        if not ipaddress.IPv4Address(args.ip).is_private or args.ip == "0.0.0.0":
            cli.error("请选择本机局域网地址")
        lab = Lab(
            RELEASES,
            HOME / "gxo-logs",
            (HOME / "pair.key").read_bytes(),
            secrets.token_hex(24),
        )
        with serve(lab, args.ip, args.port, args.web):
            tokenfile.write_text(lab.web_token)
            print("GXO1 已启动，等待相机连接", flush=True)
            threading.Event().wait()
    else:
        token = tokenfile.read_text()
        if args.cmd == "panel":
            webbrowser.open(f"http://127.0.0.1:{args.web}/#" + token)
            return
        if args.cmd == "suite":
            return suite(args.web, token)
        s = request(
            args.web,
            token,
            None if args.cmd == "status" else action(args.cmd, args.ms, args.count),
        )
        if args.cmd == "status":
            s = {
                k: s.get(k)
                for k in ["last_seen_utc", "last_camera", "last_hil_result", "pending"]
            }
        print(json.dumps(s, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except HTTPError as exc:
        raise SystemExit(exc.read().decode())
