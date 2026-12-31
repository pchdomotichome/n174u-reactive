# Efectos y conceptos (inspirados en plugins de OpenRGB)

El motor de efectos es propio (Python stdlib, sin dependencias) y trabaja en **Direct Mode** sobre las zonas ARGB controladas por OpenRGB SDK. Toma ideas del **OpenRGB Effects Plugin** y del **Hardware Sync Plugin**, adaptadas a las dos zonas activas de n174u: tira base (header 2) y anillos del hub (header 3).

## Cómo se compone un frame

Cada frame (≈10 fps):

1. Se calcula `Tmax = max(temp GPU0, temp GPU1, CPU Tctl)` y la **paleta térmica** (`heat_stops`) da un color RGB. Las fases de animación (`breathe`, `rainbow`, `wave`, `comet/visor`) se acumulan por frame, así que cambiar velocidades o períodos en caliente no produce saltos.
2. Se calcula `glow ∈ [0,1]` (1 si alguna GPU está en estado `active`, 0 si no), con fade de ~0.8 s.
3. Se renderiza el **efecto idle** con el brillo idle y el **efecto activo** con el brillo activo.
4. Se mezclan ambos por LED con `glow` (crossfade). Así el cambio idle→activo es suave y no hay saltos.
5. El frame completo de 361 LEDs se envía por SDK: `[mainboard(1)] + [header1(120)] + [strip(120)] + [rings(120)]`.

Un efecto puede ser distinto para idle y activo en cada zona (config `effects.strip_idle`, `strip_active`, `rings_idle`, `rings_active`).

## Efectos disponibles

| Efecto | Zonas | Qué hace | Inspiración |
|---|---|---|---|
| `off` | tira, anillos | Apagado | — |
| `static` | tira, anillos | Color térmico plano × brillo | *Static* / *Fill* del Effects Plugin; *Hardware Sync* |
| `breathe` | tira, anillos | Respiración senoidal del color térmico (`breathe_period_s`) | *Breathing* del Effects Plugin |
| `rainbow` | tira, anillos | Arcoíris HSV: gradiente espacial de 120 colores en tira (46 LEDs, rota con `rainbow_speed`); en anillos, 16 LEDs en gradiente que rota alrededor del anillo | *Rainbow Wave* / *Spectrum Cycling* |
| `wave` | tira, anillos | Onda de brillo sobre el color térmico que viaja por la tira (46 LEDs) o alrededor del anillo (2 ciclos en 16 LEDs) (`wave_speed`) | *Gradient Wave* / *Wavy* |
| `comet` | tira, anillos | Cabeza brillante con cola exponencial (`trail_len`) que rebota en los extremos de la tira (doble si las 2 GPUs activas) o **rota en círculo** por el anillo (`sweep_speed_leds_s`, cola máx. 8 LEDs en el anillo); núcleo blanco | *Comet* / *Marquee* |
| `visor` | tira | Barra rebotando tipo KITT: cola corta (≤8 LEDs) y más rápida que comet | *Visor* / *BouncingBall* |

Los efectos `static`, `breathe`, `wave`, `comet` y `visor` usan la **paleta térmica** como color base (efecto tipo *Hardware Sync*: a mayor temperatura, el color avanza cian → verde → amarillo → naranja → rojo). `rainbow` es el único que ignora la paleta.

**Anillos (16 LEDs por anillo, 4 en espejo):** los efectos se calculan por LED y se envían en el stream que el hub replica a los 4 anillos; la WebUI los muestra como 4 círculos segmentados (conic-gradient) con los 16 colores reales.

## Geometría de la tira (U)

La tira inferior no es recta: recorre la base en **U** (vista desde arriba): arranca atrás a la izquierda, va por el lateral izquierdo (430 mm), cruza el frente (280 mm) y vuelve por el lateral derecho (430 mm). Medido con patrones de color: **46 LEDs reales**, ~25 mm de paso, repartidos como `[17, 12, 17]` (`strip.u_segments`). Los índices de efecto 0–45 siguen ese recorrido.

Los efectos lineales (`comet`, `visor`, `wave`, `rainbow`) usan el índice 0–45, así que el barrido dobla las esquinas de la U de forma natural. **Anillos**: se midieron con bloques de 4 LEDs en 4 colores (amarillo/azul/rojo/verde): cada anillo tiene **16 LEDs** (4 por cuadrante) y los 4 fans muestran el mismo patrón (el hub reparte el mismo stream en paralelo). Las zonas OpenRGB quedaron en `[1, 0, 46, 16]` (63 LEDs en total, sin padding): `strip.leds` y `rings.leds` deben coincidir con `openrgb.zone_sizes[2]` y `[3]`.

## Parámetros relevantes

| Clave | Dónde | Efecto |
|---|---|---|
| `heat_stops` | raíz | Lista `[temp, "RRGGBB"]`; interpolación lineal entre puntos. Editable en la WebUI (+/− puntos). |
| `effects.breathe_period_s` | effects | Período de la respiración (s). |
| `effects.rainbow_speed` | effects | Vueltas de tono por segundo. |
| `effects.wave_speed` | effects | Velocidad de fase de la onda (rad/s). |
| `strip.leds` / `strip.u_segments` | strip | LEDs físicos de la tira (46) y reparto `[izq, frente, der]` de la U; suman `leds`. |
| `strip.idle_brightness` / `strip.brightness_active` | strip | Escala RGB (0–1) de idle y activo. |
| `strip.sweep_speed_leds_s` | strip | LEDs/segundo de la cabeza del cometa. |
| `strip.trail_len` | strip | Largo de la cola (para `visor` se limita a ≤8). |
| `rings.leds` | rings | LEDs por anillo (16); debe coincidir con `openrgb.zone_sizes[3]`. |
| `rings.brightness_idle` / `rings.brightness_active` | rings | Escala RGB (0–1) para anillos. `brightness_idle: 0.22` y `brightness_active: 0.9` son el default. |

