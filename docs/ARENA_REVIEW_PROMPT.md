# Prompt para revisión externa (Arena)

Copiar y pegar en Arena (agente en la nube con acceso a GitHub):

---

Sos un revisor técnico senior. Revisá el repositorio público **https://github.com/pchdomotichome/n174u-reactive** (rama `main`). No modifiques `main`; si proponés cambios, describí el diff o abrí un PR draft.

## Contexto

`n174u-reactive` es un daemon personal (Python 3, sólo stdlib) que corre en un host Proxmox/Debian (`n174u`) con:
- ASUS ProArt B650-CREATOR (firmware Aura `AULA3-AR32-0309`), 2× RTX 3090 Zotac, gabinete Evolabs LUMA X EVO-320AB (hub de 4 fans + ARGB, tira ARGB en la base), cooler DeepCool Assassin IV en CPU.
- OpenRGB SDK server headless (`/opt/openrgb/OpenRGB.AppImage` Pipeline `1.1+ git175`) en `127.0.0.1:6742`. El release 1.1 tiene un bug con ese firmware ASUS; el fix está en commits `1f90c15b` y `a3fd313e`.
- El daemon controla:
  - **Fans** por sysfs del chip Nuvoton NCT6799 (`nct6775`): `pwm6` (CHA_FAN4, hub de los 4 coolers del case, sin tachómetro) con curva temperatura→PWM; `pwm2` (CPU_FAN, Assassin IV por Y-splitter) se deja en auto BIOS y se fuerza a full mientras haya GPU activa o caliente. Al detenerse restaura `enable=5` (auto BIOS) vía SIGTERM + `ExecStopPost`.
  - **ARGB** escribiendo frames por el SDK de OpenRGB (protocolo ORGB v6, packet `UPDATELEDS` 1050): OpenRGB device 2 = ASUS, con 361 LEDs = 1 mainboard (no existe físicamente) + 3 headers ARGB × 120 LEDs. Header 2 = tira base; header 3 = hub (4 anillos); header 1 libre.
  - **LEDs de GPU** Zotac por `openrgb` CLI contra el SDK server en un worker thread (`Static`/color): estados free/loaded/active según VRAM/util/power/temp.
- **WebUI** embebida (HTTP `ThreadingHTTPServer` en `0.0.0.0:8090`, HTML/CSS/JS vanilla sin dependencias) con preview de LEDs y editor de config; API `/api/state`, `/api/config` (GET/POST), `/api/manual` (crea/borra `/opt/n174u-reactive/MANUAL` para pausar LEDs reactivos sin frenar fans).
- La config vive en `config.json` (se escribe atómico desde la API y se relee en caliente en el loop del daemon).
- Corre en producción casera y funciona; ya se validó que los fans, Cooler, cambios de estado y la WebUI responden. Hay decisiones de diseño deliberadas: efectos por estado (idle/activo) con crossfade (`glow`), paleta térmica, `comet`/`visor` etc.; ver `docs/EFFECTS.md`.

## Qué necesito de vos

Revisá el código y la documentación y entregá un informe en Markdown con severidad **Alta / Media / Baja**, evidencia (archivo:línea) y propuesta concreta para cada hallazgo. Enfocate en:

1. **Correctitud y robustez**
   - Loop principal vs. hilo HTTP (thread-safety de `cfg`, `gpus`, `gpu_state`, `preview_*`; posibles condiciones de carrera).
   - `update_config`: validación insuficiente, valores que pueden romper el daemon (NaN/Inf, tipos, strings enormes, secciones faltantes, `leds_zone` cambiada, `device_index`, `manual_flag`), rollback si falla el guardado, y si cambiar `leds_zone` en caliente requiere resincronizar la zona en OpenRGB.
   - Reconexión al OpenRGB SDK y al server restart; `drain()` y acumulación de notificaciones; posibles bloqueos del socket; qué pasa si el server cae y se levanta.
   - Escritura de sysfs: casos de fallo, estado inconsistente si el daemon muere a mitad de `enable=1/pwm`, comportamiento de `ExecStopPost`.
   - `nvidia-smi` parseo (N/A, coma decimal, GPU faltante) y fallback cuando falla.
   - Efectos: `anim_origin` y saltos al cambiar velocidad/parámetros en caliente; `comet` con n<=1; división por cero; colores fuera de rango; `blend/scale` redondeo.
2. **Seguridad**
   - La WebUI y el SDK de OpenRGB están expuestos en LAN sin auth (decisión conocida); ¿qué mitigaciones concretas recomendarías sin romper la simplicidad (bind configurable, token opcional, separar API, CSP, path traversal, etc.)? Revisá de todos modos path traversal y validación de JSON.
   - ¿Riesgos de ejecución de subprocess desde inputs? (`openrgb` CLI usa valores fijos; verificá).
   - `manual_flag` en `/opt/...`: permisos del archivo/directorio, cualquier usuario local podría crearlo.
3. **Rendimiento / hardware**
   - Envío de 361 LEDs a 10 fps por SDK/TCP → HID de Aura: ¿hay throttling, backlog o riesgo de saturar el controlador/hidraw? ¿Conviene fps configurable/adaptive o enviar sólo cuando cambia (diff por frame)?
   - Procesos `openrgb` CLI en cada cambio de LED GPU (~240 ms): ¿se podrían spamear si el estado oscila? ¿Conviene debounce/serialización o usar `UPDATEMODE`/`MODES` por SDK en vez de CLI?
   - La curva de fans y el `glow` pueden cambiar por ruido de sensores: ¿la histéresis/deadband/suavizado es razonable? ¿PWM 0–255 con `enable=1` es correcto para nct6775?
4. **Producto / UX de la WebUI**
   - Claridad, accesibilidad (labels, contraste, teclado, foco), responsive; el editor de config (paleta térmica, curva) y manejo de errores/success; preview de LEDs; estado de conexión; uso del modo manual.
   - ¿Qué 2–3 mejoras de UX darían más valor con el menor código posible?
5. **Tests y documentación**
   - `tests/test_logic.py` cubre sólo lógica pura. ¿Qué tests unitarios/de integración faltan y cómo testear fans/sysfs, HTTP handlers, SDK reconnect y effects sin hardware (mocks/fakes)?
   - ¿README/docs son precisos? ¿Falta algo importante para reproducir el entorno en otro host?

## Formato de entrega

- Resumen ejecutivo (5 líneas máximo).
- Tabla de hallazgos: Severidad | Área | Archivo:línea | Problema | Propuesta concreta.
- Top 5 mejoras priorizadas (impacto/esfuerzo).
- Cualquier cosa que te parezca que está mal en la **lógica de efectos** o en el **modelo de estados de GPU** (free/loaded/active con VRAM/util/power).

No hace falta que clonés y ejecutes hardware real (no está disponible); con lectura estática, pruebas de lógica y revisión alcanza. Muchas gracias.
