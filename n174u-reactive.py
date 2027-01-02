#!/usr/bin/env python3
"""n174u reactive daemon: temperature driven fans + reactive ARGB lighting.

Lighting zones (OpenRGB SDK server on 127.0.0.1:6742):
  - Zotac GPUs (index 0/1): off = free, dim blue = model loaded, thermal color = active
  - Case fan rings (hub on ARGB header 3): effect per state (idle/active), heat-map palette
  - Base strip (ARGB header 2): effect per state (comet sweep while GPUs are active, ...)
Fans (Nuvoton NCT6799):
  - Case hub (CHA_FAN4 = pwm6): temperature curve, fast rise / slow fall
  - CPU cooler (CPU_FAN = pwm2): BIOS auto, forced full while GPU is active/hot
WebUI + JSON API on web.host:web.port (default 0.0.0.0:8090).
"""
import argparse
import base64
import colorsys
import copy
import csv
import glob
import hmac
import http.server
import json
import logging
import math
import os
import select
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

LOG = logging.getLogger("reactive")

STRIP_EFFECTS = ("off", "static", "breathe", "rainbow", "wave", "comet", "visor")
RING_EFFECTS = ("off", "static", "breathe", "rainbow", "wave", "comet")
MANUAL_FLAG = "/opt/n174u-reactive/MANUAL"
HEARTBEAT_FILE = "/run/n174u-reactive/heartbeat"
MAX_BODY_BYTES = 65536
GPU_STALE_S = 5.0
HISTORY_MAX = 600
HISTORY_POINTS = 120
EVENTS_MAX = 50


# ------------------------------------------------------------- validation ---
def _v_num(v, name, lo=None, hi=None, integer=False):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ValueError("%s debe ser numerico" % name)
    if not math.isfinite(float(v)):
        raise ValueError("%s debe ser finito" % name)
    if integer:
        if int(v) != v:
            raise ValueError("%s debe ser entero" % name)
        v = int(v)
    else:
        v = float(v)
    if lo is not None and v < lo:
        raise ValueError("%s fuera de rango (min %s)" % (name, lo))
    if hi is not None and v > hi:
        raise ValueError("%s fuera de rango (max %s)" % (name, hi))
    return v


def _v_bool(v, name):
    if not isinstance(v, bool):
        raise ValueError("%s debe ser booleano" % name)
    return v


def _v_color(v, name):
    s = str(v).strip().lstrip("#").upper()
    if len(s) != 6 or any(ch not in "0123456789ABCDEF" for ch in s):
        raise ValueError("%s debe ser color RRGGBB" % name)
    return s


def _v_section(cfg, key):
    v = cfg.get(key)
    if not isinstance(v, dict):
        raise ValueError("seccion %s debe ser objeto" % key)
    return v


def _v_points(points, name, tlo, thi, vlo, vhi, integer):
    if not isinstance(points, list) or not (2 <= len(points) <= 16):
        raise ValueError("%s debe tener entre 2 y 16 puntos" % name)
    out = []
    prev = None
    for i, item in enumerate(points):
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            raise ValueError("%s[%d] debe ser [x, y]" % (name, i))
        x = _v_num(item[0], "%s[%d][0]" % (name, i), tlo, thi)
        if prev is not None and x <= prev:
            raise ValueError("%s debe tener temperaturas crecientes" % name)
        prev = x
        if integer:
            y = _v_num(item[1], "%s[%d][1]" % (name, i), vlo, vhi, integer=True)
        else:
            y = _v_color(item[1], "%s[%d][1]" % (name, i))
        out.append([x, y])
    return out


def validate_config(raw):
    """Return a normalized deep copy of the config or raise ValueError."""
    if not isinstance(raw, dict):
        raise ValueError("config debe ser un objeto JSON")
    cfg = copy.deepcopy(raw)
    cfg.pop("manual_flag", None)  # fixed server-side path, never configurable

    cfg["poll_interval"] = _v_num(cfg.get("poll_interval", 1.0), "poll_interval", 0.1, 60.0)
    cfg["fps"] = _v_num(cfg.get("fps", 10), "fps", 1, 60, integer=True)
    cfg["heat_stops"] = _v_points(cfg.get("heat_stops"), "heat_stops", -50, 200, 0, 255, integer=False)

    w = _v_section(cfg, "web")
    if not isinstance(w.get("host"), str) or not w["host"].strip() or len(w["host"]) > 255:
        raise ValueError("web.host invalido")
    w["port"] = _v_num(w.get("port", 8090), "web.port", 1, 65535, integer=True)

    o = _v_section(cfg, "openrgb")
    if not isinstance(o.get("host"), str) or not o["host"].strip() or len(o["host"]) > 255:
        raise ValueError("openrgb.host invalido")
    o["port"] = _v_num(o.get("port", 6742), "openrgb.port", 1, 65535, integer=True)
    o["device_index"] = _v_num(o.get("device_index", 2), "openrgb.device_index", 0, 255, integer=True)
    sizes = o.get("zone_sizes")
    if not isinstance(sizes, list) or len(sizes) != 4:
        raise ValueError("openrgb.zone_sizes debe ser la lista de 4 tamanos")
    sizes = [_v_num(x, "openrgb.zone_sizes", 0, 500, integer=True) for x in sizes]
    o["zone_sizes"] = sizes

    e = _v_section(cfg, "effects")
    if e.get("strip_idle") not in STRIP_EFFECTS or e.get("strip_active") not in STRIP_EFFECTS:
        raise ValueError("efecto de tira invalido")
    if e.get("rings_idle") not in RING_EFFECTS or e.get("rings_active") not in RING_EFFECTS:
        raise ValueError("efecto de anillos invalido")
    e["breathe_period_s"] = _v_num(e.get("breathe_period_s", 4.0), "effects.breathe_period_s", 0.2, 120)
    e["rainbow_speed"] = _v_num(e.get("rainbow_speed", 0.35), "effects.rainbow_speed", 0.001, 10)
    e["wave_speed"] = _v_num(e.get("wave_speed", 2.0), "effects.wave_speed", 0.0, 50)

    g = _v_section(cfg, "gpu_leds")
    g["enabled"] = _v_bool(g.get("enabled"), "gpu_leds.enabled")
    g["free_vram_mb"] = _v_num(g.get("free_vram_mb", 1024), "gpu_leds.free_vram_mb", 0, 500000)
    g["active_util_pct"] = _v_num(g.get("active_util_pct", 10), "gpu_leds.active_util_pct", 0, 100)
    g["active_util_exit_pct"] = _v_num(g.get("active_util_exit_pct", 5),
                                       "gpu_leds.active_util_exit_pct", 0, 100)
    if g["active_util_exit_pct"] > g["active_util_pct"]:
        raise ValueError("gpu_leds.active_util_exit_pct no puede superar active_util_pct")
    g["active_power_w"] = _v_num(g.get("active_power_w", 150), "gpu_leds.active_power_w", 0, 5000)
    g["active_confirm_s"] = _v_num(g.get("active_confirm_s", 2.0), "gpu_leds.active_confirm_s", 0, 60)
    g["hold_active_s"] = _v_num(g.get("hold_active_s", 5), "gpu_leds.hold_active_s", 0, 3600)
    g["free_color"] = _v_color(g.get("free_color"), "gpu_leds.free_color")
    g["loaded_color"] = _v_color(g.get("loaded_color"), "gpu_leds.loaded_color")
    g["active_brightness"] = _v_num(g.get("active_brightness", 1.0), "gpu_leds.active_brightness", 0, 1)

    r = _v_section(cfg, "rings")
    r["leds"] = _v_num(r.get("leds", 0), "rings.leds", 1, 500, integer=True)
    r["brightness_idle"] = _v_num(r.get("brightness_idle", 0.22), "rings.brightness_idle", 0, 1)
    r["brightness_active"] = _v_num(r.get("brightness_active", 0.9), "rings.brightness_active", 0, 1)
    if r["leds"] != sizes[3]:
        raise ValueError("rings.leds debe igualar openrgb.zone_sizes[3]")

    s = _v_section(cfg, "strip")
    s["leds"] = _v_num(s.get("leds", 0), "strip.leds", 1, 500, integer=True)
    if s["leds"] != sizes[2]:
        raise ValueError("strip.leds debe igualar openrgb.zone_sizes[2]")
    segs = s.get("u_segments")
    if not isinstance(segs, list) or len(segs) != 3:
        raise ValueError("strip.u_segments debe ser [izq, frente, der]")
    segs = [_v_num(x, "strip.u_segments", 0, 500, integer=True) for x in segs]
    if sum(segs) != s["leds"]:
        raise ValueError("strip.u_segments debe sumar strip.leds")
    s["u_segments"] = segs
    s["idle_brightness"] = _v_num(s.get("idle_brightness", 0.15), "strip.idle_brightness", 0, 1)
    s["brightness_active"] = _v_num(s.get("brightness_active", 1.0), "strip.brightness_active", 0, 1)
    s["sweep_speed_leds_s"] = _v_num(s.get("sweep_speed_leds_s", 35), "strip.sweep_speed_leds_s", 0.1, 500)
    s["trail_len"] = _v_num(s.get("trail_len", 22), "strip.trail_len", 1, 200, integer=True)

    f = _v_section(cfg, "fans")
    f["enabled"] = _v_bool(f.get("enabled"), "fans.enabled")
    f["case_pwm"] = _v_num(f.get("case_pwm", 6), "fans.case_pwm", 1, 7, integer=True)
    f["cpu_pwm"] = _v_num(f.get("cpu_pwm", 2), "fans.cpu_pwm", 1, 7, integer=True)
    if f["case_pwm"] == f["cpu_pwm"]:
        raise ValueError("fans.case_pwm y fans.cpu_pwm no pueden ser iguales")
    f["curve"] = _v_points(f.get("curve"), "fans.curve", -20, 150, 0, 255, integer=True)
    f["pwm_deadband"] = _v_num(f.get("pwm_deadband", 4), "fans.pwm_deadband", 0, 255, integer=True)
    f["smooth_fall_c_per_s"] = _v_num(f.get("smooth_fall_c_per_s", 1.5), "fans.smooth_fall_c_per_s", 0.01, 100)
    cb = _v_section(f, "cpu_boost")
    cb["enabled"] = _v_bool(cb.get("enabled"), "fans.cpu_boost.enabled")
    cb["gpu_temp_c"] = _v_num(cb.get("gpu_temp_c", 60), "fans.cpu_boost.gpu_temp_c", -20, 150)

    json.dumps(cfg, allow_nan=False)  # final guard: no NaN/Inf anywhere
    return cfg


