# engine_wave.py — 引擎侧波形采集（2026-11-28）
# 订阅引擎诊断流的 diagnostics.wave.snapshot（WS + 票据鉴权），滚动缓冲 7 通道波形：
#   audioIn / gripOut / gripLeftOut / gripRightOut / triggerOut / triggerLeftOut / triggerRightOut
# 关键坑（逆向所得）：
#   1) 握手头必须最小白名单——多带任何额外头（websocket-client 默认的 permessage-deflate
#      扩展协商、Sec-Fetch-*、多余 Origin）一律 401。用裸 socket 手工握手。
#   2) 票据 60s 过期：ws-ticket 用 Bearer(accessToken) POST {path}；accessToken 走
#      meta ui-token → /api/engine/version 三步链。
#   3) WS = ws://127.0.0.1:18758（HTTP 口 +1），子协议 ["gpa6.v1","gpa6.ticket.<票据>"]。
#   4) 订阅 = 连上后发 {"type":"diagnostics.wave.subscribe"} 文本帧；快照 ~31/s。
#   5) ⚠ 载荷结构（2026-11-28 18:0x 实测修正，此前记成"输出通道每帧 32 个增量样本"是错的）：
#      payload = {audioSampleRateHz: 48000, motorSampleRateHz: 1000, waves}
#      waves 的 7 个通道**每帧都是 1000 个样本**（刚起声时从短到长补满）。相邻两帧不是
#      整体右移的关系（峰值每帧只挪 1~2 个样本），时间轴语义只有引擎知道。
#      引擎自带诊断页的画法（_bundle.js 里的 xp()）= 每帧整帧重画：下标 0 在最左、末尾在最右，
#      纵轴固定 ±1.0。本模块照抄这个约定：只留最新一帧，不拼接，不假设每点多少毫秒。
import base64
import json
import os
import re
import socket
import struct
import sys
import threading
import time
import urllib.request

if getattr(sys, "frozen", False):
    _BASE = os.path.dirname(sys.executable)
else:
    _BASE = os.path.dirname(os.path.abspath(__file__))

ORIGIN = "http://127.0.0.1:18757"
PAGE = ORIGIN + "/diagnostics/"
WS_HOST, WS_PORT = "127.0.0.1", 18758
STREAM_PATH = "/api/engine/status/stream"
CHANNELS = ("audioIn", "gripOut", "gripLeftOut", "gripRightOut",
            "triggerOut", "triggerLeftOut", "triggerRightOut")
STALL_S = 3.0          # 引擎诊断页同款：超过 3 秒没新帧算"断流"


def _get_text(url, headers=None, timeout=10):
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def _get_json(url, headers=None, timeout=10):
    req = url if isinstance(url, urllib.request.Request) \
        else urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


