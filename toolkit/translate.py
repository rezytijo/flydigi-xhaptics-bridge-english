"""Readable English / Indonesian summaries for the bridge's Chinese log lines.

Original log files are never modified: this only produces a display string.
Phrases are replaced longest-first; numbers and identifiers stay in place.
"""
import re

# phrase -> (English, Indonesian)
PHRASES = {
    # stats.log verdicts (usbip_apex6.flow_verdict)
    "引擎有帧但全零(音源未点火)": ("engine sends frames but all are zero (no audio playing)",
                          "mesin mengirim frame tetapi semuanya nol (tidak ada audio)"),
    "dongle写失败(第3层)": ("controller writes failing (layer 3)", "penulisan ke kontroler gagal (lapisan 3)"),
    "全被去重挡下(第2层)": ("all frames filtered as duplicates (layer 2)", "semua frame tersaring sebagai duplikat (lapisan 2)"),
    "正常转发": ("forwarding normally", "meneruskan dengan normal"),
    "无有效帧(检查引擎)": ("no usable frames (check engine)", "tidak ada frame valid (periksa mesin)"),
    "静音开关开启(mute.flag)": ("haptics paused by user (mute)", "haptik dijeda pengguna (mute)"),
    "判层=": ("diagnosis=", "diagnosis="),
    "本周期:": ("this period:", "periode ini:"),
    "投喂=": ("fed=", "dikirim="), "失败=": ("failed=", "gagal="), "去重=": ("dedup=", "duplikat="),
    "节流=": ("throttled=", "dibatasi="), "慢写=": ("slow writes=", "tulis lambat="),
    "相位重置=": ("phase resets=", "reset fase="), "静默=": ("silent=", "senyap="),
    # engine_wave.log
    "WS 已连接，开始收流": ("engine diagnostics stream connected", "aliran diagnostik mesin terhubung"),
    "鉴权中…": ("authenticating with engine…", "autentikasi ke mesin…"),
    "票据 ok，握手中…": ("ticket accepted, handshaking…", "tiket diterima, handshake…"),
    "握手无响应": ("handshake got no response", "handshake tidak direspons"),
    "握手失败": ("handshake failed", "handshake gagal"),
    "断线": ("disconnected", "terputus"),
    # hotplug.log
    "热插拔重载守护启动": ("hot-plug reload watcher started", "pemantau hot-plug dimulai"),
    "热插拔重载守护退出": ("hot-plug reload watcher stopped", "pemantau hot-plug berhenti"),
    "累计触发": ("total triggers", "total pemicu"),
    "目标": ("target", "target"), "排除": ("excluding", "kecuali"), "虚拟设备": ("virtual device", "perangkat virtual"),
    "稳定": ("stable", "stabil"), "拔出确认": ("unplug confirm", "konfirmasi cabut"), "冷却": ("cooldown", "jeda"),
    "在线接口": ("online interfaces", "antarmuka aktif"),
    "状态": ("state", "status"),
    "触发自动重载": ("auto reload triggered", "muat ulang otomatis dipicu"),
    "自动重载失败": ("auto reload failed", "muat ulang otomatis gagal"),
    "自动重载调用结束，进入": ("auto reload finished, entering", "muat ulang selesai, masuk"),
    "设备探测异常（本轮跳过判定）": ("device probe error (skipped this round)", "kesalahan deteksi perangkat (dilewati)"),
    "CM 通知不可用": ("device notifications unavailable", "notifikasi perangkat tidak tersedia"),
    "降级为": ("falling back to", "beralih ke"), "轮询，功能不减": ("polling, same functionality", "polling, fungsi sama"),
    # srv_out.log / engine_xinput
    "出后端 = XInputSetState 直驱": ("output backend = XInput direct (XInputSetState)", "backend output = XInput langsung (XInputSetState)"),
    "输出后端 = XInputSetState 直驱": ("output backend = XInput direct (XInputSetState)", "backend output = XInput langsung (XInputSetState)"),
    "槽位": ("slot", "slot"),
    "手柄上线": ("controller online", "kontroler terhubung"),
    "手柄离线（写调用静默降级）": ("controller offline (writes paused)", "kontroler terputus (penulisan dijeda)"),
    "槽位漂移": ("slot changed", "slot berubah"),
    "连续写失败，重置链路状态并重扫槽位": ("repeated write failures, resetting and rescanning slots",
                          "gagal menulis berulang, reset dan pindai ulang slot"),
    "残留静音标记已": ("stale mute flag is", "penanda mute lama sudah"),
    "自动清除": ("cleared automatically", "dihapus otomatis"),
    "写进程已启动（独立 GIL 隔离）": ("writer process started", "proses penulis dimulai"),
    "写进程启动失败": ("writer process failed to start", "proses penulis gagal dimulai"),
    "写入连续失败，重启写进程": ("repeated write failures, restarting writer", "gagal menulis berulang, memulai ulang penulis"),
    "写入 3s 无响应（子进程卡死）→ 重启写进程": ("writer unresponsive for 3 s, restarting", "penulis tidak merespons 3 dtk, memulai ulang"),
    "XInput 后端加载失败，回落 K5": ("XInput backend failed to load, falling back to K5", "backend XInput gagal dimuat, kembali ke K5"),
    "不可用（力包络层关闭）": ("unavailable (force layer off)", "tidak tersedia (lapisan gaya mati)"),
    "不可用（抖动 v2 关闭）": ("unavailable (rattle layer off)", "tidak tersedia (lapisan getar mati)"),
    "不可用（输入桥关闭，回落假半扣）": ("unavailable (input bridge off)", "tidak tersedia (jembatan input mati)"),
    # app.py notes
    "usbip attach 跳过": ("USB/IP attach skipped (client missing or failed)", "attach USB/IP dilewati (klien tidak ada atau gagal)"),
    "usbip detach 跳过": ("USB/IP detach skipped (client missing or failed)", "detach USB/IP dilewati (klien tidak ada atau gagal)"),
    "pnputil 移除设备跳过": ("removing stale virtual device skipped", "penghapusan perangkat virtual lama dilewati"),
    "引擎看门狗：进程消失，自动拉起（冷却 90s）": ("engine watchdog: engine exited, restarting (90 s cooldown)",
                                "watchdog mesin: mesin berhenti, memulai ulang (jeda 90 dtk)"),
    "引擎看门狗：补挂设备完成": ("engine watchdog: virtual device re-attached", "watchdog mesin: perangkat virtual dipasang ulang"),
    "引擎看门狗：补挂跳过": ("engine watchdog: re-attach skipped", "watchdog mesin: pasang ulang dilewati"),
    "引擎看门狗异常": ("engine watchdog error", "kesalahan watchdog mesin"),
    "引擎停止跳过": ("engine stop skipped", "penghentian mesin dilewati"),
    "未配置引擎路径，跳过启动": ("engine path not configured, start skipped", "path mesin belum diatur, start dilewati"),
    "启动编排中断（GUI 仍会启动）": ("startup sequence interrupted", "urutan start terhenti"),
    "热插拔守护启动失败（不影响主链路）": ("hot-plug watcher failed to start (bridge unaffected)", "pemantau hot-plug gagal (bridge tidak terpengaruh)"),
    "秒级保活模块不可用，退回 45s 旧判据": ("keep-alive module unavailable, using 45 s fallback", "modul keep-alive tidak ada, pakai cadangan 45 dtk"),
    "网页界面不可用，退回 Tk 面板": ("web dashboard unavailable, using basic panel", "dasbor web tidak tersedia, pakai panel dasar"),
    "已有一个实例在运行": ("another instance is already running", "instans lain sudah berjalan"),
    # frame guard
    "停帧判定": ("frame stall detected", "frame macet terdeteksi"),
    "立即设备快速重连": ("quick re-attach now", "pasang ulang cepat sekarang"),
    "停帧持续": ("stall continues", "macet berlanjut"), "冷却中": ("cooling down", "dalam jeda"),
    "帧流已恢复": ("frame stream recovered", "aliran frame pulih"),
    "无需整套重载": ("no full reload needed", "tidak perlu muat ulang penuh"),
    "快速重连后仍无帧": ("still no frames after quick re-attach", "masih tanpa frame setelah pasang ulang"),
    "升级整套重载": ("escalating to full reload", "naik ke muat ulang penuh"),
    "帧流稳定，冷却已复位为": ("stream stable, cooldown reset to", "aliran stabil, jeda direset ke"),
    "源": ("source", "sumber"), "阈值": ("threshold", "ambang"),
    "游戏控制": ("game control", "kontrol game"),
}

