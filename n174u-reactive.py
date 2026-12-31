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
import colorsys
import glob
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
import threading
import time
import urllib.parse
from pathlib import Path

LOG = logging.getLogger("reactive")

STRIP_EFFECTS = ("off", "static", "breathe", "rainbow", "wave", "comet", "visor")
RING_EFFECTS = ("off", "static", "breathe", "rainbow")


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


def read_gpus():
    try:
        out = subprocess.check_output(
            ["nvidia-smi",
             "--query-gpu=index,memory.used,power.draw,utilization.gpu,temperature.gpu",
             "--format=csv,noheader,nounits"],
            stderr=subprocess.DEVNULL, text=True, timeout=4)
    except (subprocess.SubprocessError, OSError):
        return []
    gpus = []
    for ln in out.splitlines():
        parts = [p.strip() for p in ln.split(",")]
        if len(parts) < 5:
            continue
        try:
            gpus.append({
                "index": int(parts[0]),
                "vram_mb": float(parts[1]),
                "power_w": float(parts[2]),
                "util": float(parts[3]),
                "temp": float(parts[4]),
            })
        except ValueError:
            continue
    return gpus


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
        s.settimeout(5)
        self.sock = s
        LOG.info("OpenRGB SDK conectado, devices=%s", self.ids)
        return self.ids

    def close(self):
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None

    def drain(self):
        """Discard async notifications from the server."""
        if self.sock is None:
            return
        while True:
            r, _, _ = select.select([self.sock], [], [], 0)
            if not r:
                break
            data = self.sock.recv(65536)
            if not data:
                raise ConnectionError("socket cerrado")

    def send_leds(self, dev_id, colors):
        n = len(colors)
        body = struct.pack("<H", n) + b"".join(
            struct.pack("<BBBx", r & 255, g & 255, b & 255) for r, g, b in colors)
        payload = struct.pack("<I", len(body) + 4) + body
        self.sock.sendall(self._header(dev_id, 1050, payload))

    def set_custom_mode(self, dev_id):
        """NET_PACKET_ID_RGBCONTROLLER_SETCUSTOMMODE: server picks Direct/Custom/Static(per-LED)."""
        self.sock.sendall(self._header(dev_id, 1100))


# ------------------------------------------------------------ GPU LED worker -
class GpuLedWorker(threading.Thread):
    """Runs openrgb CLI against the SDK server so GPU I2C writes never block the animation."""

    def __init__(self, host, port):
        super().__init__(daemon=True)
        self.host, self.port = host, port
        self.cond = threading.Condition()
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
            cmd = ["/usr/local/bin/openrgb", "--client", "%s:%d" % (self.host, self.port),
                   "-d", str(idx), "-m", "Static", "-c", color]
            try:
                subprocess.run(cmd, env=env, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=15)
            except Exception as e:
                LOG.warning("GPU LED idx=%s color=%s fallo: %s", idx, color, e)


