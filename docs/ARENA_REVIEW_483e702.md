# Revisión externa Arena — n174u-reactive

- **SHA revisado:** `483e702d028ef8e46429f331c907b3848372e87d`
- **Rama de trabajo:** `arena/52272a61-n174u-reactive`
- **Fecha:** 2026-12-31
- **Alcance:** revisión estática + tests locales con mocks/tempfiles. No se accedió a LAN, producción ni hardware.
- **Entregable:** este informe; no incluye cambios de código ni deploy.

## status

Revisé el snapshot indicado; el árbol quedó limpio y los **6/6 tests locales pasan**.

**Veredicto:** el flujo básico existe, pero no puedo certificar los fixes ni la robustez: hay problemas P0 de seguridad/configuración y fallas concretas en fans, concurrencia y SDK.

No toqué `main`, no deployé y no accedié a la LAN/producción.

## verificacion_fixes

| Fix o claim | Estado | Evidencia |
|---|---|---|
| `HOME=/root` para OpenRGB | **PARCIAL** | `systemd/openrgb-server.service:7` sí define `Environment=HOME=/root`. La causa “sin HOME las zonas quedan en 0 LEDs” está en `README.md:27`, pero requiere ejecutar el AppImage y el hardware para confirmarla. |
| `SETCUSTOMMODE` al conectar | **PARCIAL** | `n174u-reactive.py:375-383` lo envía en cada conexión exitosa; `:236-238` usa el paquete 1100 sin payload, compatible con el protocolo ([1](https://github.com/CalcProgrammer1/OpenRGB/blob/master/NetworkProtocol.h)). Upstream `e5d3b762` contiene el cambio de `SetCustomMode` a aplicar `UpdateMode`, pero el daemon no lee el ACK y no verifiqué el binario `git175` ni el efecto en Aura. |
| Frame de 361 LEDs por defecto | **CONFIRMADO estático** | `config.json:10-11` fija `device_index=2` y `leds_zone=120`; `n174u-reactive.py:564` arma `1 + 3×120 = 361`. `tests/test_logic.py:73-81` lo comprueba. El mapeo real del dispositivo 2 y las zonas requiere hardware. |
| Fans `pwm6`/`pwm2`, curva y boost | **PARCIAL** | `config.json:42-49` y `n174u-reactive.py:408-458` implementan la curva y el boost. Hay errores de temporización, writes no verificados y sensores obsoletos descriptos abajo; no validé RPM ni comportamiento real. |
| Restaurar fans con SIGTERM + `ExecStopPost` | **PARCIAL** | `n174u-reactive.py:713-716,839-848`, `systemd/n174u-reactive.service:11` y `restore_fans.sh:3-6` contienen el camino normal. El script está hardcodeado a canales 6/2 y no cubre SIGKILL/power loss. |
| Manual pausa LEDs reactivos, fans siguen | **PARCIAL** | `n174u-reactive.py:693-710` saltea frames y actualizaciones de GPU, y los fans siguen. Pero `_ensure_or` sigue ejecutándose (`:684`) y el worker CLI puede tener jobs pendientes (`:257-270`); no es aislamiento completo del SDK. |
| Config atómica y recarga en caliente | **REFUTADO** | `n174u-reactive.py:346-365` sólo es atómico para un escritor; `:675-705` captura la config antigua para `poll_interval`/`fps`. Reproduje ocho llamadas concurrentes a `update_config`: errores de `.tmp` y disco/memoria divergentes. |
| Handshake ORGB, `drain()` y reconexión | **PARCIAL** | `n174u-reactive.py:185-238` implementa el handshake v6 habitual y el layout de UpdateLEDs coincide con la documentación ([5](https://github.com/CalcProgrammer1/OpenRGB/blob/master/Documentation/OpenRGBSDK.md)). `drain()` descarta paquetes sin interpretar ACK; en manual no hay frames para detectar cierre del server. No hay fallback para servidor protocolo 0. |
| `nvidia-smi`: N/A, coma decimal y GPU faltante | **REFUTADO** | `n174u-reactive.py:109-133` descarta toda la fila si un campo es `[N/A]`. Probes locales: coma decimal entre comillas → GPU omitida; coma decimal sin comillas → valores asignados incorrectamente. GPU faltante deja datos previos por `poll_sensors` (`:601-627`). |
| Efectos, `glow` y `anim_origin` | **PARCIAL** | `n174u-reactive.py:532-564` hace crossfade de `glow`; hay guards para `n<=1` y denominadores (`:477,482,492-506`). Pero `anim_origin` es absoluto (`:466,518`) y cambiar velocidad/período/efecto en caliente produce saltos de fase. |
| Commits Aura `1f90c15b` y `a3fd313e` | **PARCIAL** | Los commits upstream existen y modifican el mapeo de canales Aura. No verifiqué que el AppImage `1.1+ git175` instalado contenga exactamente esos commits ni el resultado en el ProArt. |
| Claims de producción y mapeo hardware | **NECESITA EVIDENCIA** | `README.md:33-39,125-126` y `docs/EFFECTS.md:76-81` describen behavior validado, pero esta revisión no tuvo acceso a fans, HID, GPUs ni al server real. |

## findings

| Severidad | Área | Archivo:línea | Problema | Propuesta concreta |
|---|---|---|---|---|
| **Alta** | Seguridad F01 | `n174u-reactive.py:312-365,791-805` | `manual_flag` es una ruta arbitraria editable por API; el servicio corre como root y `/api/manual` hace `touch`/`unlink` sin confinamiento. Se puede borrar cualquier archivo accesible para root. | Quitar `manual_flag` de la config remota; fijar una ruta bajo un directorio root-owned, rechazar symlinks y tipos inválidos. Añadir token y bind localhost por defecto. |
| **Alta** | Config F02 | `n174u-reactive.py:312-344,461-565,674-711` | No valida NaN/Inf, tipos, rangos ni todas las claves internas. Reproduje `brightness=NaN` aceptado y luego `ValueError` en `frame_colors`; `leds_zone=inf` lanza `OverflowError`. | Schema completo con tipos y rangos, `math.isfinite`, `json.dumps(..., allow_nan=False)`, validación también al arrancar y rollback si la aplicación falla. |
| **Alta** | Concurrencia F03 | `n174u-reactive.py:309-365,532-564,629-670` | Mismo `.tmp` para writers concurrentes y sin snapshot consistente de `cfg`, `gpus`, `gpu_state` y previews. Reproduje disco `fps=17` vs memoria `fps=11`. | `threading.Lock` para mutate/apply, tempfile único + `fsync` + `os.replace`, y un snapshot inmutable para handlers/loop. |
| **Alta** | SDK/concurrencia F04 | `n174u-reactive.py:209-238,360-364,566-576` | El handler puede cerrar el socket mientras el loop está enviando; si queda `sock=None`, `send_frame` lanza `AttributeError` no capturado. | Un único dueño del socket o lock alrededor de connect/send/close; propagar cambios de endpoint por queue y captura de todos los errores de conexión. |
| **Media** | Hot reload F05 | `n174u-reactive.py:149-153,245-265,358-364,675-705` | `run` conserva la config inicial: `fps` y `poll_interval` no se aplican. Al cambiar host/port no se actualizan `OpenRGBClient` ni `GpuLedWorker`; `device_index` y `leds_zone` tampoco se reaplican inmediatamente. | Actualizar clientes/worker bajo lock, recalcular schedulers al cambiar config y marcar explícitamente `web.*`/mapeo de dispositivos como “requiere reinicio”. |
| **Media** | SDK F06 | `n174u-reactive.py:177-238,368-389,566-576` | Los ACK v6 con status se descartan; `last_frame_ts` indica sólo `sendall`, no éxito en hardware. También se ignoran device-list updates y errores de modo. | Parsear paquetes, correlacionar ACK por packet ID, registrar status, acotar `drain()` y hacer health-check periódico sin reenviar frames innecesarios. |
| **Media** | Manual F07 | `n174u-reactive.py:257-270,368-389,682-710` | En manual todavía se conecta y reafirma modo; jobs CLI pendientes continúan. Si el server muere en manual, la conexión obsoleta no se detecta y los reintentos pueden bloquear fans. | En manual cerrar/no abrir SDK y vaciar pending; al salir, reconectar y enviar `SETCUSTOMMODE`. Health-check sin cambiar modo. |
| **Media** | Fans F08 | `n174u-reactive.py:408-432,674-711` | `update_fans` usa `prev_t`, actualizado en cada frame. Con poll=1 s/fps=10, `dt≈0.1 s`: la bajada suave es aproximadamente 10× más lenta que la configurada. | Usar `last_fan_t` independiente, inicializado en `__init__` y actualizado después de cada `update_fans`. |
| **Media** | Fans F09 | `n174u-reactive.py:392-458` | `write_sysfs` puede fallar, pero `case_applied` y `cpu_boost_on` se marcan aplicados; no hay retry ni readback. Reproduje ambos estados marcados pese a dos writes fallidos. | Actualizar estado sólo si el write tiene éxito; reintentar y, si `enable=1` quedó activo sin PWM, restaurar auto o dejar alerta. |
| **Media** | Fans/restore F10 | `n174u-reactive.py:399-458`; `restore_fans.sh:3-6`; `systemd/n174u-reactive.service:11` | Cambiar `case_pwm`/`cpu_pwm` en caliente no transiciona canales viejo/nuevo. `restore_fans.sh` siempre usa 6/2, ignorando la config. | Registrar canales efectivamente manejados, restaurar el viejo al cambiar config y generar la restauración desde la misma config validada. |
| **Media** | Sensores F11 | `n174u-reactive.py:599-627,408-449,532-539` | Si `nvidia-smi` falla o una GPU falta, se conservan GPUs/estados previos; una GPU ausente puede mantener boost/glow activo indefinidamente. No hay freshness ni fail-safe. | Devolver unavailable/stale por GPU, podar estados ausentes y definir comportamiento seguro de fans/LEDs ante pérdida de sensores. |
| **Media** | `nvidia-smi` F12 | `n174u-reactive.py:109-133` | Una sola métrica `[N/A]` elimina la GPU; el split por coma no soporta comas decimales y acepta valores no finitos. | Usar `csv.reader`, exigir cinco campos, aceptar `None` por campo, rechazar NaN/Inf y normalizar coma decimal sólo de forma con control de ambigüedad. |
| **Media** | GPU LEDs F13 | `n174u-reactive.py:251-270,579-596` | La cola coalescea pendientes por GPU y serializa, pero no hay debounce del job en vuelo, retry si CLI falla ni chequeo del return code. `gpu_led_last` se marca antes del éxito y se asume índice OpenRGB = índice NVIDIA. | Debounce/umbral de color, revisar return code y reintentar, validar mapping por nombre/PCI y clearing en manual. Para SDK, evaluar `UpdateMode` con mode raw; no reemplazar ciegamente por UpdateLEDs en Zotac. |
| **Media** | Actividad GPU F14 | `n174u-reactive.py:611-627,443-449` | Una muestra util≥10 % **o** power≥150 W activa inmediatamente; no hay histeresis de entrada/salida. El umbral 150 W mitiga el rango 80–130 W mencionado, pero no spikes ni otros workloads. | Requiere 2–3 muestras y deadbands separados de entrada/salida; considerar util como señal principal y potencia como secundaria. |
| **Media** | Efectos F15 | `n174u-reactive.py:461-530,674-710` | `anim_origin` absoluto produce saltos al cambiar speed, período, efecto o al reconectar tras mucho tiempo. El crossfade de `glow` no evita saltos al editar la config. | Phase accumulators por efecto, preservando fase al cambiar parámetros; crossfade opcional al cambiar efecto/config. |
| **Media** | Efectos/config F16 | `n174u-reactive.py:64-72,136-144,325-341,461-565`; `web/app.js:344-354` | `heat_stops` no se ordena ni valida finitud/duplicados; `leds_zone` puede ser 0/negativo/fraccionario. Con una sola LED, el preview JS divide por cero al calcular el gradiente. | Ordenar/validar stops, limitar `leds_zone` a un rango real, validar config inicial y usar color sólido si `strip.length <= 1`. |
| **Media** | WebUI/XSS F17 | `n174u-reactive.py:312-344,589-595`; `web/app.js:312-340`; `web/index.html:1-9` | `free_color`/`loaded_color` no se validan y `g.led` llega a `innerHTML` en `title` y `style`; hay una vía de XSS desde API/config. No hay CSP. | Validar HEX estricto, construir cards con DOM/`textContent` y agregar CSP con `script-src 'self'` y `frame-ancestors 'none'`. |
| **Media** | HTTP F18 | `n174u-reactive.py:776-807,810-821` | Body sin límite, `bool("false") == True`, body no objeto puede lanzar excepciones y no se valida Content-Type/Origin. Esto facilita DoS y CSRF/simple POST. | Límite de bytes, timeouts, object/bool estricto, Content-Type y Origin/Host checks; token opcional y manejo 400/413. |
| **Media** | Exposición F19 | `systemd/openrgb-server.service:9`; `config.json:6`; `n174u-reactive.py:810-816` | SDK y WebUI escuchan en `0.0.0.0` sin auth; el SDK permite control de dispositivos RGB de la LAN. | Bind localhost por defecto; para GUI remota usar Tailscale/firewall o proxy con token. |
| **Media** | Rendimiento F20 | `n174u-reactive.py:185-238,566-572,674-711` | Se envían siempre 361 LEDs, sin diff ni backpressure. TCP son ~1466 B/frame (~14.7 kB/s a 10 fps), pero `sendall` puede bloquear hasta 5 s y `nvidia-smi` hasta 4 s, retrasando fans. | Skip de frames idénticos/por zona, coalescing y FPS adaptativo según ACK/latencia; writer acotado y polling de sensores fuera del loop crítico. |
| **Baja** | UX/accesibilidad F21 | `web/index.html:25-30`; `web/style.css:79-91,190-246` | Tabs sin ARIA/keyboard arrows, focus inconsistente, delete buttons sin nombre accesible y tabs sin overflow en pantallas angostas. `--dim` sobre `--panel2` da ~4.09:1. | ARIA tabs, `aria-label`, focus-visible en todos los controles, `overflow-x:auto` y contraste mínimo 4.5:1. |
| **Baja** | UX/estado F22 | `web/app.js:274-303,344-361,412-420`; `n174u-reactive.py:664-669` | “En vivo” puede significar sólo respuesta HTTP o TCP enviado; no muestra ACK/stale/sensores. Errores de config aparecen sólo después del POST y no se indican cambios que requieren reinicio. | Usar `last_frame_age_s` y un timestamp/error de sensores; timeout de fetch, validación previa y mensaje “guardado / requiere reinicio”. |
| **Baja** | Tests F23 | `tests/test_logic.py:32-81` | Sólo seis tests de funciones puras; no cubren config, HTTP, sockets, fans, sensores ni concurrencia. | Fakes de sysfs, `nvidia-smi`, servidor ORGB en loopback y HTTP en puerto efímero; ver detalle en `next`. |
| **Baja** | Docs F24 | `README.md:24-28,79-95,139-149`; `docs/ARENA_REVIEW_PROMPT.md:8`; `docs/EFFECTS.md:76-81` | La docs afirma recarga completa y endpoint reconector que el código no cumple; el prompt tiene HEAD antiguo y la instalación no pinnea el AppImage ni valida dispositivos. | Corregir docs junto con el código, pinnear SHA/SHA256 del AppImage y agregar instalación, permisos, restore y pruebas sin hardware. |

### Notas de seguridad complementarias

- **Path traversal:** no encontré traversal remoto exploitable en `_send_file`: `do_GET` sólo sirve `index.html`, `style.css` y `app.js`, y rechaza `..`/rutas absolutas (`n174u-reactive.py:736-765`). Un symlink local sería otro escenario, no una ruta HTTP abierta.
- **Permisos locales del flag:** con la instalación documentada root-owned y `/opt/n174u-reactive` no writable por otros usuarios, un usuario local no root normalmente no puede togglearlo. El riesgo local aparece si el directorio es writable o `manual_flag` apunta a otra ubicación; el API root sí permite la operación remota.

## ux_prioritizada

1. **Validación antes de guardar + indicación de reinicio — esfuerzo bajo.** `checkValidity()`/valores finitos antes de `collectConfig`, disable del botón mientras guarda y mensaje “Guardado” vs “requiere reinicio”. Evita enviar `null` desde inputs vacíos y errores tardíos.
2. **Estado real de conexión y preview — esfuerzo bajo.** Mostrar `TCP enviado / ACK ok / stale / manual`, usar el `last_frame_age_s` ya existente y agregar timestamp de sensores. Guardar el gradiente cuando `strip.length <= 1`.
3. **Accesibilidad mínima — esfuerzo bajo.** ARIA para tabs, flechas de teclado, labels de eliminar y focus-visible general; corregir contraste y overflow de tabs.

## features_propuestas

| Idea | Valor | Esfuerzo |
|---|---|---|
| Perfiles/presets exportables e importables con rollback | Alto | Medio |
| Scheduler de perfiles por horario local | Medio | Medio |
| Medir largo real de tira/anillos y mapa por anillo | Alto | Medio |
| Watchdog de fans independiente del daemon | Alto | Medio |
| Mapping GPUs por PCI/nombre OpenRGB en vez de índice | Medio | Medio |
| Telemetría SDK + diff de frames/FPS adaptativo | Alto | Medio |
| Token opcional, CSP y bind localhost configurable | Alto | Bajo |
| Sync por compute apps/prefill/decode de GPU | Medio | Alto |
| Integración con shutdown/suspensión | Medio | Medio |
| Ambilight/audio visualizer | Bajo | Alto |

## next

1. **P0 — seguridad y config:** F01/F02/F03/F18; confinamiento del flag, schema estricto, lock y tests de writers concurrentes.
2. **P0 — seguridad de fans:** F08–F12/F14; `last_fan_t`, writes verificados, restore por canales y fail-safe ante sensores faltantes.
3. **P1 — SDK:** F04–F07/F13/F20; dueño único del socket, ACK, manual/reconexión, endpoint y debounce CLI; primero fake server, después hardware.
4. **P1 — hot reload/efectos:** F05/F15/F16; snapshots inmutables, schedulers recalculados y phase accumulators.
5. **P2 — WebUI:** F17/F21/F22; XSS/CSP, validación previa y estado real de conexión.
6. **P2 — tests/docs y validación hardware:** F23/F24; ampliar fakes y documentación antes de cualquier deploy.

### Tests faltantes y strategy sin hardware

- **Config:** cases NaN/Inf, tipos incorrectos, secciones internas faltantes, stops desordenados/duplicados, `leds_zone` 0/1/negativo y writers concurrentes con tempdir.
- **`nvidia-smi`:** mock de `subprocess.check_output` con valores normales, `[N/A]` por campo, coma decimal quoted/unquoted, GPU faltante, timeout y valores no finitos.
- **Sysfs/fans:** árbol hwmon temporal o inyección de root; writes fallidos, cambio de canales, SIGTERM, `ExecStopPost` y pérdida de sensores.
- **HTTP:** `ThreadingHTTPServer` en `127.0.0.1:0` con daemon fake; JSON inválido, body grande, tipos incorrectos, path traversal y POST concurrentes.
- **ORGB:** fake TCP server en loopback o `socket.socketpair`; handshake v5/v6, paquetes fragmentados, ACK con error, cierre durante manual, reconexión y `SETCUSTOMMODE` en cada reconnect.
- **Efectos:** n=0/1/2/120, stops inválidos, phase continuity al cambiar parámetros y extremos de `glow`.

## diff_propuesto (referencia, no aplicado)

El informe describe los cambios por finding. Este es el diff mínimo de referencia para el defecto de temporización de fans; requiere inicializar y actualizar `last_fan_t` en el ciclo de fans:

```diff
# n174u-reactive.py — referencia, no patch aplicado
-        dt = max(0.05, now - self.prev_t)
+        dt = max(0.05, now - self.last_fan_t)
+        self.last_fan_t = now
```

Para F01/F18, el cambio conceptual es rechazar `manual_flag` editable y exigir `enabled` boolean antes de cualquier `touch`/`unlink`; para F02/F03, validar y serializar la config antes del `os.replace`. No se aplicó ningún diff de código.

## confidence

| Bloque | Confianza |
|---|---|
| Fixes y referencias estáticas | **Alta** |
| Config y concurrencia, con reproducciones locales | **Alta** |
| Protocolo ORGB y reconexión | **Media** — documentación/upstream, sin server `git175` real |
| Fans y sensores | **Media** — fakes, sin sysfs/hardware |
| Rendimiento | **Media** — cálculos, sin measurements de HID/CPU |
| Seguridad | **Alta** en las rutas de código; no ejecuté el borrado destructivo |
| UX | **Media** — revisión estática, sin auditoría en navegador real |
| Hardware/producción | **Baja** — no verificado |

## Verified

- **SHA revisado:** `483e702d028ef8e46429f331c907b3848372e87d`.
- **Rama:** `arena/52272a61-n174u-reactive`; el `origin/main` local también apuntaba a ese SHA. El checkout está grafted/shallow, así que no verifiqué el historial de los “fixes recientes”.
- **Ejecutado:** `PYTHONDONTWRITEBYTECODE=1 python3 tests/test_logic.py` → 6 tests OK; probes locales con mocks/tempfiles para config, concurrencia, parser, fans y socket.
- **Evidencia local relevante:** ocho `update_config` concurrentes produjeron errores de `config.json.tmp` y disco/memoria divergentes; con poll=1 s y fps=10, el probe de fans obtuvo `case_smooth=79.85` con `dt=0.1`, frente a `78.5` si se usara el intervalo real de 1 s.
- **No verifiqué:** fans/RPM/PWM reales, Aura/HID, OpenRGB AppImage `git175`, LEDs Zotac, salida real de `nvidia-smi`, comportamiento en LAN, power loss/SIGKILL y renderizado en navegador. No hubo cambios de código ni deploy al momento de redactar este informe.