### Brillo / intensidad

Aura Direct no tiene un campo "brightness" fiable: la intensidad se logra **multiplicando el RGB por un factor 0–1**. Por eso en idle los LEDs usan 15–22 % del color y suben a ~90–100 % cuando hay actividad (con `glow` como interpolador).

### Estados de GPU (LED Zotac)

| Estado | Detección | LED |
|---|---|---|
| `free` | `vram_mb < gpu_leds.free_vram_mb` y no activa | `gpu_leds.free_color` (default negro) |
| `loaded` | VRAM ≥ umbral y no activa | `gpu_leds.loaded_color` (azul tenue `12374F`) |
| `active` | entrada: `util ≥ active_util_pct` (10 %) o `power ≥ active_power_w` (150 W) sostenido `active_confirm_s` (2 s); se mantiene mientras `util ≥ active_util_exit_pct` (5 %) o `power ≥ active_power_w`, y hasta `hold_active_s` (5 s) después de dejar de estarlo | color térmico de **esa** GPU × `active_brightness` |

`free`/`loaded`/`active` se recalculan cada `poll_interval`; si `nvidia-smi` deja de responder, los datos GPU se mantienen 5 s y luego se limpian (los LEDs de GPU no quedan `active` colgados).

Las Zotac sólo tienen una zona y modos tipo Static/Breath/… (sin Direct por LED), por eso se manejan con color sólido + modo `Static`.

## Conceptos tomados de los plugins

- **Effects Plugin — efecto por zona + parámetros**: cada efecto tiene su propio set de parámetros (`speed`, `trail`, `period`) y se puede aplicar distinto por dispositivo. Acá se traduce en `strip_idle/active` y `rings_idle/active` con parámetros editables desde la WebUI.
- **Effects Plugin — Direct Mode y límites del hardware**: el plugin requiere Direct Mode y recomienda no tener dos fuentes (dos efectos) sobre la misma zona. Nuestro daemon es la única fuente; por eso existe el **modo manual** que pausa el envío de frames antes de conectar OpenRGB GUI/CLI.
- **Hardware Sync Plugin — sensores → color**: `Tmax`, `CPU Tctl` y la paleta `heat_stops` actúan como "hardware sync" simple; además se agrega la señal de actividad (util/VRAM) en vez de sólo temperatura.
- **Visual Map Plugin — mapa visual de LEDs**: la WebUI muestra una previsualización en vivo de la tira dibujada en **U** (tres tramos con sus colores reales) y de los 4 anillos, equivalente a un "LED map" para ver qué está pasando sin mirar el gabinete.
- **HTTP Hook Plugin**: control por HTTP sin SDK. En lugar de profiles de OpenRGB se expone una API JSON propia (`/api/state`, `/api/config`, `/api/manual`, `/api/profiles/...`) que usa la WebUI.
- **Scheduler Plugin**: idea futura de perfiles horarios (p.ej. LEDs más tenues de noche). No implementado.

## Ideas no implementadas (posibles extensiones)

- **Ambilight** (espejar pantalla) y **Audio Visualizer**: requieren captura de pantalla/audio; no están en el scope de este host headless.
- **Shaders / GLSL**: descartado por costo de cómputo y dependencias gráficas en el host.
- **Scheduler de perfiles**: ejecutar perfiles por horario (los perfiles ya existen en `/api/profiles` y en la WebUI).
- **Sync con reproducción de GPU**: distinguir *prefill* vs *decode* o modelos distintos por proceso (`nvidia-smi --query-compute-apps`) para color más rico por GPU; hoy el estado es `free/loaded/active` + temperatura.
- **Notificaciones / apagado**: atar el APM/suspensión o el botón del hub al Apagado (Aura suele ofrecer "shutdown mode").

## Notas de hardware / límites

- **Zona `Aura Mainboard` (1 LED)**: el firmware la reporta pero la ProArt B650-CREATOR no tiene LEDs RGB onboard (sólo Q-LED, FlashBack, 8-pin y LAN). Se deja negra.
- **Hub de fans**: 4 coolers comparten `pwm6` (`CHA_FAN4`) y no devuelven tach; la velocidad es de lazo abierto (config `curve`). Su ARGB se sincroniza con la mother manteniendo apretado el botón LED ~3 s (y Aura ON en BIOS).
- **Largo real de tira/anillos**: medidos: tira **46 LEDs** (U `[17, 12, 17]`) y **16 LEDs por anillo** (los 4 en espejo). Zonas OpenRGB configuradas en `[1, 0, 46, 16]` = 63 LEDs totales; ya no hay padding de 120.
- **OpenRGB 1.1 vs Pipeline**: con el release 1.1 el firmware `AULA3-AR32-0309` no mapea bien los headers ARGB (fixes en `1f90c15b` y `a3fd313e`, build pipeline `1.1+ git175`).