# ------------------------------------------------------------------- daemon --
class Reactive:
    def __init__(self, cfg, cfg_path="/opt/n174u-reactive/config.json"):
        self.cfg = cfg
        self.cfg_path = cfg_path
        self.running = True
        self.started_at = time.monotonic()
        self.anim_origin = time.monotonic()
        self.nct = find_hwmon("nct6799")
        self.k10 = find_hwmon("k10temp")
        self.orclient = OpenRGBClient(cfg["openrgb"]["host"], cfg["openrgb"]["port"])
        self.gpu_worker = GpuLedWorker(cfg["openrgb"]["host"], cfg["openrgb"]["port"])
        self.gpu_worker.start()
        self.last_connected = 0.0
        self.or_connected = False
        self.or_dev_id = None

        self.gpus = []
        self.cpu_temp = None
        self.last_busy = {}
        self.gpu_state = {}
        self.gpu_led_last = {}

        self.case_applied = None
        self.case_smooth = None
        self.cpu_boost_on = False

        self.glow = 0.0
        self.prev_t = time.monotonic()
        self.manual_flag = cfg.get("manual_flag", "/opt/n174u-reactive/MANUAL")
        self.manual = os.path.exists(self.manual_flag)
        strip_leds = int(cfg.get("strip", {}).get("leds", 46))
        self.preview_strip = ["000000"] * max(1, strip_leds)
        self.preview_rings = "000000"
        self.last_frame_ts = 0.0

    # --- config -------------------------------------------------------------
    def get_config(self):
        return json.loads(json.dumps(self.cfg))

    def update_config(self, new):
        if not isinstance(new, dict):
            return False, "config debe ser un objeto JSON"
        required = ("heat_stops", "openrgb", "gpu_leds", "rings", "strip", "fans", "effects")
        for k in required:
            if k not in new:
                return False, "falta seccion: %s" % k
        try:
            eff = new["effects"]
            if eff.get("strip_idle") not in STRIP_EFFECTS or eff.get("strip_active") not in STRIP_EFFECTS:
                return False, "efecto de tira invalido"
            if eff.get("rings_idle") not in RING_EFFECTS or eff.get("rings_active") not in RING_EFFECTS:
                return False, "efecto de anillos invalido"
            if len(new["heat_stops"]) < 2:
                return False, "heat_stops necesita al menos 2 puntos"
            for temp, color in new["heat_stops"]:
                float(temp)
                hex_to_rgb(color)
            if len(new["fans"].get("curve", [])) < 2:
                return False, "fans.curve necesita al menos 2 puntos"
            for temp, pwm in new["fans"]["curve"]:
                float(temp)
                pwm = int(pwm)
                if not 0 <= pwm <= 255:
                    return False, "pwm fuera de rango (0-255)"
            sizes = new["openrgb"].get("zone_sizes")
            if (not isinstance(sizes, list) or len(sizes) != 4
                    or not all(isinstance(x, int) and not isinstance(x, bool) and x >= 0 for x in sizes)):
                return False, "openrgb.zone_sizes debe ser [mainboard, header1, strip, rings] de enteros >= 0"
            scfg = new.get("strip", {})
            strip_leds = int(scfg.get("leds", 0))
            if strip_leds < 1 or strip_leds != sizes[2]:
                return False, "strip.leds debe ser >=1 e igual a openrgb.zone_sizes[2]"
            segs = scfg.get("u_segments")
            if segs is not None:
                if (not isinstance(segs, list) or len(segs) != 3
                        or any(int(x) < 0 for x in segs)
                        or sum(int(x) for x in segs) != strip_leds):
                    return False, "strip.u_segments debe ser [izq, frente, der] y sumar strip.leds"
            rings_leds = int(new.get("rings", {}).get("leds", 0))
            if rings_leds < 1 or rings_leds != sizes[3]:
                return False, "rings.leds debe ser >=1 e igual a openrgb.zone_sizes[3]"
            # numeric sanity
            for key in ("poll_interval", "fps"):
                if key in new:
                    float(new[key])
            json.dumps(new)
        except (ValueError, TypeError, KeyError) as e:
            return False, "config invalida: %s" % e

        old = self.cfg
        try:
            tmp = self.cfg_path + ".tmp"
            with open(tmp, "w") as f:
                json.dump(new, f, indent=2)
                f.write("\n")
            os.replace(tmp, self.cfg_path)
        except OSError as e:
            return False, "no pude guardar %s: %s" % (self.cfg_path, e)

        self.cfg = new
        self.manual_flag = new.get("manual_flag", self.manual_flag)
        old_or = old.get("openrgb", {})
        new_or = new.get("openrgb", {})
        if (old_or.get("host"), old_or.get("port")) != (new_or.get("host"), new_or.get("port")):
            self.orclient.close()
            self.or_connected = False
            self.last_connected = 0.0
            LOG.info("OpenRGB endpoint cambio, reconectando")
        return True, None

    # --- OpenRGB connection -------------------------------------------------
    def _ensure_or(self, now):
        if self.or_connected:
            return
        if now - self.last_connected < 2.0:
            return
        self.last_connected = now
        try:
            ids = self.orclient.connect()
            dev_index = self.cfg["openrgb"].get("device_index", 2)
            if dev_index >= len(ids):
                raise RuntimeError("device index %s fuera de rango (%s)" % (dev_index, ids))
            self.or_dev_id = ids[dev_index]
            # UpdateLEDs only works if the controller is in Direct/Custom mode; another
            # client may have left it in Static/effect mode (e.g. OpenRGB GUI/CLI).
            self.orclient.set_custom_mode(self.or_dev_id)
            self.or_connected = True
            self.gpu_led_last.clear()  # force resend GPU states after reconnect
            LOG.info("OpenRGB device_id asus=%s (modo Direct reafirmado)", self.or_dev_id)
        except Exception as e:
            self.orclient.close()
            self.or_connected = False
            LOG.warning("OpenRGB SDK no disponible: %s", e)

    # --- fans ---------------------------------------------------------------
    def _fan_write(self, num, enable, pwm=None):
        base = os.path.join(self.nct, "pwm%d" % num)
        ok = write_sysfs(base + "_enable", enable)
        if ok and pwm is not None and enable == 1:
            ok = write_sysfs(base, pwm)
        return ok

    def restore_fans(self):
        if not self.nct:
            return
        for num in (self.cfg["fans"].get("case_pwm", 6), self.cfg["fans"].get("cpu_pwm", 2)):
            try:
                write_sysfs(os.path.join(self.nct, "pwm%d_enable" % num), 5)
            except Exception:
                pass

    def update_fans(self, now):
        fcfg = self.cfg["fans"]
        if not fcfg.get("enabled", True):
            if self.case_applied is not None:
                write_sysfs(os.path.join(self.nct, "pwm%d_enable" % fcfg.get("case_pwm", 6)), 5)
                self.case_applied = None
            if self.cpu_boost_on:
                write_sysfs(os.path.join(self.nct, "pwm%d_enable" % fcfg.get("cpu_pwm", 2)), 5)
                self.cpu_boost_on = False
            return
        if not self.nct:
            return
        temps = [g["temp"] for g in self.gpus]
        if self.cpu_temp is not None:
            temps.append(self.cpu_temp)
        if not temps:
            return
        t_max = max(temps)
        dt = max(0.05, now - self.prev_t)

        # case fan: rise immediately, fall slowly
        if self.case_smooth is None or t_max >= self.case_smooth:
            self.case_smooth = t_max
        else:
            self.case_smooth = max(t_max, self.case_smooth - fcfg.get("smooth_fall_c_per_s", 1.5) * dt)

        target = curve_pwm(self.case_smooth, fcfg["curve"])
        if self.case_applied is None or abs(target - self.case_applied) >= fcfg.get("pwm_deadband", 4):
            if self.case_applied is None:
                self._fan_write(fcfg.get("case_pwm", 6), 1, target)
            else:
                write_sysfs(os.path.join(self.nct, "pwm%d" % fcfg.get("case_pwm", 6)), target)
            self.case_applied = target
            LOG.info("fan caja pwm=%s (Tmax=%.1fC suave=%.1fC)", target, t_max, self.case_smooth)

        # CPU fan boost while GPU active or GPU temp high
        boost_cfg = fcfg.get("cpu_boost", {})
        boost = False
        if boost_cfg.get("enabled", True):
            gpu_active = any(st == "active" for st in self.gpu_state.values())
            gpu_hot = any(g["temp"] >= boost_cfg.get("gpu_temp_c", 60.0) for g in self.gpus)
            boost = gpu_active or gpu_hot
        if boost != self.cpu_boost_on:
            cpu_num = fcfg.get("cpu_pwm", 2)
            if boost:
                self._fan_write(cpu_num, 1, 255)
                LOG.info("CPU fan -> boost full (GPU activa/caliente)")
            else:
                write_sysfs(os.path.join(self.nct, "pwm%d_enable" % cpu_num), 5)
                LOG.info("CPU fan -> auto BIOS")
            self.cpu_boost_on = boost

    # --- lighting effects ---------------------------------------------------
    def _effect_strip(self, name, now, t_max, active, brightness, n):
        stops = self.cfg["heat_stops"]
        ecfg = self.cfg.get("effects", {})
        scfg = self.cfg.get("strip", {})
        heat = temp_color(t_max, stops)
        elapsed = now - self.anim_origin
        if name == "off":
            return [(0, 0, 0)] * n
        if name == "static":
            return [scale(heat, brightness)] * n
        if name == "breathe":
            period = max(0.5, float(ecfg.get("breathe_period_s", 4.0)))
            f = 0.45 + 0.55 * (0.5 + 0.5 * math.sin(2 * math.pi * elapsed / period))
            return [scale(heat, brightness * f)] * n
        if name == "rainbow":
            speed = float(ecfg.get("rainbow_speed", 0.35))
            return [scale(hsv_color(elapsed * speed + i / max(1, n)), brightness) for i in range(n)]
        if name == "wave":
            speed = float(ecfg.get("wave_speed", 2.0))
            out = []
            for i in range(n):
                f = 0.25 + 0.75 * (0.5 + 0.5 * math.sin(2 * math.pi * (i * 4.0 / max(1, n)) - elapsed * speed))
                out.append(scale(heat, brightness * f))
            return out
        if name in ("comet", "visor"):
            if name == "comet":
                trail = max(2, int(scfg.get("trail_len", 22)))
                speed = float(scfg.get("sweep_speed_leds_s", 35.0))
            else:
                trail = max(2, min(8, int(scfg.get("trail_len", 22))))
                speed = float(scfg.get("sweep_speed_leds_s", 35.0)) * 1.5
            period = 2.0 * (n - 1)
            raw = (elapsed * speed) % period if period > 0 else 0.0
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

    def _effect_ring(self, name, now, t_max, brightness):
        stops = self.cfg["heat_stops"]
        ecfg = self.cfg.get("effects", {})
        heat = temp_color(t_max, stops)
        elapsed = now - self.anim_origin
        if name == "off":
            return (0, 0, 0)
        if name == "static":
            return scale(heat, brightness)
        if name == "breathe":
            period = max(0.5, float(ecfg.get("breathe_period_s", 4.0)))
            f = 0.45 + 0.55 * (0.5 + 0.5 * math.sin(2 * math.pi * elapsed / period))
            return scale(heat, brightness * f)
        if name == "rainbow":
            speed = float(ecfg.get("rainbow_speed", 0.35))
            return scale(hsv_color(elapsed * speed), brightness)
        return scale(heat, brightness)

    def frame_colors(self, now, dt):
        cfg = self.cfg
        scfg = cfg.get("strip", {})
        rcfg = cfg.get("rings", {})
        sizes = cfg["openrgb"].get("zone_sizes") or [
            1, 0, int(scfg.get("leds", 46)), int(rcfg.get("leds", 16))]
        strip_n = int(scfg.get("leds", sizes[2]))
        rings_n = int(rcfg.get("leds", sizes[3]))
        temps = [g["temp"] for g in self.gpus]
        if self.cpu_temp is not None:
            temps.append(self.cpu_temp)
        t_max = max(temps) if temps else 45.0
        any_active = any(st == "active" for st in self.gpu_state.values())

        tgt = 1.0 if any_active else 0.0
        step = dt / 0.8
        self.glow += max(-step, min(step, tgt - self.glow))

        ecfg = cfg.get("effects", {})

        ring_idle = self._effect_ring(ecfg.get("rings_idle", "breathe"), now, t_max,
                                      rcfg.get("brightness_idle", 0.22))
        ring_active = self._effect_ring(ecfg.get("rings_active", "static"), now, t_max,
                                        rcfg.get("brightness_active", 0.9))
        ring_rgb = blend(ring_idle, ring_active, self.glow)

        strip_idle = self._effect_strip(ecfg.get("strip_idle", "breathe"), now, t_max, False,
                                        scfg.get("idle_brightness", 0.15), strip_n)
        strip_active = self._effect_strip(ecfg.get("strip_active", "comet"), now, t_max, True,
                                          scfg.get("brightness_active", 1.0), strip_n)
        strip = [blend(a, b, self.glow) for a, b in zip(strip_idle, strip_active)]

        self.preview_strip = [rgb_to_hex(c) for c in strip]
        self.preview_rings = rgb_to_hex(ring_rgb)

        frame = ([(0, 0, 0)] * int(sizes[0])
                 + [(0, 0, 0)] * int(sizes[1])
                 + strip
                 + [ring_rgb] * rings_n)
        return frame, ring_rgb

    def send_frame(self, colors, now):
        if not self.or_connected or self.or_dev_id is None:
            return
        try:
            self.orclient.drain()
            self.orclient.send_leds(self.or_dev_id, colors)
            self.last_frame_ts = now
        except (OSError, ConnectionError) as e:
            LOG.warning("OpenRGB envio fallo: %s", e)
            self.orclient.close()
            self.or_connected = False

    # --- GPU LEDs -----------------------------------------------------------
    def update_gpu_leds(self, now):
        gcfg = self.cfg["gpu_leds"]
        if not gcfg.get("enabled", True):
            return
        for g in self.gpus:
            idx = g["index"]
            st = self.gpu_state.get(idx, "free")
            if st == "active":
                c = scale(temp_color(g["temp"], self.cfg["heat_stops"]), gcfg.get("active_brightness", 1.0))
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
            self.gpus = gpus
        if self.k10 is None:
            self.k10 = find_hwmon("k10temp")
        if self.k10:
            self.cpu_temp = read_temp(os.path.join(self.k10, "temp1_input"))
        if self.nct is None:
            self.nct = find_hwmon("nct6799")

        for g in self.gpus:
            idx = g["index"]
            busy = (g["util"] >= gcfg.get("active_util_pct", 10.0)
                    or g["power_w"] >= gcfg.get("active_power_w", 150.0))
            if busy:
                self.last_busy[idx] = now
            active = (now - self.last_busy.get(idx, -1e9)) <= gcfg.get("hold_active_s", 5.0)
            if active:
                st = "active"
            elif g["vram_mb"] >= gcfg.get("free_vram_mb", 1024):
                st = "loaded"
            else:
                st = "free"
            if self.gpu_state.get(idx) != st:
                LOG.info("GPU%s estado %s -> %s (vram=%.0fMB util=%.0f%% %.0fW %.0fC)",
                         idx, self.gpu_state.get(idx), st, g["vram_mb"], g["util"], g["power_w"], g["temp"])
            self.gpu_state[idx] = st

    def get_state(self):
        cfg = self.cfg
        nct = self.nct
        def sysnum(name):
            return read_int(os.path.join(nct, name)) if nct else None
        case_num = cfg["fans"].get("case_pwm", 6)
        cpu_num = cfg["fans"].get("cpu_pwm", 2)
        gpus = []
        for g in self.gpus:
            idx = g["index"]
            gpus.append({
                "index": idx,
                "state": self.gpu_state.get(idx, "unknown"),
                "led": self.gpu_led_last.get(idx, "000000"),
                "temp": g["temp"], "util": g["util"],
                "power_w": g["power_w"], "vram_mb": g["vram_mb"],
            })
        temps = [g["temp"] for g in self.gpus]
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
                "strip": self.preview_strip,
                "rings": self.preview_rings,
                "or_connected": self.or_connected,
                "last_frame_age_s": round(time.monotonic() - self.last_frame_ts, 2) if self.last_frame_ts else None,
            },
        }

    # --- main ---------------------------------------------------------------
    def run(self):
        cfg = self.cfg
        LOG.info("iniciando: poll=%.1fs fps=%s", cfg.get("poll_interval", 1.0), cfg.get("fps", 10))
        next_poll = 0.0
        next_frame = 0.0
        next_status = 0.0
        frame_dt = 1.0 / max(1.0, float(cfg.get("fps", 10)))
        self.prev_t = time.monotonic()
        while self.running:
            now = time.monotonic()
            self._ensure_or(now)
            manual_now = os.path.exists(self.manual_flag)
            if manual_now != self.manual:
                self.manual = manual_now
                if self.manual:
                    LOG.info("modo manual ON: pauso LEDs reactivos (fans siguen activos)")
                else:
                    LOG.info("modo manual OFF: reanudo LEDs reactivos")
                    self.gpu_led_last.clear()
            if now >= next_poll:
                next_poll = now + float(cfg.get("poll_interval", 1.0))
                self.poll_sensors(now)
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

    def _send_json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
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
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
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
        else:
            self.send_error(404)

    def do_POST(self):
        p = urllib.parse.urlparse(self.path).path
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
            raw = self.rfile.read(length) if length else b""
            body = json.loads(raw) if raw else {}
        except (ValueError, json.JSONDecodeError):
            self._send_json({"ok": False, "error": "JSON invalido"}, 400)
            return
        if p == "/api/config":
            ok, err = self.daemon.update_config(body)
            if ok:
                self._send_json({"ok": True})
            else:
                self._send_json({"ok": False, "error": err}, 400)
        elif p == "/api/manual":
            enabled = bool(body.get("enabled"))
            try:
                if enabled:
                    Path(self.daemon.manual_flag).touch()
                else:
                    try:
                        os.unlink(self.daemon.manual_flag)
                    except FileNotFoundError:
                        pass
            except OSError as e:
                self._send_json({"ok": False, "error": str(e)}, 500)
                return
            self.daemon.manual = enabled
            self._send_json({"ok": True, "manual": enabled})
        else:
            self.send_error(404)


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
    LOG.info("WebUI en http://%s:%s", host, port)
    return server


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="/opt/n174u-reactive/config.json")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    with open(args.config) as f:
        cfg = json.load(f)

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
