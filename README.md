# n174u-reactive

Daemon de fans + ARGB reactivo para **n174u** (Proxmox/Debian, ASUS ProArt B650-CREATOR, 2× RTX 3090 Zotac, gabinete Evolabs LUMA X EVO-320AB con 4 coolers y tira ARGB, DeepCool Assassin IV).

El estado de las GPUs y las temperaturas deciden la velocidad de los ventiladores y el color/efecto de las luces. Incluye WebUI local y modo manual para usar OpenRGB GUI/CLI sin conflicto.

## Qué hace

| Zona | Hardware | Comportamiento |
|---|---|---|
| LED GPU0 / GPU1 | Zotac RTX 3090 (I2C vía OpenRGB) | **Libre** (VRAM < umbral): apagada · **Modelo cargado** (VRAM ≥ umbral): azul tenue · **Activa** (util ≥ 10 % o potencia ≥ 150 W, hold configurable): color térmico según temperatura |
| Anillos de los 4 coolers | Hub del case en `ADD_GEN2_3` → OpenRGB zona 3; **16 LEDs por anillo**, los 4 en espejo (mismo stream) | Efecto idle + efecto activo, paleta térmica de `Tmax(GPU, CPU)`; brillo idle/activo y blending suave |
| Tira base | `ADD_GEN2_2` → OpenRGB zona 2; **46 LEDs reales** en U (17 lateral izq + 12 frente + 17 lateral der, sin padding) | Efecto idle + activo (por defecto: `breathe` tenue → `comet` que recorre la U cuando hay GPU activa; doble cometa si ambas GPUs están activas) |
| Fan caja (4 coolers) | Hub PWM en `CHA_FAN4` → nct6799 `pwm6` | Curva PWM por temperatura `max(GPU, CPU)`, subida inmediata y bajada suave; sin tach (el hub no lo devuelve) |
| Fan CPU (Assassin IV ×2) | `CPU_FAN` → nct6799 `pwm2` | Auto BIOS en reposo; **full 255** mientras haya GPU activa o > umbral de temperatura GPU; al volver, `enable=5` (auto) |

Efectos disponibles en tira: `off`, `static`, `breathe`, `rainbow`, `wave`, `comet`, `visor`.
Efectos disponibles en anillos: `off`, `static`, `breathe`, `rainbow`, `wave`, `comet` (por LED, 16 LEDs por anillo; los 4 anillos muestran el mismo efecto en espejo).
Ver [docs/EFFECTS.md](docs/EFFECTS.md) para el detalle y las ideas tomadas de los plugins de OpenRGB.

## Requisitos

- Host con kernel `nct6775` (hwmon `nct6799`), `nvidia-smi` funcionando.
- **OpenRGB Pipeline** (probado con `1.1+ git175`, build 2026-12-27). El release 1.1 no sirve con el firmware ASUS `AULA3-AR32-0309`: el fix está en los commits `1f90c15b` y `a3fd313e` (posteriores a 1.1). AppImage instalado en `/opt/openrgb/OpenRGB.AppImage`, wrapper `/usr/local/bin/openrgb`.
- Las zonas ARGB de Aura deben tener tamaño configurado. Si se parte de cero:
  `openrgb --noautoconnect -d 2 -z 1 -sz 0`, `-z 2 -sz 46`, `-z 3 -sz 16` (con server y daemon detenidos; queda en `~/.config/OpenRGB/Configuration.json`). Las zonas ARGB de Aura nacen con 0 LEDs y sin esto no se envía color. Verificar que la config del host (`openrgb.zone_sizes` = `[1, 0, 46, 16]`, `strip.leds = 46`, `rings.leds = 16`) coincida con las zonas de OpenRGB.
- **Importante (systemd):** el servicio del server debe definir `Environment=HOME=/root` (ver `systemd/openrgb-server.service`). Sin `HOME`, `OpenRGB --server` no encuentra `Configuration.json`, las zonas ARGB quedan con 0 LEDs y el server solo escribe la zona `Aura Mainboard`; el CLI standalone sí funciona porque hereda `HOME`, lo que da un fallo muy confuso de diagnosticar. Si el server no controla la tira/anillos pero el CLI `--noautoconnect` sí, revisar esto (y `strace -p <pid> -e write` sobre `/dev/hidraw2`: sin el config solo se ven escrituras para el canal 0).
- **Modo Direct:** el daemon manda `SETCUSTOMMODE` (Direct) al conectar al SDK. Si otro cliente (OpenRGB GUI/CLI) dejó el Aura en modo Static/efecto, los `UpdateLEDs` del daemon no se ven hasta que el dispositivo vuelva a Direct; por eso está el modo manual (pausar el daemon antes de usar otro cliente y al reanudarlo el daemon reafirma Direct).
- Python 3 (sólo biblioteca estándar). No requiere pip.