def save_config_file(path, cfg):
    d = os.path.dirname(os.path.abspath(path)) or "."
    fd, tmp = tempfile.mkstemp(prefix=".config-", suffix=".tmp", dir=d)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(cfg, f, indent=2, allow_nan=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ------------------------------------------------------------------ colors ---
def hex_to_rgb(h):
    h = str(h).lstrip("#")
    if len(h) != 6:
        raise ValueError("color hex invalido: %r" % h)
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def scale(rgb, factor):
    return tuple(max(0, min(255, int(round(c * factor)))) for c in rgb)


def rgb_to_hex(rgb):
    return "%02X%02X%02X" % tuple(max(0, min(255, int(c))) for c in rgb)


def blend(a, b, t):
    t = max(0.0, min(1.0, t))
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


def hsv_color(h, s=1.0, v=1.0):
    r, g, b = colorsys.hsv_to_rgb(h % 1.0, max(0.0, min(1.0, s)), max(0.0, min(1.0, v)))
    return (int(r * 255), int(g * 255), int(b * 255))


def temp_color(temp, stops):
    """stops: list of [temp, 'RRGGBB'] sorted ascending."""
    if temp <= stops[0][0]:
        return hex_to_rgb(stops[0][1])
    for (t0, c0), (t1, c1) in zip(stops, stops[1:]):
        if temp <= t1:
            f = (temp - t0) / (t1 - t0) if t1 > t0 else 0.0
            return blend(hex_to_rgb(c0), hex_to_rgb(c1), f)
    return hex_to_rgb(stops[-1][1])


# ------------------------------------------------------------------ sensors --
def find_hwmon(name):
    for p in glob.glob("/sys/class/hwmon/hwmon*"):
        try:
            if Path(p, "name").read_text().strip() == name:
                return p
        except OSError:
            continue
    return None


def read_temp(path):
    try:
        return int(Path(path).read_text().strip()) / 1000.0
    except (OSError, ValueError):
        return None


def read_int(path):
    try:
        return int(Path(path).read_text().strip())
    except (OSError, ValueError):
        return None


def write_sysfs(path, value):
    try:
        Path(path).write_text(str(value) + "\n")
        return True
    except OSError as e:
        LOG.warning("no pude escribir %s=%s: %s", path, value, e)
        return False


def downsample_history(hist, limit=HISTORY_POINTS):
    if len(hist) <= limit:
        return list(hist)
    step = len(hist) / float(limit)
    out = [hist[min(len(hist) - 1, int(i * step))] for i in range(limit)]
    out[-1] = hist[-1]
    return out


def write_heartbeat():
    try:
        os.makedirs(os.path.dirname(HEARTBEAT_FILE), exist_ok=True)
        with open(HEARTBEAT_FILE, "w") as f:
            f.write("%.3f\n" % time.time())
    except OSError:
        pass


def _parse_nvidia_field(v, integer=False):
    s = str(v).strip().strip('"').strip()
    if not s or s.upper() in ("[N/A]", "N/A"):
        return None
    if "," in s and "." not in s:
        s = s.replace(",", ".")
    try:
        x = float(s)
    except ValueError:
        return None
    if not math.isfinite(x):
        return None
    if integer:
        return int(x) if int(x) == x else None
    return x


def read_gpus():
    """Return list of GPU dicts, or None if nvidia-smi failed / gave no usable rows."""
    try:
        env = dict(os.environ, LC_ALL="C", LC_NUMERIC="C")
        out = subprocess.check_output(
            ["nvidia-smi",
             "--query-gpu=index,memory.used,power.draw,utilization.gpu,temperature.gpu",
             "--format=csv,noheader,nounits"],
            stderr=subprocess.DEVNULL, text=True, timeout=2, env=env)
    except (subprocess.SubprocessError, OSError):
        return None
    try:
        rows = list(csv.reader(out.splitlines(), delimiter=",", skipinitialspace=True))
    except csv.Error:
        return None
    gpus = []
    for row in rows:
        if len(row) != 5:
            continue
        idx = _parse_nvidia_field(row[0], integer=True)
        if idx is None:
            continue
        vram = _parse_nvidia_field(row[1])
        power = _parse_nvidia_field(row[2])
        util = _parse_nvidia_field(row[3])
        temp = _parse_nvidia_field(row[4])
        gpus.append({
            "index": idx,
            "vram_mb": vram if vram is not None else 0.0,
            "power_w": power if power is not None else 0.0,
            "util": util if util is not None else 0.0,
            "temp": temp,
        })
    return gpus if gpus else None


def curve_pwm(temp, curve):
    pts = sorted((float(p[0]), int(p[1])) for p in curve)
    if temp <= pts[0][0]:
        return pts[0][1]
    for (t0, p0), (t1, p1) in zip(pts, pts[1:]):
        if temp <= t1:
            f = (temp - t0) / (t1 - t0) if t1 > t0 else 0.0
            return int(round(p0 + (p1 - p0) * f))
    return pts[-1][1]


# ------------------------------------------------------------- OpenRGB SDK ---
class OpenRGBClient:
    def __init__(self, host, port, name="n174u-reactive"):
        self.host, self.port, self.name = host, port, name
        self.sock = None
        self.ids = []
        self.version = 6
        self.rx_buf = bytearray()
        self.acks_ok = 0
        self.acks_err = 0
        self.last_ack_status = None
        self.last_ack_pkt = None
        self.last_ack_ts = 0.0

    @staticmethod
    def _header(dev, pid, data=b""):
        return struct.pack("<4sIII", b"ORGB", dev, pid, len(data)) + data

    @staticmethod
    def _recv_exact(sock, n):
        buf = b""
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("socket cerrado")
            buf += chunk
        return buf

    def _read_packet(self, sock):
        hdr = self._recv_exact(sock, 16)
        tag, dev, pid, size = struct.unpack("<4sIII", hdr)
        if tag != b"ORGB":
            raise ConnectionError("magic invalido: %r" % tag)
        data = self._recv_exact(sock, size) if size else b""
        return dev, pid, data

    def _wait_for(self, sock, want, timeout=5.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            dev, pid, data = self._read_packet(sock)
            if pid == want:
                return data
        raise TimeoutError("sin respuesta packet %s" % want)

    def connect(self):
        self.close()
        s = socket.create_connection((self.host, self.port), timeout=5)
        try:
            s.sendall(self._header(0, 40, struct.pack("<I", 6)))
            data = self._wait_for(s, 40)
            self.version = min(6, struct.unpack("<I", data)[0])
            name = self.name.encode() + b"\0"
            s.sendall(self._header(0, 50, name))
            s.sendall(self._header(0, 0))
            data = self._wait_for(s, 0)
            count = struct.unpack("<I", data[:4])[0]
            if self.version >= 6:
                self.ids = list(struct.unpack("<" + "I" * count, data[4:4 + 4 * count]))
            else:
                self.ids = list(range(count))
        except Exception:
            s.close()
            raise
        s.settimeout(1.0)
        self.sock = s
        self.rx_buf = bytearray()
        LOG.info("OpenRGB SDK conectado, devices=%s", self.ids)
        return self.ids

    def close(self):
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None
        self.rx_buf = bytearray()

    def _parse_packets(self):
        while len(self.rx_buf) >= 16:
            tag, dev, pid, size = struct.unpack("<4sIII", self.rx_buf[:16])
            if tag != b"ORGB":
                self.rx_buf.clear()
                raise ConnectionError("magic invalido en stream")
            if len(self.rx_buf) < 16 + size:
                break
            payload = bytes(self.rx_buf[16:16 + size])
            del self.rx_buf[:16 + size]
            if pid == 10 and size >= 8:  # NET_PACKET_ID_ACK (protocol >= 6)
                acked, status = struct.unpack("<II", payload[:8])
                self.last_ack_pkt = acked
                self.last_ack_status = status
                self.last_ack_ts = time.monotonic()
                if status == 0:
                    self.acks_ok += 1
                else:
                    self.acks_err += 1
                    LOG.warning("OpenRGB ACK con error: pkt=%s status=%s", acked, status)

    def drain(self):
        """Read async server packets (ACKs, notifications) without blocking."""
        if self.sock is None:
            return
        while True:
            r, _, _ = select.select([self.sock], [], [], 0)
            if not r:
                break
            try:
                data = self.sock.recv(4096)
            except (BlockingIOError, InterruptedError):
                break
            if not data:
                raise ConnectionError("socket cerrado")
            self.rx_buf.extend(data)
        self._parse_packets()

    def send_leds(self, dev_id, colors):
        if self.sock is None:
            raise ConnectionError("socket cerrado")
        n = len(colors)
        body = struct.pack("<H", n) + b"".join(
            struct.pack("<BBBx", r & 255, g & 255, b & 255) for r, g, b in colors)
        payload = struct.pack("<I", len(body) + 4) + body
        self.sock.sendall(self._header(dev_id, 1050, payload))

    def set_custom_mode(self, dev_id):
        """NET_PACKET_ID_RGBCONTROLLER_SETCUSTOMMODE: server picks Direct/Custom/Static(per-LED)."""
        if self.sock is None:
            raise ConnectionError("socket cerrado")
        self.sock.sendall(self._header(dev_id, 1100))


# ------------------------------------------------------------ GPU LED worker -
class GpuLedWorker(threading.Thread):
    """Runs openrgb CLI against the SDK server so GPU I2C writes never block the animation."""

    def __init__(self, host, port, on_result=None):
        super().__init__(daemon=True)
        self.host, self.port = host, port
        self.on_result = on_result
        self.cond = threading.Condition()
        self.pending = []

    def update_endpoint(self, host, port):
        with self.cond:
            self.host, self.port = host, port
            self.cond.notify()

    def clear_pending(self):
        with self.cond:
            self.pending = []

    def set_color(self, idx, hexcolor):
        with self.cond:
            self.pending = [(i, c) for i, c in self.pending if i != idx]
            self.pending.append((idx, hexcolor))
            self.cond.notify()

    def run(self):
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        while True:
            with self.cond:
                while not self.pending:
                    self.cond.wait()
                idx, color = self.pending.pop(0)
                host, port = self.host, self.port
            cmd = ["/usr/local/bin/openrgb", "--client", "%s:%d" % (host, port),
                   "-d", str(idx), "-m", "Static", "-c", color]
            ok = False
            for attempt in (1, 2):
                try:
                    p = subprocess.run(cmd, env=env, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, timeout=15)
                    if p.returncode == 0:
                        ok = True
                        break
                    LOG.warning("GPU LED idx=%s color=%s rc=%s (intento %s)",
                                idx, color, p.returncode, attempt)
                except Exception as e:
                    LOG.warning("GPU LED idx=%s color=%s fallo: %s (intento %s)",
                                idx, color, e, attempt)
                time.sleep(0.25)
            if not ok and self.on_result:
                self.on_result(idx, color, False)


# ------------------------------------------------------------------- daemon --
class Reactive:
    def __init__(self, cfg, cfg_path="/opt/n174u-reactive/config.json"):
        self.cfg = cfg
        self.cfg_path = cfg_path
        self.profiles_dir = os.path.join(os.path.dirname(os.path.abspath(cfg_path)), "profiles")
        self.schedules_path = os.path.join(os.path.dirname(os.path.abspath(cfg_path)), "schedules.json")
        self.token_path = os.path.join(os.path.dirname(os.path.abspath(cfg_path)), "web.token")
        self.sched_base_path = "/run/n174u-reactive/sched_base.json"
        self.sched_active = None
        self.sched_failed = None
        self.sched_base_config = None
        self.cfg_lock = threading.RLock()
        self.reconnect_requested = False
        self.running = True
        self.started_at = time.monotonic()
        self.anim_origin = time.monotonic()
        self.nct = find_hwmon("nct6799")
        self.k10 = find_hwmon("k10temp")
        self.orclient = OpenRGBClient(cfg["openrgb"]["host"], cfg["openrgb"]["port"])
        self.gpu_worker = GpuLedWorker(cfg["openrgb"]["host"], cfg["openrgb"]["port"],
                                       on_result=self._gpu_led_result)
        self.gpu_worker.start()
        self.last_connected = 0.0
        self.or_connected = False
        self.or_dev_id = None

        self.gpus = []
        self.cpu_temp = None
        self.last_busy = {}
        self.gpu_state = {}
        self.gpu_active = {}
        self.busy_since = {}
        self.gpu_fresh_ts = 0.0
        self.gpu_led_last = {}

        self.case_applied = None
        self.case_smooth = None
        self.case_chan = None
        self.cpu_chan = None
        self.cpu_boost_on = False
        self.last_fan_t = time.monotonic()

        self.glow = 0.0
        self.prev_t = time.monotonic()
        self.last_sent_colors = None
        self.last_requires_restart = []
        self.phase_breathe = 0.0
        self.phase_rainbow = 0.0
        self.phase_wave = 0.0
        self.phase_move = 0.0
        self.history = []
        self.events = []
        self.manual_flag = MANUAL_FLAG
        self.manual = os.path.exists(self.manual_flag)
        strip_leds = int(cfg.get("strip", {}).get("leds", 46))
        ring_leds = int(cfg.get("rings", {}).get("leds", 16))
        self.preview_strip = ["000000"] * max(1, strip_leds)
        self.preview_rings = ["000000"] * max(1, ring_leds)
        self.last_frame_ts = 0.0

    def auth_token(self):
        try:
            with open(self.token_path) as f:
                tok = f.read().strip()
            return tok or None
        except OSError:
            return None

    def _gpu_led_result(self, idx, color, ok):
        if not ok and self.gpu_led_last.get(idx) == color:
            self.gpu_led_last.pop(idx, None)  # retry from the loop next poll

    def _add_event(self, text):
        prev = getattr(self, "events", [])
        self.events = (list(prev) + [{"t": round(time.time(), 1), "text": str(text)}])[-EVENTS_MAX:]

    # --- config -------------------------------------------------------------
    def get_config(self):
        with self.cfg_lock:
            return json.loads(json.dumps(self.cfg))

    @staticmethod
    def _profile_name(name):
        if not isinstance(name, str):
            raise ValueError("nombre de perfil invalido")
        name = name.strip()
        if (not 1 <= len(name) <= 40 or not name[0].isalnum()
                or not all(ch.isalnum() or ch in " _-" for ch in name)):
            raise ValueError("nombre de perfil invalido (letras, numeros, espacio, - o _)")
        return name

    def list_profiles(self):
        try:
            names = []
            for fn in os.listdir(self.profiles_dir):
                if not fn.endswith(".json"):
                    continue
                try:
                    names.append(self._profile_name(fn[:-5]))
                except ValueError:
                    continue
            return sorted(names, key=str.lower)
        except OSError:
            return []

    def save_profile(self, name, cfg_dict):
        try:
            name = self._profile_name(name)
            validated = validate_config(cfg_dict)
        except ValueError as e:
            return False, str(e)
        try:
            os.makedirs(self.profiles_dir, exist_ok=True)
            save_config_file(os.path.join(self.profiles_dir, name + ".json"), validated)
        except OSError as e:
            return False, "no pude guardar perfil: %s" % e
        LOG.info("perfil guardado: %s", name)
        return True, None

    def load_profile(self, name):
        try:
            name = self._profile_name(name)
        except ValueError as e:
            return False, str(e)
        path = os.path.join(self.profiles_dir, name + ".json")
        try:
            with open(path) as f:
                raw = json.load(f)
        except FileNotFoundError:
            return False, "perfil no existe: %s" % name
        except (OSError, ValueError) as e:
            return False, "no pude leer perfil: %s" % e
        ok, err = self.update_config(raw)
        if ok:
            LOG.info("perfil aplicado: %s", name)
        return ok, err

    def delete_profile(self, name):
        try:
            name = self._profile_name(name)
        except ValueError as e:
            return False, str(e)
        path = os.path.join(self.profiles_dir, name + ".json")
        try:
            os.unlink(path)
        except FileNotFoundError:
            return False, "perfil no existe: %s" % name
        except OSError as e:
            return False, "no pude borrar perfil: %s" % e
        LOG.info("perfil borrado: %s", name)
        return True, None

    @staticmethod
    def _validate_schedule_entry(raw, profiles_available):
        if not isinstance(raw, dict):
            raise ValueError("regla debe ser objeto")
        name = Reactive._profile_name(raw.get("name"))
        prof = raw.get("profile")
        if not isinstance(prof, str) or prof not in profiles_available:
            raise ValueError("perfil de regla invalido: %r" % (prof,))

        def hhmm(v, field):
            if (not isinstance(v, str) or len(v) != 5 or v[2] != ":"
                    or not v[:2].isdigit() or not v[3:].isdigit()):
                raise ValueError("%s debe ser HH:MM" % field)
            h, m = int(v[:2]), int(v[3:])
            if not (0 <= h <= 23 and 0 <= m <= 59):
                raise ValueError("%s fuera de rango" % field)
            return "%02d:%02d" % (h, m)

        start = hhmm(raw.get("start"), "start")
        end = hhmm(raw.get("end"), "end")
        if start == end:
            raise ValueError("start y end no pueden ser iguales")
        days = raw.get("days", [0, 1, 2, 3, 4, 5, 6])
        if not isinstance(days, list) or not days:
            raise ValueError("days debe ser una lista no vacia")
        nd = []
        for d in days:
            if isinstance(d, bool) or not isinstance(d, int) or not 0 <= d <= 6:
                raise ValueError("days debe contener enteros 0..6")
            if d not in nd:
                nd.append(d)
        enabled = raw.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ValueError("enabled debe ser booleano")
        return {"name": name, "profile": prof, "start": start, "end": end,
                "days": sorted(nd), "enabled": enabled}

    def get_schedules(self):
        try:
            with open(self.schedules_path) as f:
                data = json.load(f)
            if isinstance(data, list):
                return data
        except (OSError, ValueError):
            pass
        return []

    def save_schedules(self, raw_list):
        if not isinstance(raw_list, list):
            return False, "schedules debe ser lista"
        if len(raw_list) > 50:
            return False, "demasiadas reglas (max 50)"
        profs = set(self.list_profiles())
        out = []
        seen = set()
        try:
            for raw in raw_list:
                rule = self._validate_schedule_entry(raw, profs)
                if rule["name"] in seen:
                    raise ValueError("regla duplicada: %s" % rule["name"])
                seen.add(rule["name"])
                out.append(rule)
        except ValueError as e:
            return False, str(e)
        try:
            save_config_file(self.schedules_path, out)
        except OSError as e:
            return False, "no pude guardar schedules: %s" % e
        self.sched_active = None
        LOG.info("schedules guardados: %d reglas", len(out))
        return True, None

    @staticmethod
    def _schedule_active_at(rule, localtime):
        t = localtime.tm_hour * 60 + localtime.tm_min
        sh, sm = map(int, rule["start"].split(":"))
        eh, em = map(int, rule["end"].split(":"))
        s, e = sh * 60 + sm, eh * 60 + em
        days = set(rule.get("days") or [0, 1, 2, 3, 4, 5, 6])
        wd = localtime.tm_wday
        if s < e:
            return wd in days and s <= t < e
        if t >= s:
            return wd in days
        if t < e:
            return ((wd - 1) % 7) in days
        return False

    def _sched_base_save(self, cfg):
        self.sched_base_config = cfg
        try:
            os.makedirs(os.path.dirname(self.sched_base_path), exist_ok=True)
            save_config_file(self.sched_base_path, cfg)
        except OSError as e:
            LOG.warning("no pude guardar base de schedule: %s", e)

    def _sched_base_get(self):
        if self.sched_base_config is not None:
            return self.sched_base_config
        try:
            with open(self.sched_base_path) as f:
                raw = json.load(f)
            base = validate_config(raw)
            self.sched_base_config = base
            return base
        except (OSError, ValueError):
            return None

    def _sched_base_clear(self):
        self.sched_base_config = None
        try:
            os.unlink(self.sched_base_path)
        except OSError:
            pass

    def check_scheduler(self, now=None):
        now = time.time() if now is None else now
        lt = time.localtime(now)
        chosen = None
        for rule in self.get_schedules():
            if (isinstance(rule, dict) and rule.get("enabled", True)
                    and self._schedule_active_at(rule, lt)):
                chosen = rule
                break
        base_exists = (self.sched_base_config is not None
                       or os.path.isfile(self.sched_base_path))
        if chosen is None:
            if self.sched_active is not None or base_exists:
                base = self._sched_base_get()
                if base is not None:
                    ok, err = self.update_config(base, from_scheduler=True)
                    if ok:
                        LOG.info("schedule: fin de regla %s -> config base restaurada",
                                 self.sched_active or "")
                        self._add_event("Horario: vuelve config base")
                    else:
                        LOG.warning("schedule: no pude restaurar config base: %s", err)
                        return
                self._sched_base_clear()
                self.sched_active = None
                self.sched_failed = None
            return
        if self.sched_active == chosen.get("name"):
            return
        if not base_exists:
            self._sched_base_save(self.get_config())
        prof = chosen.get("profile")
        path = os.path.join(self.profiles_dir, "%s.json" % prof)
        try:
            with open(path) as f:
                raw = json.load(f)
            prof_cfg = validate_config(raw)
        except FileNotFoundError:
            if self.sched_failed != chosen.get("name"):
                LOG.warning("schedule: perfil no existe: %s", prof)
                self.sched_failed = chosen.get("name")
            return
        except (OSError, ValueError) as e:
            if self.sched_failed != chosen.get("name"):
                LOG.warning("schedule: perfil %s invalido: %s", prof, e)
                self.sched_failed = chosen.get("name")
            return
        ok, err = self.update_config(prof_cfg, from_scheduler=True)
        if ok:
            self.sched_active = chosen.get("name")
            self.sched_failed = None
            LOG.info("schedule: aplico perfil %s (regla %s)", prof, chosen.get("name"))
            self._add_event("Horario %s: perfil %s" % (chosen.get("name"), prof))
        elif self.sched_failed != chosen.get("name"):
            LOG.warning("schedule: no pude aplicar perfil %s: %s", prof, err)
            self.sched_failed = chosen.get("name")

    def update_config(self, new, from_scheduler=False):
        try:
            cfg = validate_config(new)
        except ValueError as e:
            return False, str(e)

        with self.cfg_lock:
            old = self.cfg
            try:
                save_config_file(self.cfg_path, cfg)
            except OSError as e:
                return False, "no pude guardar %s: %s" % (self.cfg_path, e)
            self.cfg = cfg

        if (not from_scheduler and getattr(self, "sched_active", None) is not None
                and getattr(self, "sched_base_config", None) is not None):
            # manual change while a scheduled profile is active becomes the new base
            self._sched_base_save(cfg)

        old_or = old.get("openrgb", {})
        new_or = cfg.get("openrgb", {})
        if ((old_or.get("host"), old_or.get("port"), old_or.get("device_index"))
                != (new_or.get("host"), new_or.get("port"), new_or.get("device_index"))):
            # The socket is owned by the loop thread: only flag a reconnect here.
            self.reconnect_requested = True
            self.gpu_worker.update_endpoint(new_or["host"], int(new_or["port"]))
            LOG.info("OpenRGB endpoint cambio: reconexion pedida al loop")
        restart = []
        if old.get("web") != cfg.get("web"):
            restart.append("web (host/port) requiere reiniciar el daemon")
        if old_or.get("zone_sizes") != new_or.get("zone_sizes"):
            restart.append("zone_sizes: redimensionar zonas en OpenRGB (-sz) y reiniciar el server")
        self.last_requires_restart = restart
        return True, None

    # --- OpenRGB connection -------------------------------------------------
    def _ensure_or(self, now):
        orcfg = self.cfg["openrgb"]
        host, port = orcfg["host"], int(orcfg["port"])
        if self.reconnect_requested:
            with self.cfg_lock:
                self.reconnect_requested = False
            self.orclient.close()
            self.or_connected = False
            self.last_connected = 0.0
            self.last_sent_colors = None
        if self.or_connected:
            if (self.orclient.host, self.orclient.port) != (host, port):
                self.orclient.close()
                self.or_connected = False
                self.last_connected = 0.0
                self.last_sent_colors = None
            else:
                return
        if now - self.last_connected < 2.0:
            return
        self.last_connected = now
        self.orclient.host, self.orclient.port = host, port
        try:
            ids = self.orclient.connect()
            dev_index = int(orcfg.get("device_index", 2))
            if dev_index >= len(ids):
                raise RuntimeError("device index %s fuera de rango (%s)" % (dev_index, ids))
            self.or_dev_id = ids[dev_index]
            # UpdateLEDs only works if the controller is in Direct/Custom mode; another
            # client may have left it in Static/effect mode (e.g. OpenRGB GUI/CLI).
            self.orclient.set_custom_mode(self.or_dev_id)
            self.or_connected = True
            self.last_sent_colors = None
            self.gpu_led_last.clear()  # force resend GPU states after reconnect
            LOG.info("OpenRGB device_id asus=%s (modo Direct reafirmado)", self.or_dev_id)
        except Exception as e:
            self.orclient.close()
            self.or_connected = False
            LOG.warning("OpenRGB SDK no disponible: %s", e)

    # --- fans ---------------------------------------------------------------
    def _fan_write(self, num, enable, pwm=None):
        base = os.path.join(self.nct, "pwm%d" % num)
        if not os.path.exists(base):
            LOG.warning("canal pwm%s no existe en %s", num, self.nct)
            return False
        if not write_sysfs(base + "_enable", enable):
            return False
        if pwm is not None and enable == 1:
            if not write_sysfs(base, pwm):
                # never leave a channel manual with a stale duty
                write_sysfs(base + "_enable", 5)
                return False
        return True

    def _release_channel(self, num):
        if num is None or not self.nct:
            return True
        return write_sysfs(os.path.join(self.nct, "pwm%d_enable" % num), 5)

    def restore_fans(self):
        if not self.nct:
            return
        for ch in (self.case_chan, self.cpu_chan):
            if ch is not None:
                self._release_channel(ch)
        self.case_chan = None
        self.cpu_chan = None
        self.case_applied = None
        self.case_smooth = None
        self.cpu_boost_on = False

    def update_fans(self, now):
        fcfg = self.cfg["fans"]
        case_num = int(fcfg.get("case_pwm", 6))
        cpu_num = int(fcfg.get("cpu_pwm", 2))

        if not fcfg.get("enabled", True):
            if self.case_chan is not None or self.cpu_chan is not None:
                self.restore_fans()
            return
        if not self.nct:
            return

        # hot config channel changes: release the old channel before using the new one
        if self.case_chan is not None and self.case_chan != case_num:
            self._release_channel(self.case_chan)
            self.case_chan = None
            self.case_applied = None
            self.case_smooth = None
        if self.cpu_chan is not None and self.cpu_chan != cpu_num:
            self._release_channel(self.cpu_chan)
            self.cpu_chan = None
            self.cpu_boost_on = False

        temps = [g["temp"] for g in self.gpus if g.get("temp") is not None]
        if self.cpu_temp is not None:
            temps.append(self.cpu_temp)
        if not temps:
            # no temperature source at all: fail-safe, hand channels back to BIOS auto
            if self.case_chan is not None or self.cpu_chan is not None:
                LOG.warning("sin temperaturas disponibles: fans de vuelta a auto BIOS")
                self.restore_fans()
            return

        t_max = max(temps)
        dt = max(0.05, now - self.last_fan_t)
        self.last_fan_t = now

        if self.case_smooth is None or t_max >= self.case_smooth:
            self.case_smooth = t_max
        else:
            self.case_smooth = max(t_max, self.case_smooth
                                   - fcfg.get("smooth_fall_c_per_s", 1.5) * dt)

        target = curve_pwm(self.case_smooth, fcfg["curve"])
        need_apply = (self.case_chan != case_num or self.case_applied is None
                      or abs(target - self.case_applied) >= fcfg.get("pwm_deadband", 4))
        if need_apply:
            if self._fan_write(case_num, 1, target):
                self.case_chan = case_num
                self.case_applied = target
                LOG.info("fan caja pwm=%s (Tmax=%.1fC suave=%.1fC)", target, t_max, self.case_smooth)
            else:
                LOG.warning("no pude aplicar fan caja pwm=%s canal %s; reintento", target, case_num)

        boost_cfg = fcfg.get("cpu_boost", {})
        boost = False
        if boost_cfg.get("enabled", True):
            gpu_active = any(st == "active" for st in self.gpu_state.values())
            gpu_hot = any(g.get("temp") is not None
                          and g["temp"] >= boost_cfg.get("gpu_temp_c", 60.0) for g in self.gpus)
            boost = gpu_active or gpu_hot

        if boost:
            if not self.cpu_boost_on or self.cpu_chan != cpu_num:
                if self._fan_write(cpu_num, 1, 255):
                    self.cpu_chan = cpu_num
                    self.cpu_boost_on = True
                    LOG.info("CPU fan -> boost full (GPU activa/caliente)")
                else:
                    LOG.warning("no pude activar boost CPU fan canal %s; reintento", cpu_num)
        elif self.cpu_boost_on or self.cpu_chan is not None:
            if self._release_channel(self.cpu_chan if self.cpu_chan is not None else cpu_num):
                self.cpu_chan = None
                self.cpu_boost_on = False
                LOG.info("CPU fan -> auto BIOS")
            else:
                LOG.warning("no pude devolver CPU fan a auto; reintento")

    # --- lighting effects ---------------------------------------------------
    def _effect_strip(self, name, now, t_max, active, brightness, n):
        stops = self.cfg["heat_stops"]
        scfg = self.cfg.get("strip", {})
        heat = temp_color(t_max, stops)
        if name == "off":
            return [(0, 0, 0)] * n
        if name == "static":
            return [scale(heat, brightness)] * n
        if name == "breathe":
            f = 0.45 + 0.55 * (0.5 + 0.5 * math.sin(self.phase_breathe))
            return [scale(heat, brightness * f)] * n
        if name == "rainbow":
            return [scale(hsv_color(self.phase_rainbow + i / max(1, n)), brightness) for i in range(n)]
        if name == "wave":
            out = []
            for i in range(n):
                f = 0.25 + 0.75 * (0.5 + 0.5 * math.sin(
                    2 * math.pi * (i * 4.0 / max(1, n)) - self.phase_wave))
                out.append(scale(heat, brightness * f))
            return out
        if name in ("comet", "visor"):
            if name == "comet":
                trail = max(2, int(scfg.get("trail_len", 22)))
                move = self.phase_move
            else:
                trail = max(2, min(8, int(scfg.get("trail_len", 22))))
                move = self.phase_move * 1.5
            period = 2.0 * (n - 1)
            raw = (move % period) if period > 0 else 0.0
            head = raw if raw <= n - 1 else period - raw
            heads = [head]
            if name == "comet" and active:
                n_active = sum(1 for st in self.gpu_state.values() if st == "active")
                if n_active >= 2:
                    heads.append((n - 1) - head)
            out = [(0, 0, 0)] * n
            col = scale(heat, brightness)
            for hpos in heads:
                for i in range(n):
                    d = abs(i - hpos)
                    if d < trail:
                        f = (1.0 - d / trail) ** 1.8
                        c = scale(col, f)
                        if d < 1.5:
                            c = blend(c, (255, 255, 255), 0.25 * f)
                        out[i] = tuple(max(out[i][k], c[k]) for k in range(3))
            return out
        return [scale(heat, brightness)] * n

    def _effect_ring(self, name, now, t_max, brightness, n):
        stops = self.cfg["heat_stops"]
        scfg = self.cfg.get("strip", {})
        heat = temp_color(t_max, stops)
        if name == "off":
            return [(0, 0, 0)] * n
        if name == "static":
            return [scale(heat, brightness)] * n
        if name == "breathe":
            f = 0.45 + 0.55 * (0.5 + 0.5 * math.sin(self.phase_breathe))
            return [scale(heat, brightness * f)] * n
        if name == "rainbow":
            return [scale(hsv_color(self.phase_rainbow + i / max(1, n)), brightness) for i in range(n)]
        if name == "wave":
            out = []
            for i in range(n):
                f = 0.25 + 0.75 * (0.5 + 0.5 * math.sin(
                    2 * math.pi * (i * 2.0 / max(1, n)) - self.phase_wave))
                out.append(scale(heat, brightness * f))
            return out
        if name == "comet":
            trail = max(2, min(max(2, n // 2), int(scfg.get("trail_len", 22))))
            head = self.phase_move % n
            col = scale(heat, brightness)
            out = [(0, 0, 0)] * n
            for i in range(n):
                d = min((i - head) % n, (head - i) % n)
                if d < trail:
                    f = (1.0 - d / trail) ** 1.8
                    c = scale(col, f)
                    if d < 1.5:
                        c = blend(c, (255, 255, 255), 0.25 * f)
                    out[i] = c
            return out
        return [scale(heat, brightness)] * n

    def frame_colors(self, now, dt):
        cfg = self.cfg
        scfg = cfg.get("strip", {})
        rcfg = cfg.get("rings", {})
        sizes = cfg["openrgb"].get("zone_sizes") or [
            1, 0, int(scfg.get("leds", 46)), int(rcfg.get("leds", 16))]
        strip_n = int(scfg.get("leds", sizes[2]))
        rings_n = int(rcfg.get("leds", sizes[3]))
        temps = [g["temp"] for g in self.gpus if g.get("temp") is not None]
        if self.cpu_temp is not None:
            temps.append(self.cpu_temp)
        t_max = max(temps) if temps else 45.0
        any_active = any(st == "active" for st in self.gpu_state.values())

        tgt = 1.0 if any_active else 0.0
        step = dt / 0.8
        self.glow += max(-step, min(step, tgt - self.glow))

        ecfg = cfg.get("effects", {})
        period = max(0.5, float(ecfg.get("breathe_period_s", 4.0)))
        self.phase_breathe = (self.phase_breathe + dt * 2.0 * math.pi / period) % (2.0 * math.pi)
        self.phase_rainbow = (self.phase_rainbow + dt * float(ecfg.get("rainbow_speed", 0.35))) % 1.0
        self.phase_wave = (self.phase_wave + dt * float(ecfg.get("wave_speed", 2.0))) % (2.0 * math.pi)
        self.phase_move += dt * float(scfg.get("sweep_speed_leds_s", 35.0))

        ring_idle = self._effect_ring(ecfg.get("rings_idle", "breathe"), now, t_max,
                                      rcfg.get("brightness_idle", 0.22), rings_n)
        ring_active = self._effect_ring(ecfg.get("rings_active", "static"), now, t_max,
                                        rcfg.get("brightness_active", 0.9), rings_n)
        ring_colors = [blend(a, b, self.glow) for a, b in zip(ring_idle, ring_active)]

        strip_idle = self._effect_strip(ecfg.get("strip_idle", "breathe"), now, t_max, False,
                                        scfg.get("idle_brightness", 0.15), strip_n)
        strip_active = self._effect_strip(ecfg.get("strip_active", "comet"), now, t_max, True,
                                          scfg.get("brightness_active", 1.0), strip_n)
        strip = [blend(a, b, self.glow) for a, b in zip(strip_idle, strip_active)]

        self.preview_strip = [rgb_to_hex(c) for c in strip]
        self.preview_rings = [rgb_to_hex(c) for c in ring_colors]

        frame = ([(0, 0, 0)] * int(sizes[0])
                 + [(0, 0, 0)] * int(sizes[1])
                 + strip
                 + ring_colors)
        return frame, ring_colors

    def send_frame(self, colors, now):
        if not self.or_connected or self.or_dev_id is None:
            return
        try:
            self.orclient.drain()  # also consumes ACKs and updates sdk health
            if colors == self.last_sent_colors:
                self.last_frame_ts = now
                return
            self.orclient.send_leds(self.or_dev_id, colors)
            self.last_sent_colors = list(colors)
            self.last_frame_ts = now
        except (OSError, ConnectionError, AttributeError) as e:
            LOG.warning("OpenRGB envio fallo: %s", e)
            self.orclient.close()
            self.or_connected = False
            self.last_sent_colors = None

    # --- GPU LEDs -----------------------------------------------------------
    def update_gpu_leds(self, now):
        gcfg = self.cfg["gpu_leds"]
        if not gcfg.get("enabled", True):
            return
        for g in self.gpus:
            idx = g["index"]
            st = self.gpu_state.get(idx, "free")
            if st == "active":
                temp = g.get("temp")
                if temp is None:
                    temp = self.cpu_temp if self.cpu_temp is not None else 45.0
                c = scale(temp_color(temp, self.cfg["heat_stops"]), gcfg.get("active_brightness", 1.0))
                hexc = rgb_to_hex(c)
            elif st == "loaded":
                hexc = gcfg.get("loaded_color", "12374F")
            else:
                hexc = gcfg.get("free_color", "000000")
            if self.gpu_led_last.get(idx) != hexc:
                self.gpu_led_last[idx] = hexc
                LOG.info("GPU%s LED -> %s (%s)", idx, hexc, st)
                self.gpu_worker.set_color(idx, hexc)

    # --- sensors / state ----------------------------------------------------
    def poll_sensors(self, now):
        gcfg = self.cfg["gpu_leds"]
        gpus = read_gpus()
        if gpus:
            prev = {g["index"]: g for g in self.gpus}
            for g in gpus:
                if g.get("temp") is None and g["index"] in prev:
                    g["temp"] = prev[g["index"]].get("temp")
            self.gpus = gpus
            self.gpu_fresh_ts = now
        elif self.gpus and (now - self.gpu_fresh_ts) > GPU_STALE_S:
            LOG.warning("sensores GPU obsoletos %.1fs: limpio estados", now - self.gpu_fresh_ts)
            self.gpus = []
            self.gpu_state = {}
            self.gpu_active = {}
            self.last_busy = {}
            self.busy_since = {}

        if self.k10 is None:
            self.k10 = find_hwmon("k10temp")
        if self.k10:
            self.cpu_temp = read_temp(os.path.join(self.k10, "temp1_input"))
        if self.nct is None:
            self.nct = find_hwmon("nct6799")

        if not gpus:
            return

        idxs = {g["index"] for g in gpus}
        for key in ("gpu_state", "gpu_active", "last_busy", "busy_since"):
            d = getattr(self, key)
            if any(k not in idxs for k in d):
                setattr(self, key, {k: v for k, v in d.items() if k in idxs})

        new_state = dict(self.gpu_state)
        active_util = gcfg.get("active_util_pct", 10.0)
        exit_util = gcfg.get("active_util_exit_pct", 5.0)
        active_power = gcfg.get("active_power_w", 150.0)
        confirm_s = gcfg.get("active_confirm_s", 2.0)
        hold_s = gcfg.get("hold_active_s", 5.0)
        for g in gpus:
            idx = g["index"]
            util = g.get("util") or 0.0
            power = g.get("power_w") or 0.0
            entry_busy = (util >= active_util) or (power >= active_power)
            if entry_busy:
                self.busy_since.setdefault(idx, now)
            else:
                self.busy_since.pop(idx, None)

            was_active = bool(self.gpu_active.get(idx, False))
            if was_active:
                stay_busy = (util >= exit_util) or (power >= active_power)
                if stay_busy:
                    self.last_busy[idx] = now
                active = (now - self.last_busy.get(idx, -1e9)) <= hold_s
                if not active:
                    self.gpu_active[idx] = False
            else:
                if entry_busy and (now - self.busy_since[idx]) >= confirm_s:
                    self.gpu_active[idx] = True
                    self.last_busy[idx] = now
                    active = True
                else:
                    active = False

            if active:
                st = "active"
            elif g["vram_mb"] >= gcfg.get("free_vram_mb", 1024):
                st = "loaded"
            else:
                st = "free"
            old_st = self.gpu_state.get(idx)
            if old_st != st:
                LOG.info("GPU%s estado %s -> %s (vram=%.0fMB util=%.0f%% %.0fW %sC)",
                         idx, old_st, st, g["vram_mb"], util, power,
                         ("%.0f" % g["temp"]) if g.get("temp") is not None else "N/A")
                self._add_event("GPU%s %s → %s" % (idx, old_st or "?", st))
            new_state[idx] = st
        self.gpu_state = new_state

        by_idx = {g["index"]: g.get("temp") for g in gpus}
        sample = [round(time.time(), 1), by_idx.get(0), by_idx.get(1),
                  self.cpu_temp, getattr(self, "case_applied", None)]
        hist = getattr(self, "history", [])
        self.history = (list(hist) + [sample])[-HISTORY_MAX:]

    def get_state(self):
        cfg = self.cfg
        nct = self.nct
        gpus_snapshot = list(self.gpus)
        gpu_state = self.gpu_state
        gpu_led = dict(self.gpu_led_last)
        preview_strip = list(self.preview_strip)
        preview_rings = self.preview_rings
        history = downsample_history(list(getattr(self, "history", [])))
        events = list(getattr(self, "events", [])[-15:])
        def sysnum(name):
            return read_int(os.path.join(nct, name)) if nct else None
        case_num = cfg["fans"].get("case_pwm", 6)
        cpu_num = cfg["fans"].get("cpu_pwm", 2)
        gpus = []
        for g in gpus_snapshot:
            idx = g["index"]
            gpus.append({
                "index": idx,
                "state": gpu_state.get(idx, "unknown"),
                "led": gpu_led.get(idx, "000000"),
                "temp": g.get("temp"), "util": g["util"],
                "power_w": g["power_w"], "vram_mb": g["vram_mb"],
            })
        temps = [g["temp"] for g in gpus_snapshot if g.get("temp") is not None]
        if self.cpu_temp is not None:
            temps.append(self.cpu_temp)
        return {
            "ts": time.time(),
            "uptime_s": round(time.monotonic() - self.started_at, 1),
            "manual": os.path.exists(self.manual_flag),
            "gpus": gpus,
            "cpu_temp": self.cpu_temp,
            "systin": (sysnum("temp1_input") / 1000.0) if sysnum("temp1_input") is not None else None,
            "tmax": max(temps) if temps else None,
            "fans": {
                "case": {"num": case_num, "enable": sysnum("pwm%d_enable" % case_num),
                         "pwm": sysnum("pwm%d" % case_num), "rpm": sysnum("fan%d_input" % case_num)},
                "cpu": {"num": cpu_num, "enable": sysnum("pwm%d_enable" % cpu_num),
                        "pwm": sysnum("pwm%d" % cpu_num), "rpm": sysnum("fan%d_input" % cpu_num)},
                "enabled": cfg["fans"].get("enabled", True),
            },
            "lighting": {
                "glow": round(self.glow, 3),
                "strip": preview_strip,
                "rings": preview_rings,
                "or_connected": self.or_connected,
                "last_frame_age_s": round(time.monotonic() - self.last_frame_ts, 2) if self.last_frame_ts else None,
            },
            "sdk": {
                "acks_ok": self.orclient.acks_ok,
                "acks_err": self.orclient.acks_err,
                "last_ack_status": self.orclient.last_ack_status,
                "last_ack_pkt": self.orclient.last_ack_pkt,
                "last_ack_age_s": (round(time.monotonic() - self.orclient.last_ack_ts, 2)
                                   if self.orclient.last_ack_ts else None),
            },
            "sensors": {
                "gpu_age_s": round(time.monotonic() - self.gpu_fresh_ts, 1) if self.gpu_fresh_ts else None,
            },
            "scheduler": {
                "active": getattr(self, "sched_active", None),
            },
            "history": {
                "points": history,
                "max_points": HISTORY_POINTS,
                "interval_s": cfg.get("poll_interval", 1.0),
            },
            "events": events,
        }

    # --- main ---------------------------------------------------------------
    def run(self):
        cfg = self.cfg
        LOG.info("iniciando: poll=%.1fs fps=%s", cfg.get("poll_interval", 1.0), cfg.get("fps", 10))
        next_poll = 0.0
        next_frame = 0.0
        next_status = 0.0
        self.prev_t = time.monotonic()
        write_heartbeat()
        while self.running:
            now = time.monotonic()
            cfg = self.cfg  # hot-reloaded snapshot
            poll_s = max(0.1, float(cfg.get("poll_interval", 1.0)))
            frame_dt = 1.0 / max(1.0, float(cfg.get("fps", 10)))
            manual_now = os.path.exists(self.manual_flag)
            if manual_now != self.manual:
                self.manual = manual_now
                if self.manual:
                    LOG.info("modo manual ON: cierro SDK y pauso LEDs reactivos (fans siguen activos)")
                    self.orclient.close()
                    self.or_connected = False
                    self.or_dev_id = None
                    self.gpu_worker.clear_pending()
                    self.gpu_led_last.clear()
                else:
                    LOG.info("modo manual OFF: reanudo LEDs reactivos")
                    self.gpu_led_last.clear()
                    self.last_connected = 0.0
                    self.last_sent_colors = None
            if not self.manual:
                self._ensure_or(now)
            if now >= next_poll:
                next_poll = now + poll_s
                write_heartbeat()
                self.poll_sensors(now)
                self.check_scheduler()
                if not self.manual:
                    self.update_gpu_leds(now)
                self.update_fans(now)
                if now >= next_status:
                    next_status = now + 30.0
                    LOG.info("estado: gpus=%s cpu=%s pwm=%s",
                             {k: v for k, v in self.gpu_state.items()}, self.cpu_temp,
                             self.case_applied)
            if now >= next_frame:
                next_frame = now + frame_dt
                dt = max(0.0, min(0.5, now - self.prev_t))
                self.prev_t = now
                if not self.manual:
                    colors, _ = self.frame_colors(now, dt)
                    self.send_frame(colors, now)
            time.sleep(0.01)

    def shutdown(self):
        self.running = False
        self.restore_fans()
        self.orclient.close()


# -------------------------------------------------------------------- WebUI --
class ApiHandler(http.server.BaseHTTPRequestHandler):
    daemon = None
    web_dir = None

    def log_message(self, fmt, *args):
        pass

    SECURITY_HEADERS = (
        ("X-Content-Type-Options", "nosniff"),
        ("Referrer-Policy", "no-referrer"),
        ("Content-Security-Policy",
         "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
         "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'"),
    )

    def _send_json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in self.SECURITY_HEADERS:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, rel):
        if ".." in rel or rel.startswith("/"):
            self.send_error(403)
            return
        path = os.path.join(self.web_dir, rel)
        if not os.path.isfile(path):
            self.send_error(404)
            return
        ctype = {
            ".html": "text/html; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".svg": "image/svg+xml",
            ".png": "image/png",
            ".json": "application/json",
        }.get(os.path.splitext(path)[1], "application/octet-stream")
        with open(path, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in self.SECURITY_HEADERS:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _check_auth(self):
        token = self.daemon.auth_token() if hasattr(self.daemon, "auth_token") else None
        if not token:
            return True
        hdr = self.headers.get("Authorization") or ""
        ok = False
        if hdr.startswith("Bearer "):
            ok = hmac.compare_digest(hdr[7:].strip(), token)
        elif hdr.startswith("Basic "):
            try:
                raw = base64.b64decode(hdr[6:].strip()).decode("utf-8")
                _, _, pw = raw.partition(":")
                ok = hmac.compare_digest(pw, token)
            except Exception:
                ok = False
        if ok:
            return True
        body = json.dumps({"ok": False, "error": "no autorizado"}).encode()
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="n174u-reactive", charset="UTF-8"')
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in self.SECURITY_HEADERS:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)
        return False

    def do_GET(self):
        if not self._check_auth():
            return
        p = urllib.parse.urlparse(self.path).path
        if p == "/":
            self._send_file("index.html")
        elif p in ("/index.html", "/style.css", "/app.js", "/zotac-mask.png"):
            self._send_file(p.lstrip("/"))
        elif p == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
        elif p == "/api/state":
            self._send_json(self.daemon.get_state())
        elif p == "/api/config":
            self._send_json(self.daemon.get_config())
        elif p == "/api/profiles":
            self._send_json({"ok": True, "profiles": self.daemon.list_profiles()})
        elif p == "/api/schedules":
            self._send_json({"ok": True, "schedules": self.daemon.get_schedules(),
                             "active": getattr(self.daemon, "sched_active", None)})
        else:
            self.send_error(404)

    def _read_json_body(self):
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            self._send_json({"ok": False, "error": "Content-Type debe ser application/json"}, 415)
            return None
        origin = self.headers.get("Origin")
        if origin:
            if urllib.parse.urlparse(origin).netloc != (self.headers.get("Host") or ""):
                self._send_json({"ok": False, "error": "Origin no permitido"}, 403)
                return None
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
        except ValueError:
            self._send_json({"ok": False, "error": "Content-Length invalido"}, 400)
            return None
        if length <= 0:
            self._send_json({"ok": False, "error": "body requerido"}, 400)
            return None
        if length > MAX_BODY_BYTES:
            self._send_json({"ok": False, "error": "body demasiado grande"}, 413)
            return None
        raw = self.rfile.read(length)
        if len(raw) != length:
            self._send_json({"ok": False, "error": "body incompleto"}, 400)
            return None
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json({"ok": False, "error": "JSON invalido"}, 400)
            return None
        if not isinstance(body, dict):
            self._send_json({"ok": False, "error": "body debe ser un objeto JSON"}, 400)
            return None
        return body

    def do_POST(self):
        if not self._check_auth():
            return
        p = urllib.parse.urlparse(self.path).path
        routes = ("/api/config", "/api/manual", "/api/schedules",
                  "/api/profiles/save", "/api/profiles/load", "/api/profiles/delete")
        if p not in routes:
            self.send_error(404)
            return
        body = self._read_json_body()
        if body is None:
            return
        if p == "/api/config":
            ok, err = self.daemon.update_config(body)
            if ok:
                self._send_json({"ok": True,
                                 "requires_restart": getattr(self.daemon, "last_requires_restart", [])})
            else:
                self._send_json({"ok": False, "error": err}, 400)
        elif p.startswith("/api/profiles/"):
            action = p.rsplit("/", 1)[-1]
            if action == "save":
                if "config" not in body:
                    self._send_json({"ok": False, "error": "falta config"}, 400)
                    return
                ok, err = self.daemon.save_profile(body.get("name"), body.get("config"))
            elif action == "load":
                ok, err = self.daemon.load_profile(body.get("name"))
            else:
                ok, err = self.daemon.delete_profile(body.get("name"))
            if not ok:
                self._send_json({"ok": False, "error": err}, 400)
                return
            resp = {"ok": True}
            if action in ("save", "delete"):
                resp["profiles"] = self.daemon.list_profiles()
            elif action == "load":
                resp["requires_restart"] = getattr(self.daemon, "last_requires_restart", [])
            self._send_json(resp)
        elif p == "/api/schedules":
            if not isinstance(body.get("schedules"), list):
                self._send_json({"ok": False, "error": "schedules debe ser lista"}, 400)
                return
            ok, err = self.daemon.save_schedules(body["schedules"])
            if ok:
                self._send_json({"ok": True, "schedules": self.daemon.get_schedules(),
                                 "active": getattr(self.daemon, "sched_active", None)})
            else:
                self._send_json({"ok": False, "error": err}, 400)
        elif p == "/api/manual":
            if not isinstance(body.get("enabled"), bool):
                self._send_json({"ok": False, "error": "enabled debe ser booleano"}, 400)
                return
            enabled = body["enabled"]
            flag_path = self.daemon.manual_flag
            try:
                if enabled:
                    fd = os.open(flag_path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o644)
                    os.close(fd)
                else:
                    try:
                        os.unlink(flag_path)
                    except FileNotFoundError:
                        pass
            except OSError as e:
                self._send_json({"ok": False, "error": str(e)}, 500)
                return
            if hasattr(self.daemon, "_add_event"):
                self.daemon._add_event("Modo manual %s" % ("ON" if enabled else "OFF"))
            self._send_json({"ok": True, "manual": enabled})


def start_web(daemon, web_dir):
    wcfg = daemon.cfg.get("web", {})
    host = wcfg.get("host", "0.0.0.0")
    port = int(wcfg.get("port", 8090))
    handler = type("Handler", (ApiHandler,), {"daemon": daemon, "web_dir": web_dir})
    try:
        server = http.server.ThreadingHTTPServer((host, port), handler)
    except OSError as e:
        LOG.error("WebUI no pudo escuchar en %s:%s: %s", host, port, e)
        return None
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True, name="webui").start()
    LOG.info("WebUI en http://%s:%s (auth=%s)", host, port,
             "token" if daemon.auth_token() else "off")
    return server


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="/opt/n174u-reactive/config.json")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    with open(args.config) as f:
        raw_cfg = json.load(f)
    try:
        cfg = validate_config(raw_cfg)
    except ValueError as e:
        LOG.error("config invalida en %s: %s", args.config, e)
        return 1

    daemon = Reactive(cfg, cfg_path=args.config)
    web_dir = os.path.join(os.path.dirname(os.path.abspath(args.config)), "web")
    start_web(daemon, web_dir)

    def _stop(signum, frame):
        daemon.running = False

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    try:
        daemon.run()
    finally:
        daemon.shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