_ORDER = sorted(PHRASES, key=len, reverse=True)
_CJK = re.compile(r"[　-〿一-鿿＀-￯]")


def has_cjk(text):
    return bool(_CJK.search(text or ""))


def translate(text, lang="en"):
    """Returns the translated summary, or '' when the line has no Chinese."""
    if not has_cjk(text):
        return ""
    idx = 1 if lang == "id" else 0
    out = text
    for p in _ORDER:
        if p in out:
            out = out.replace(p, PHRASES[p][idx])
    out = out.replace("（", " (").replace("）", ")").replace("，", ", ").replace("：", ": ").replace("→", "->")
    if has_cjk(out):
        out = _CJK.sub("", out).strip() + (" [partly untranslated]" if idx == 0 else " [sebagian tidak diterjemahkan]")
    return re.sub(r"\s{2,}", " ", out).strip()


VERDICTS = {
    "引擎有帧但全零(音源未点火)": "idle",
    "正常转发": "ok",
    "静音开关开启(mute.flag)": "muted",
    "dongle写失败(第3层)": "write_fail",
    "全被去重挡下(第2层)": "dedup",
    "无有效帧(检查引擎)": "no_frames",
}


def verdict_code(stats_line):
    m = re.search(r"判层=(\S+)", stats_line or "")
    if not m:
        return ""
    return VERDICTS.get(m.group(1), "unknown")