## Mapeo de hardware de referencia

- OpenRGB device `2` = ASUS ProArt B650-CREATOR (`AULA3-AR32-0309`, `/dev/hidraw2`).
  - zona 0: `Aura Mainboard` (1 LED; la ProArt B650-CREATOR **no tiene LEDs RGB onboard**, sólo Q-LED/FlashBack/8-pin/LAN que no son Aura; se deja apagada)
  - zona 1: `Addressable RGB Header 1` (libre; tamaño 0)
  - zona 2: `Addressable RGB Header 2` → **tira LED de la base** (46 LEDs, U `[17, 12, 17]`)
  - zona 3: `Addressable RGB Header 3` (`ADD_GEN2_3`) → **hub del case → 4 anillos** (16 LEDs por anillo, los 4 muestran el mismo stream; alcanza 16 LEDs de datos)
  - Zonas configuradas en OpenRGB: `[1, 0, 46, 16]` → **63 LEDs totales** enviados por frame, sin padding. Se configuran con `openrgb --noautoconnect -d 2 -z 1 -sz 0`, `-z 2 -sz 46`, `-z 3 -sz 16` (con server y daemon detenidos; queda en `Configuration.json`).
- OpenRGB devices `0` / `1` = Zotac RTX 3090 (slot físico `PCI_2` / `PCI_1`).
- nct6799 (por nombre, el índice hwmon cambia): `fan2`/`pwm2` = CPU_FAN; `fan6`/`pwm6` = CHA_FAN4 (hub 4 coolers).
- El hub del case recibe alimentación SATA, ARGB 3-pin 5V al `ADD_GEN2_3` y la señal PWM por `CHA_FAN4`; para sincronizar su ARGB con la mother hay que mantener apretado el botón LED del gabinete ~3 s. BIOS: Aura debe estar **ON**.

## Estructura del repo

```
n174u-reactive.py      daemon (fans + efectos + WebUI/API embebida)
fan_watchdog.py        watchdog independiente de fans (heartbeat → restore auto)
config.json            configuración por defecto (umbrales, efectos, curvas, paleta)
restore_fans.sh        devuelve los canales de fans de config.json a auto (ExecStopPost)
web/                   WebUI: index.html, style.css, app.js (sin dependencias)
systemd/               openrgb-server.service, n174u-reactive.service,
                       n174u-fan-watchdog.service, n174u-fan-watchdog.timer
tests/                 test_logic.py, test_p0.py … test_p4.py
docs/EFFECTS.md        efectos y referencias a plugins de OpenRGB
docs/ARENA_REVIEW_PROMPT.md  prompt listo para revisión externa (Arena)
```

## Instalación en n174u

```sh
# 1. OpenRGB Pipeline (una vez)
#    descargar artifact master Linux amd64 AppImage de OpenRGB y dejarlo en:
#    /opt/openrgb/OpenRGB.AppImage (chmod +x)
#    wrapper /usr/local/bin/openrgb:
#    exec env QT_QPA_PLATFORM=offscreen /opt/openrgb/OpenRGB.AppImage "$@"
#    dependencias: libegl1 libglx0 libgl1 libopengl0

# 2. Copiar proyecto
cp n174u-reactive.py config.json restore_fans.sh /opt/n174u-reactive/
mkdir -p /opt/n174u-reactive/web && cp web/* /opt/n174u-reactive/web/
chmod +x /opt/n174u-reactive/n174u-reactive.py /opt/n174u-reactive/restore_fans.sh

# 3. Servicios
cp systemd/*.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now openrgb-server.service n174u-reactive.service
systemctl enable --now n174u-fan-watchdog.timer
# si existía el viejo fan-gpu-daemon.service:
# systemctl disable --now fan-gpu-daemon.service
```

El daemon escribe la config de forma atómica en `/opt/n174u-reactive/config.json`. `ExecStopPost` y el handler de SIGTERM restauran los fans a modo automático.

### Watchdog de fans (independiente del daemon)