class EngineWaveClient:
    """持续订阅引擎波形；快照送入各通道滚动缓冲。线程化 + 断线自动重连。"""

    def __init__(self):
        self.frame = {}          # 最新一帧：{通道: [样本…]}，整帧原子替换
        self.rates = {}          # 引擎给的采样率字段（原样透传给界面）
        self.updated = 0.0
        self.status = "init"
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def snapshot(self, points=500, channels=None):
        """给 UI 轮询：返回引擎**最新一帧**的波形（每通道整帧 = 引擎自己维护的缓冲，
        我们不拼接）。按 points 均匀抽稀，stride 如实返回——界面按
        「第 i 个点 ↔ 原数组下标 i×stride」把整帧铺满画布宽度，不假设每点多少毫秒。
        channels：逗号分隔的通道名，只取要画的（省桥的载荷）。"""
        now = time.time()
        fr = self.frame
        out = {}
        for ch in ([c for c in channels.split(",") if c] if channels else CHANNELS):
            arr = fr.get(ch)
            if not arr:
                continue
            stride = max(1, (len(arr) + points - 1) // points)
            dec = arr[::stride]
            if dec[-1] != arr[-1]:       # 末点 = 数组最后一个样本（画在最右缘）
                dec.append(arr[-1])
            out[ch] = {"n": len(arr), "stride": stride,
                       "v": [round(x, 4) for x in dec]}
        return {
            "ok": self.updated > 0 and now - self.updated < STALL_S,
            "status": self.status,
            "age_ms": round(max(0.0, (now - self.updated) * 1000.0), 1) if self.updated else None,
            "rates": dict(self.rates),
            "channels": out,
        }

    # ---- 内部：鉴权 + 握手 + 收流 ----
    def _auth_token(self):
        html = _get_text(PAGE)
        tok = re.search(r'name="gpa6-ui-token" content="([^"]+)"', html).group(1)
        at = _get_json(ORIGIN + "/api/engine/version",
                       headers={"X-Engine-UI-Token": tok,
                                "X-Engine-UI-Path": "/diagnostics/"})["accessToken"]
        req = urllib.request.Request(
            ORIGIN + "/api/engine/ws-ticket",
            data=json.dumps({"path": STREAM_PATH}).encode(),
            headers={"Authorization": "Bearer " + at,
                     "Content-Type": "application/json"})
        return _get_json(req, timeout=10)["ticket"]

    def _loop(self):
        while not self._stop.is_set():
            try:
                self.status = "auth"
                self._log("鉴权中…")
                ticket = self._auth_token()
                self.status = "connect"
                self._log("票据 ok，握手中…")
                s = self._handshake(ticket)
                self.status = "live"
                self._log("WS 已连接，开始收流")
                s.settimeout(5)
                self._pump(s)
            except Exception as e:
                self.status = "reconnect (%s)" % str(e)[:60]
                self._log("断线: %r" % e)
            self._stop.wait(3.0)
        try:
            self._sock_close()
        except Exception:
            pass

    def _log(self, msg):
        """状态流转落盘（诊断波形卡'未连接'问题）"""
        try:
            with open(os.path.join(_BASE, "engine_wave.log"), "a", encoding="utf-8") as f:
                f.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), msg))
        except Exception:
            pass

    _sock = None

    def _handshake(self, ticket):
        s = socket.create_connection((WS_HOST, WS_PORT), timeout=8)
        s.settimeout(5)
        key = base64.b64encode(os.urandom(16)).decode()
        s.sendall(("\r\n".join([
            "GET " + STREAM_PATH + " HTTP/1.1",
            "Host: %s:%d" % (WS_HOST, WS_PORT),
            "Upgrade: websocket",
            "Connection: Upgrade",
            "Sec-WebSocket-Key: " + key,
            "Sec-WebSocket-Version: 13",
            "Sec-WebSocket-Protocol: gpa6.v1, gpa6.ticket." + ticket,
            "Origin: " + ORIGIN,
        ]) + "\r\n\r\n").encode())
        resp = b""
        while b"\r\n\r\n" not in resp:
            chunk = s.recv(4096)
            if not chunk:
                raise RuntimeError("握手无响应")
            resp += chunk
        head = resp.split(b"\r\n\r\n")[0].decode("utf-8", "replace")
        if " 101 " not in head.splitlines()[0]:
            raise RuntimeError("握手失败: " + head.splitlines()[0])
        return s

    def _ws_send(self, s, text):
        payload = text.encode()
        mask = os.urandom(4)
        n = len(payload)
        if n < 126:
            hdr = struct.pack("!BB", 0x81, 0x80 | n)
        elif n < 65536:
            hdr = struct.pack("!BBH", 0x81, 0x80 | 126, n)
        else:
            hdr = struct.pack("!BBQ", 0x81, 0x80 | 127, n)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        s.sendall(hdr + mask + masked)

    def _pump(self, s):
        self._ws_send(s, json.dumps({"type": "diagnostics.wave.subscribe"}))
        buf = b""
        sock_t0 = time.time()
        while not self._stop.is_set():
            self._sock = s
            op, payload, buf = self._recv(s, buf)
            if op == 8:                      # close → 引擎重启/断流，重走鉴权
                return
            if op == 9:                      # ping → pong
                s.sendall(struct.pack("!BB", 0x8A, 0x80) + os.urandom(4))
                continue
            if op != 1:
                continue
            try:
                ev = json.loads(payload)
            except Exception:
                continue
            if ev.get("type") != "diagnostics.wave.snapshot":
                continue
            waves = (ev.get("payload") or {}).get("waves") or {}
            rates = ev.get("payload") or {}
            # 整帧替换：引擎每帧给的就是完整缓冲，拼接只会造出重复的旧数据
            fr = {}
            for ch in CHANNELS:
                arr = waves.get(ch)
                if isinstance(arr, list):
                    fr[ch] = arr
            self.frame = fr
            self.rates = {k: rates.get(k) for k in ("audioSampleRateHz", "motorSampleRateHz")}
            self.updated = time.time()
            if time.time() - sock_t0 > 300:   # 5 分钟主动重置（防长连接悄悄半死）
                try:
                    s.close()
                except Exception:
                    pass
                return

    def _recv(self, s, buf):
        while True:
            if len(buf) >= 2:
                b0, b1 = buf[0], buf[1]
                op = b0 & 0x0F
                masked = b1 & 0x80
                ln = b1 & 0x7F
                off = 2
                if ln == 126 and len(buf) >= off + 2:
                    ln = struct.unpack("!H", buf[off:off + 2])[0]
                    off += 2
                elif ln == 127 and len(buf) >= off + 8:
                    ln = struct.unpack("!Q", buf[off:off + 8])[0]
                    off += 8
                mk = 4 if masked else 0
                if len(buf) >= off + mk + ln:
                    payload = buf[off + mk: off + mk + ln]
                    if masked:
                        mkey = buf[off:off + 4]
                        payload = bytes(b ^ mkey[i % 4] for i, b in enumerate(payload))
                    return op, payload, buf[off + mk + ln:]
            chunk = s.recv(65536)
            if not chunk:
                return 8, b"", b""
            buf += chunk

    def _sock_close(self):
        s = self._sock
        self._sock = None
        if s:
            try:
                s.close()
            except Exception:
                pass


_CLIENT = None


def start():
    """全局单例启动（panel_web.run 调用）"""
    global _CLIENT
    if _CLIENT is None:
        _CLIENT = EngineWaveClient()
        _CLIENT.start()
    return _CLIENT


def snapshot(channels=None):
    """全局入口（panel_web.Api.engine_wave 调用）；channels 透传见类方法"""
    if _CLIENT is None:
        start()
    return _CLIENT.snapshot(channels=channels)
