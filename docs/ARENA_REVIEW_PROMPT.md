# Prompt para revisión externa (Arena)

Repo: **https://github.com/pchdomotichome/n174u-reactive** (público, rama `main`).
Copiar y pegar en Arena el bloque siguiente:

---

Revisión externa (Arena) de **https://github.com/pchdomotichome/n174u-reactive** (público, rama `main`, HEAD ~`80ae010`).

Es una revisión de **SOLO LECTURA**. No modifiques `main`, no hagas deploy ni accedas a la LAN/producción. Si proponés cambios, describí el diff o abrí un PR draft.

## Contexto

`n174u-reactive` es un daemon Python 3 (sólo stdlib) + WebUI para un host Proxmox/Debian (`n174u`): ASUS ProArt B650-CREATOR (firmware Aura `AULA3-AR32-0309`), 2× RTX 3090 Zotac, gabinete Evolabs LUMA X EVO-320AB (hub de 4 fans + ARGB, tira ARGB en la base), cooler DeepCool Assassin IV en CPU.

- **Fans** (sysfs nct6775, chip NCT6799): `pwm6` = CHA_FAN4 → hub de los 4 coolers del case (sin tachómetro) con curva `Tmax = max(GPU0, GPU1, CPU)`; `pwm2` = CPU_FAN (Assassin IV por Y-splitter), queda en auto BIOS y se fuerza a full mientras haya GPU activa o caliente; al detenerse restaura `enable=5` vía SIGTERM + `ExecStopPost`.
- **ARGB**: OpenRGB SDK server headless (`openrgb-server.service` en `0.0.0.0:6742`, AppImage Pipeline `1.1+ git175`). El daemon habla ORGB v6 por TCP: device 2 = ASUS con 361 LEDs = 1 mainboard (no existe físicamente) + 3 headers ARGB × 120; header 2 = tira base, header 3 = hub (4 anillos), header 1 libre. LEDs de GPU0/GPU1 = Zotac por `openrgb` CLI contra el SDK en un worker thread (~240 ms).
- **WebUI** embebida (`ThreadingHTTPServer` en `0.0.0.0:8090`, HTML/CSS/JS vanilla) + API JSON: `GET /api/state`, `GET/POST /api/config`, `POST /api/manual` (flag `/opt/n174u-reactive/MANUAL` pausa LEDs reactivos; los fans siguen).
- **Config**: `config.json` con escritura atómica y recarga en caliente. Efectos configurables: tira ∈ `off/static/breathe/rainbow/wave/comet/visor`, anillos ∈ `off/static/breathe/rainbow`; paleta térmica editable (`heat_stops`); crossfade `glow` entre efecto idle y activo; estados de GPU `free/loaded/active` (VRAM/util/power/temp). Inspiración en OpenRGB Effects Plugin, Hardware Sync, Visual Map y HTTP Hook (ver `docs/EFFECTS.md`).
- **Funciona en producción casera** (validado: fans, efecto breathe en tira y anillos, cambios de brillo en vivo desde la WebUI, LEDs de GPU).
- **Fixes recientes ya en `main`** (verificar que sean correctos):
  1. `systemd/openrgb-server.service` necesita `Environment=HOME=/root`: sin `HOME`, el server no encuentra `/root/.config/OpenRGB/Configuration.json` y las zonas ARGB quedan con 0 LEDs (sólo escribe la zona `Aura Mainboard`).
  2. El daemon manda `SETCUSTOMMODE` (paquete ORGB 1100) al conectar al SDK: si otro cliente dejó el Aura en modo Static/efecto, los `UpdateLEDs` (Direct) del daemon no se veían.
- **Archivos**: `n174u-reactive.py`, `config.json`, `web/` (`index.html`, `style.css`, `app.js`), `systemd/`, `restore_fans.sh`, `tests/test_logic.py`, `docs/EFFECTS.md`, `README.md`.

## Qué necesito de vos

1. **Verificación y correctitud**
   - Revisá los fixes recientes y el flujo completo (fans, ARGB, WebUI).
   - Concurrencia entre el loop del daemon y los handlers HTTP (`cfg`, `gpus`, `gpu_state`, `preview_*`, escritura de config).
   - `update_config`: validación (NaN/Inf, tipos, secciones faltantes, `heat_stops`, `curve`, `leds_zone`, `device_index`, `manual_flag`, valores fuera de rango), rollback/atomicidad, cambios que requieren reconexión o reinicio del server.
   - Cliente OpenRGB SDK: handshake, `drain()`, reconexión tras reinicio del server (ojo: si `MANUAL` está activo no se envían frames y la conexión puede quedar obsoleta sin detectarse), ACKs/errores del server que hoy se ignoran (`send_leds` no lee respuestas), y `SETCUSTOMMODE` en cada reconexión.
   - `nvidia-smi` (N/A, coma decimal, GPU faltante), sysfs (errores de escritura, estado si el daemon muere a mitad de `enable=1`), `ExecStopPost`.
   - Efectos: `anim_origin` y saltos al cambiar parámetros en caliente, `n<=1`, división por cero, redondeo, `comet`/`visor`, `glow`.
2. **Rendimiento / hardware**
   - 361 LEDs × 10 fps por TCP → HID Aura: ¿riesgo de backlog, CPU o saturación? ¿Conviene diff de frames / fps adaptativo?
   - Worker CLI de `openrgb` (~240 ms) en cada cambio de LED de GPU: ¿se puede spamear si el estado oscila? ¿Debounce/serialización? ¿Usar `UpdateMode` por SDK en vez de CLI?
   - Histéresis/deadband/suavizado de la curva de fans y detección de actividad GPU (GPU0 con modelo cargado en idle puede marcar 80–130 W con util 0 %).
3. **Seguridad**
   - WebUI (8090) y SDK (6742) están en LAN sin auth (decisión conocida para uso hogareño): evaluá path traversal, validación de JSON, XSS en la WebUI, riesgo de `manual_flag` escribible por otros usuarios locales, y mitigaciones concretas que no rompan la simplicidad (bind configurable, token opcional, CSP, etc.).
4. **Tests y documentación**
   - ¿Qué tests faltan y cómo testear sysfs/fans, handlers HTTP, reconexión SDK y efectos sin hardware (mocks/fakes)? ¿README/docs alcanzan para reproducir en otro host?
5. **UX de la WebUI**
   - Claridad, accesibilidad (labels, foco, contraste, teclado), responsive, edición de config con errores/success, preview de LEDs, estado de conexión. Las 2–3 mejoras de mayor valor con el menor código posible.
6. **Features/ideas (máx 10, con valor y esfuerzo)**
   - Sugerencias priorizadas (perfiles/presets, scheduler, medir largo real de tira/anillos, etc.).

## Formato de entrega

- **status**: resumen ejecutivo (máx. 5 líneas) y veredicto general.
- **verificacion_fixes**: para cada fix/claim de arriba → `CONFIRMADO` / `REFUTADO` / `PARCIAL` / `NECESITA EVIDENCIA`, con archivo:línea y evidencia.
- **findings**: tabla `Severidad (Alta/Media/Baja) | Área | Archivo:línea | Problema | Propuesta concreta` (máx. ~25, priorizados).
- **features_propuestas**: máx. 10, con valor/esfuerzo.
- **next**: orden sugerido de trabajo.
- **confidence**: Alta/Media/Baja por bloque.
- **Verified**: SHA/rama revisada y qué NO verificaste (sin hardware real).

No hace falta hardware: con lectura estática, tests de lógica locales y revisión alcanza. Gracias.