- `n174u-reactive.service` crea `/run/n174u-reactive/` (`RuntimeDirectory`) y escribe `heartbeat` en cada poll (~1 s).
- `n174u-fan-watchdog.timer` ejecuta `fan_watchdog.py` cada 15 s. Si el heartbeat falta o tiene más de 20 s, corre `restore_fans.sh` (lee `fans.case_pwm`/`fans.cpu_pwm` de la config y pone `pwmN_enable=5` → curva automática de BIOS) y lo registra en el journal solo en la transición.
- Si el daemon se cuelga o muere, el timer devuelve el control a la BIOS sin depender del proceso; si vuelve, el daemon retoma el control en el siguiente poll. Probado en el host simulando heartbeat vencido: `pwm6/pwm2 enable=5` y luego de reiniciar el daemon `pwm6 enable=1`.

## WebUI

- URL: `http://<ip-del-host>:8090` (por defecto bind `0.0.0.0`, configurable en `web.host` / `web.port`).
- Pestañas: **Panel** (perfiles, estado en vivo, preview de LEDs y fans), **Efectos**, **Ventilación**, **GPU & General**, **Horarios**. Guardar cambios escribe el JSON y se aplica en caliente (los cambios de endpoint OpenRGB reconectan; los de `web.*` requieren reiniciar).
- **Perfiles** (card en Panel): elegir/aplicar, guardar la config actual con un nombre (letras, números, espacio, `-` o `_`, máx. 40) y eliminar. Los perfiles se guardan validados en `/opt/n174u-reactive/profiles/<nombre>.json`; aplicar uno usa la misma escritura atómica/validación de `update_config`.
- **Horarios** (pestaña Horarios): reglas `nombre + perfil + inicio/fin (HH:MM) + días + ON/OFF`. Una regla se aplica en su franja horaria local (si `fin < inicio` cruza medianoche, y los días cuentan el día de inicio); con varias activas gana la primera de la lista. Al entrar guarda la config base en `/run/n174u-reactive/sched_base.json` y aplica el perfil; al salir restaura la base. Si editás la config a mano mientras hay una regla activa, ese cambio pasa a ser la nueva base. Las reglas se guardan en `/opt/n174u-reactive/schedules.json`.
- **Historial** (card en Panel): 4 sparklines en vivo (GPU0, GPU1, CPU Tctl, PWM caja) sobre los últimos 600 poll (~10 min) del daemon, y lista de los últimos cambios de estado (transiciones GPU, horarios aplicados/restaurados, modo manual). El daemon guarda el histórico en memoria y lo expone downsampleado en `/api/state` (`history.points` = `[t, gpu0, gpu1, cpu, pwm]`, máx. 120; `events` = últimos 15).
- **Modo manual**: botón en el header o `touch /opt/n174u-reactive/MANUAL` → pausa LEDs reactivos (los fans siguen). `rm /opt/n174u-reactive/MANUAL` para reanudar.
- Preview de la tira: dibuja la **U vista desde arriba** con los 3 tramos (`strip.u_segments`): lateral izquierdo (arranque trasero → frente), frente (izq → der), lateral derecho (frente → trasera). Los 4 anillos se dibujan como **círculos segmentados** (conic-gradient con los 16 colores reales de cada anillo) + glow.
- Preview de las Zotac: `web/zotac-mask.png` es la silueta del área LED (`ZOTAC GAMING` + emblema + líneas, extraída de una foto propia de la RTX 3090 Trinity) usada como `mask` CSS; cada GPU muestra su color LED real con glow (y un pulso suave cuando está activa).

### API

| Método | Ruta | Descripción |
|---|---|---|
| GET | `/api/state` | Estado en vivo: GPUs, temps, fans (enable/pwm/rpm), glow, preview de LEDs, `sdk`, `sensors`, `scheduler`, `history` (hasta 120 puntos) y `events` |
| GET | `/api/config` | Configuración actual (JSON) |
| POST | `/api/config` | Reemplaza la config completa (valida secciones/efectos/colores/curva), guarda y aplica |
| POST | `/api/manual` | `{"enabled": true|false}` crea/borra el flag de modo manual |
| GET | `/api/profiles` | Lista de perfiles guardados |
| POST | `/api/profiles/save` | `{"name": "...", "config": {...}}` valida y guarda el perfil en `profiles/<name>.json` |
| POST | `/api/profiles/load` | `{"name": "..."}` valida y aplica el perfil (atómico; devuelve `requires_restart`) |
| POST | `/api/profiles/delete` | `{"name": "..."}` elimina el perfil |
| GET | `/api/schedules` | Lista reglas horarias y `active` (regla activa ahora) |
| POST | `/api/schedules` | `{"schedules": [{name, profile, start, end, days, enabled}]}` valida y reemplaza las reglas |

Ejemplo de control remoto manual (mientras el daemon está en modo manual):

```sh
# OpenRGB GUI en tu PC: pestaña SDK Client -> host 192.168.1.174, port 6742 -> Connect
# o por CLI en n174u:
openrgb -d 2 -z 2 -m Direct -c FF6600        # tira base
openrgb -d 2 -z 3 -m Direct -c 00A8FF        # anillos case (hub)
openrgb -d 0 -m Static -c FF00FF             # LED GPU0
```

> **Seguridad:** la WebUI (8090) puede protegerse con un **token opcional** (ver abajo; por defecto abierta si no existe el archivo). El OpenRGB SDK (6742) no tiene autenticación; está pensado para LAN/Tailscale. `openrgb-server.service` escucha en `0.0.0.0` porque el pedido fue usar OpenRGB GUI desde la PC; si no se usa, cambiar a `--server-host 127.0.0.1` en el unit y reiniciar.

### Token opcional y bind configurable

- **Activar token WebUI/API:** crear `/opt/n174u-reactive/web.token` con el token (por ejemplo `printf '%s\n' "$(openssl rand -hex 24)" > /opt/n174u-reactive/web.token; chmod 600 /opt/n174u-reactive/web.token`). Se relee en cada request, no hace falta reiniciar. Si el archivo no existe o está vacío, la WebUI/API quedan abiertas (comportamiento por defecto). Para desactivarlo, borrar el archivo.
- Con token activo se acepta `Authorization: Bearer <token>` o HTTP Basic (usuario cualquiera, contraseña = token; el navegador muestra el diálogo de login). Todo `/api/*` y los archivos estáticos responden 401 sin credenciales.
- **Bind WebUI:** `web.host` / `web.port` en `config.json` (default `0.0.0.0:8090`). Para escuchar solo local/`tailscale`, poner `127.0.0.1` o la IP correspondiente y reiniciar `n174u-reactive.service`; al cambiar `web.*` la UI avisa que requiere reinicio.
- **Bind SDK:** cambiar `--server-host 0.0.0.0` → `--server-host 127.0.0.1` en `systemd/openrgb-server.service` (o usar túnel SSH) si no necesitás OpenRGB GUI remoto.

**Hardening P0 (revisión Arena):**
- `manual_flag` ya no se lee de la config: ruta fija `MANUAL_FLAG = /opt/n174u-reactive/MANUAL` (directorio root-owned), creación con `O_NOFOLLOW`; `/api/manual` exige `enabled` booleano estricto.
- `POST /api/*` exige `Content-Type: application/json`, valida `Origin` contra `Host`, rechaza bodies > 64 KiB y bodies que no sean objeto JSON.
- `validate_config()` (en cada POST y al arrancar) valida tipos, rangos, finitud, colores, puntos crecientes, `strip.leds == zone_sizes[2]`, `rings.leds == zone_sizes[3]`, etc.; se guarda con `allow_nan=False`.
- Escritura de config con `cfg_lock`, tempfile único, `fsync` y `os.replace`.
- El socket SDK tiene dueño único (loop); el handler HTTP ya no lo cierra: cambiar de endpoint setea `reconnect_requested` y el loop reconecta.
- Respuestas con CSP (`script-src 'self'`), `X-Content-Type-Options: nosniff` y `Referrer-Policy: no-referrer`.
- `tests/test_p0.py`: validación (NaN/Inf/tipos/rangos), `manual_flag` ignorado, updates concurrentes y rollback.

**P1 — fans y sensores (Arena F08–F12/F14):**
- `update_fans` usa su propio `last_fan_t` (bajada suave con el `dt` real del poll, no el del frame de 10 fps).
- `_fan_write` verifica cada write: si falla el enable no avanza; si falla el PWM en modo manual vuelve a `enable=5` (auto BIOS); el estado (`case_applied`/`cpu_boost_on`/canales) sólo avanza si el write tuvo éxito y se reintenta al siguiente poll.
- Canales gestionados rastreados (`case_chan`/`cpu_chan`): si cambia `fans.case_pwm`/`cpu_pwm` en caliente se libera el canal viejo; `restore_fans()` y `restore_fans.sh` (que ahora lee los canales de `config.json`) restauran los canales reales.
- GPU stale: si `nvidia-smi` falla o falta una GPU se conservan los últimos datos `GPU_STALE_S=5 s` de gracia; pasada la gracia se limpian `gpus/estado/actividad` (no quedan `active`/boost colgados). Si no hay **ninguna** temperatura (GPU+CPU), los fans vuelven a auto BIOS (fail-safe).
- `read_gpus()`: `csv.reader` + `LC_ALL=C`, tolera `[N/A]` por campo (temp `None`), decimales con coma entre comillas, descarta no finitos; devuelve `None` si falla.
- Actividad GPU con histéresis: entrada requiere `active_confirm_s` (2 s) por encima de `active_util_pct` (10 %) o `active_power_w` (150 W); una vez activa se mantiene con `active_util_exit_pct` (5 %) / potencia y `hold_active_s` (5 s). Campos nuevos en `gpu_leds` y en la WebUI.
- `tests/test_p1.py`: parser (N/A, coma decimal, fallo), histéresis/poda/stale, timing de bajada, cambio de canal y fail-safe sin temperaturas.

**P2 — SDK, efectos y WebUI (Arena F05–F07/F13/F15–F17/F20–F22):**
- SDK: `drain()` parsea paquetes completos (con buffer para fragmentos) e interpreta **ACKs** (pkt 10, `acked_pkt_id` + `status`); cuenta `acks_ok/acks_err` y loguea errores. `/api/state` expone `sdk` y `sensors`.
- Manual mode: al activarse cierra el SDK y vacía la cola de jobs CLI de GPU (no mantiene conexión ni trabajos pendientes); al desactivarse reconecta y reafirma Direct. `GpuLedWorker` reintenta una vez y verifica `returncode`; si falla avisa al loop para reintentar en el próximo poll.
- Rendimiento: `send_frame` hace **diff** y no reenvía frames idénticos (pero drena ACKs siempre); socket con timeout de 1 s; `nvidia-smi` timeout 2 s; frame actual de 63 LEDs (~270 B).
- Efectos: fases acumulativas (`phase_breathe`, `phase_rainbow`, `phase_wave`, `phase_move`) — cambiar velocidad/período/efecto en caliente no produce saltos de fase.
- WebUI: `safeHex` para todos los colores que van a `innerHTML`/estilos; CSP ya activa; pestañas con `role=tab/tablist/tabpanel`, `aria-selected`, navegación con flechas/Home/End; labels accesibles en filas; `:focus-visible` global; tabs con scroll horizontal en pantallas chicas; `--dim` ajustado a contraste ≥4.5:1.
- UX/estado: hints de ACK (`reactivo · ACK ok`, error, esperando ACK), edad de sensores GPU, validación pre-POST en el cliente (números finitos + `checkValidity`), botón Guardar deshabilitado mientras guarda y aviso si la respuesta trae `requires_restart` (`web.*` o `zone_sizes`).
- `tests/test_p2.py`: ACKs fragmentados/error, fases al cambiar velocidad, diff de frames.
- `tests/test_p4.py`: watchdog (heartbeat fresco/stale/ausente/recuperado, log de transición y fallo de restore).

**Feature #3 — watchdog de fans** (`systemd/n174u-fan-watchdog.{service,timer}` + `fan_watchdog.py` + heartbeat en el daemon).

**Feature #4 — scheduler de perfiles** (`GET/POST /api/schedules`, pestaña Horarios, `schedules.json` + base temporal en `/run/n174u-reactive/sched_base.json`). Probado en el host: guardar/listar reglas, rechazo de perfil inexistente, limpieza. `tests/test_p5.py`: validación de reglas, ventanas diurnas/nocturnas con días, aplicar→restaurar base y edición manual durante regla activa.

**Feature #5 — historial en WebUI** (`history`/`events` en `/api/state`, card Historial con sparklines SVG + eventos). Verificado en host con screenshot de Chromium: 4 sparklines con valores actuales y lista de eventos. `tests/test_p6.py`: downsample, ring buffer 600/eventos 50, eventos por transición y payload de `get_state`.

**Feature #6 — token opcional + bind configurable** (`web.token` releído por request, Bearer/Basic con `hmac.compare_digest`; `web.host`/`web.port` en config con aviso de reinicio; bind del SDK documentado). Verificado en host creando/borrando el token con curl (401 sin auth, 200 Bearer/Basic; al borrar vuelve a 200). `tests/test_p7.py`: auth HTTP (401/200 Bearer/Basic), sin token abierto, archivo token y validación de `web.host`.

## Configuración (config.json)

| Sección | Claves | Notas |
|---|---|---|
| raíz | `poll_interval`, `fps` | muestreo (~1 s) y refresco de animación (~10 fps) |
| `heat_stops` | `[[temp, "RRGGBB"], …]` | paleta térmica (interpolación lineal RGB) |
| `web` | `host`, `port` | WebUI embebida |
| `openrgb` | `host`, `port`, `device_index`, `zone_sizes` | SDK server; `device_index: 2` es ASUS; `zone_sizes` = `[mainboard, header1, strip, rings]` = `[1, 0, 46, 16]` (debe coincidir con las zonas configuradas en OpenRGB) |
| `effects` | `strip_idle`, `strip_active`, `rings_idle`, `rings_active`, `breathe_period_s`, `rainbow_speed`, `wave_speed` | ver docs/EFFECTS.md |
| `gpu_leds` | `enabled`, `free_vram_mb`, `active_util_pct`, `active_util_exit_pct`, `active_power_w`, `active_confirm_s`, `hold_active_s`, `free_color`, `loaded_color`, `active_brightness` | estados por GPU con histéresis |
| `rings` / `strip` | `leds`, `brightness_idle`, `brightness_active` / `leds`, `u_segments`, `idle_brightness`, `brightness_active`, `sweep_speed_leds_s`, `trail_len` | brillo por escala RGB (0–1); `strip.leds` = 46 y `u_segments` = `[17, 12, 17]`; `rings.leds` = 16 (y deben igualar `zone_sizes[2]`/`[3]`) |
| `fans` | `enabled`, `case_pwm`, `cpu_pwm`, `curve`, `pwm_deadband`, `smooth_fall_c_per_s`, `cpu_boost.enabled`, `cpu_boost.gpu_temp_c` | `curve` = `[[temp, pwm], …]` |

Notas de calibración:
- `pwm` en nct6775 es 0–255; `20` es ~8 % de duty, no 20 %. Los coolers del case tienen piso ~600 RPM (spec 600–1600).
- En modo manual (`enable=1`) la calibración/curvas Q-Fan de BIOS no aplican; sólo afectan al modo auto (`enable=5`).
- GPU0 con `ninfer-serve` y modelo cargado en idle puede marcar 80–120 W con util 0 %; con ese valor `active_power_w: 150` evita falsos positivos. Bajo carga real se ve util 99 % / ~260 W.
- El hub no devuelve tachómetro: `fan6_input` siempre 0. Los 4 coolers comparten el mismo PWM y (probablemente) el mismo stream ARGB.

## Inspiración

- **OpenRGB** (SDK/protocolo ORGB, `AsusAuraMainboardController`, `NetworkProtocol.h`).
- **OpenRGB Effects Plugin** (efectos `comet/visor`, `breathing`, `rainbow wave`, `spectrum cycling`, `wavy`; la idea de aplicar efectos distintos por dispositivo/zona).
- **OpenRGB Hardware Sync Plugin** (sensores de hardware → color/estado).
- **OpenRGB Visual Map Plugin** (el preview unificado de LEDs de la WebUI).
- **OpenRGB HTTP Hook Plugin** (control por HTTP; acá derivó en la API JSON propia).
- **openrgb-python** de jath03 (referencia de layout de paquetes SDK; no se vendoriza código).

Ver [docs/EFFECTS.md](docs/EFFECTS.md).

## Tests

```sh
python3 tests/test_logic.py
```

Cubren interpolación de curva, paleta térmica, hex, efectos y armado de frame (sin tocar hardware).

## Home Assistant

Integración custom + tarjeta Lovelace en repo aparte: https://github.com/pchdomotichome/ha-n174u-reactive (HACS, config flow con URL/token, sensores de fans/temps/estado GPU, switch de modo manual, select de perfiles y card `custom:n174u-reactive-card` con previews y sparklines). Convive con la integración `nvidia_gpu` existente (telemetría GPU detallada).

## Revisión externa

El prompt para Arena está en [docs/ARENA_REVIEW_PROMPT.md](docs/ARENA_REVIEW_PROMPT.md) y como issue en el repo.
