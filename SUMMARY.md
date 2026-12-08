# Resumen de implementación

## Objetivo

Bloquear automáticamente el proyector (`34:5E:08:51:DA:82`) cuando el proyector
y la tablet (`D6:17:FF:D1:DB:C4`) estén conectados al mismo tiempo. El bloqueo
dura 2 horas y puede levantarse manualmente por minutos o por el resto del día. Todo queda
auditado en SQLite y visible en un dashboard con gráficos.

## Resultado

Implementación terminada en `D:\Documentos\Fast_AI_Local\MAC_Restriction`:

- Scheduler cada 30 minutos.
- Expiración automática cada 30 segundos (para respetar las 2 horas).
- Bloqueo real mediante **MAC Authentication** del router en modo **Deny**.
- Botón **Bloquear ahora** con duración en minutos o resto del día.
- Botón **Levantar bloqueo** con duración en minutos o resto del día.
- Restauración del modo previo al desbloquear.
- Desbloqueo manual con supresión temporal o hasta medianoche.
- Base de datos `data/audit.db`.
- Dashboard Flask con Chart.js, PIN y auditoría de actores.
- Scripts CLI de bloqueo, desbloqueo, diagnóstico y smoke test.
- Pruebas unitarias (29/29).

## Hallazgos técnicos importantes

### 1. El 403 de `sec-*.cgi` era un falso positivo

Las rutas `sec-parental.cgi`, `sec-macfilter.cgi` y `sec-urlfilter.cgi` no
existen en este firmware. `mini_httpd` devuelve el mismo 403 para cualquier CGI
inexistente. La página real de control parental es `controlparental.cgi`, que sí
funciona. Las 4 reglas parentales originales del usuario siguen intactas.

### 2. Control Parental tiene un límite práctico de 4 reglas

Al agregar una regla en el índice 5, la página la mostraba y `currentCount`
subía a 5, pero el router no la aplicaba: el teléfono seguía respondiendo. Las
reglas en los índices 1–4 sí se aplicaban. Por eso **no se usó Control Parental
para la automatización**.

Además, el formulario de Control Parental usa `CAEntry` como índice 0-based y
no contempla huecos al eliminar reglas. Durante las pruebas se perdieron dos
reglas originales; fueron restauradas con el cliente corregido y verificadas.
El cliente ahora elige el primer índice libre y comprueba que el total aumente
antes de aceptar una regla nueva. Estado final: 4 reglas originales intactas.

| Índice | Nombre | MAC | Días | Horario |
|---|---|---|---|---|
| 1 | `Dom-Jue_22-24` | `9C:58:84:AB:A9:84` | Dom, Lun, Mar, Mié, Jue | 22:00–23:59 |
| 2 | `Dom_Jue_2223_V2` | `34:5E:08:51:DA:82` | Dom, Lun, Mar, Mié, Jue | 22:00–23:59 |
| 3 | `Fri_Sat_2359` | `34:5E:08:51:DA:82` | Vie, Sáb | 23:00–23:59 |
| 4 | `Fri_Sat_2359_V2` | `9C:58:84:AB:A9:84` | Vie, Sáb | 23:00–23:59 |

### 3. MAC Authentication es el mecanismo que sí funciona

El orden correcto es:

1. Cambiar el modo a **Deny**.
2. Agregar la MAC a la lista Deny.

Si se agrega la MAC estando en Disable y luego se cambia a Deny, la MAC queda
en una lista que no se aplica. Siguiendo el orden correcto, el teléfono de
prueba quedó inalcanzable.

La configuración es **global para 2.4 GHz y 5 GHz**: al aplicarla desde la
página de 2.4 GHz, el teléfono conectado en 5 GHz también quedó bloqueado. Por
eso la automatización usa una sola configuración de MAC Authentication y cubre
ambas bandas.

### 4. Corrección del error “No se pudo leer el modo de MAC Authentication”

Se encontraron dos causas que se refuerzan entre sí:

1. **El router solo admite una sesión activa.** Si otro proceso inicia sesión
   (un script, otra instancia o el portal abierto en el navegador), la sesión
   anterior recibe HTTP 200 con una página de 385 bytes que redirige a
   `logIn_soporte.cgi`. El código anterior intentaba leer `FltMacMode0` de esa
   página y fallaba.
2. **El router cierra la conexión TLS sin `close_notify`.** `urllib3` puede
   lanzar un error al leer el último bloque aunque la respuesta haya llegado
   completa. Además, el campo `FltMacMode0` está al byte ~8.552 de una página de
   11.729 bytes; si se pierde el último bloque, el campo queda fuera.

Correcciones aplicadas en `app/router.py`:

- Lectura por streaming que conserva todo el cuerpo recibido aunque el cierre
  TLS lance un error.
- Detección de la página `logIn_soporte.cgi` y **reautenticación automática**
  antes de reintentar la petición.
- Lock reentrante para serializar el acceso del scheduler y del dashboard al
  router.
- Parseo flexible de `FltMacMode0` (orden de atributos, comillas y radio marcado
  como respaldo) con reintentos y mensaje de diagnóstico con el tamaño recibido.
- Reintento de la lista de MACs cuando la página llega incompleta.

Resultado verificado con el router real: bloqueo manual de 10 minutos, robo de
sesión entre bloqueo y desbloqueo, reautenticación automática y restauración a
`mode=0` con la lista Deny vacía.

## Lógica implementada

1. Cada 30 minutos se consultan los clientes de 2.4 GHz y 5 GHz.
2. Si proyector y tablet están conectados:
   - Si no hay bloqueo activo, no hay supresión para hoy y no hay cooldown,
     se activa Deny y se agrega la MAC del proyector.
   - Se guarda en el bloqueo el modo previo de MAC Authentication y si se
     cambió, para restaurarlo después.
   - Se registra `started_at` y `planned_end_at = +2 h`.
3. Cada 30 segundos se revisan expiraciones:
   - Al cumplirse 2 horas se quita la MAC de la lista Deny.
   - Se restaura el modo anterior (normalmente Disable).
   - Se registra el desbloqueo automático.
   - Se deja un cooldown de 30 minutos antes de permitir otro bloqueo.
4. Desbloqueo manual:
   - Quita la MAC de la lista Deny.
   - Restaura el modo anterior.
   - Cierra el bloqueo activo (si existe).
   - Crea una supresión por minutos o hasta la medianoche local.
   - Registra actor, IP, MAC y user-agent.
5. Bloqueo manual:
   - Consulta la conectividad actual y solo permite si ambos equipos están
     conectados.
   - Activa Deny y agrega la MAC.
   - Registra la duración elegida (minutos o resto del día).
   - Al terminar, se quita la MAC y se restaura el modo anterior.
6. Si no hay bloqueo activo y se pulsa el botón de desbloqueo, se registra una
   excepción `manual_skip` y se pausa la automatización por el tiempo elegido.
7. Si el modo de MAC Authentication está en **Allow**, la automatización
   rechaza la operación para no invertir la política de acceso.

## Base de datos

`data/audit.db`:

- `blocks`: MAC, dispositivo, inicio, fin previsto, fin real, motivo, trigger y
  `router_state` (modo previo de MAC Authentication).
- `events`: `block`, `unblock`, `manual_skip`, actor, IP, MAC, user-agent y
  fuente (`scheduler`, `dashboard`, `script`).
- `suppressions`: fecha local, hasta cuándo, actor y motivo.
- `state`: última verificación, último error, cooldown y estado del scheduler.

## Dashboard

- URL: `http://localhost:8080`
- PIN inicial: `795522` (configurable en `.env` como `DASHBOARD_PIN`).
- Estado de dispositivos, bloqueo activo, tiempo restante y pausa activa.
- Tres gráficos: eventos por día, motivos de desbloqueo y desbloqueos por actor.
- Tablas de bloqueos recientes y auditoría.
- Botón **Bloquear proyector** con duración en minutos o resto del día.
- Botón **Levantar bloqueo** con duración en minutos o resto del día.
- El diálogo de bloqueo consulta la conectividad en vivo y deshabilita la
  confirmación si falta proyector o tablet.
- La acción del dashboard llama al mismo servicio que los scripts.

## Pruebas realizadas

| Prueba | Resultado |
|---|---|
| `python -m unittest discover -s tests -v` | 29/29 OK |
| Login real al router y lectura de clientes | OK |
| Lectura de MAC Authentication con sesión reemplazada | OK, reautentica solo |
| Lectura tolerante al cierre TLS abrupto | OK, conserva el cuerpo completo |
| Bloqueo manual real del proyector por 10 minutos | OK, Deny + MAC correcta |
| Desbloqueo real tras robo de sesión | OK, modo 0 y lista Deny vacía |
| Lectura de reglas parentales | OK, 4 originales intactas |
| MAC Authentication: Deny + agregar teléfono de prueba | OK, ping inalcanzable |
| MAC Authentication: quitar MAC + restaurar Disable | OK, modo 0 y lista vacía |
| Configuración desde página 2.4 GHz bloqueando cliente 5 GHz | OK (configuración global) |
| E2E del servicio: bloqueo, BD, desbloqueo manual | OK |
| API `/api/block-now` con duración de 30 minutos | OK |
| API `/api/unblock` con pausa de 15 minutos | OK |
| UI: dos acciones, selector de duración y conectividad en vivo | OK, sin errores JS |
| `check_now.py --dry-run` | OK |
| Dashboard en navegador, login por PIN y gráficos | OK, sin errores JS |

El teléfono de prueba fue bloqueado durante la prueba y quedó desconectado de
la WiFi al terminar; el router quedó limpio (`mode=0`, lista Deny vacía), por lo
que puede reconectarse manualmente cuando se desee.

## Archivos principales

```
config.yaml                 Configuración de dispositivos, tiempos y SSID
.env                        Credenciales y PIN (ignorado por git)
requirements.txt            Dependencias
run.py                      Dashboard + scheduler
app/config.py               Carga y validación
app/router.py               Cliente del portal y MAC Authentication
app/db.py                   SQLite y consultas de auditoría
app/service.py              Lógica de bloqueo/desbloqueo
app/scheduler.py            Planificador
app/web.py                  Flask, API y autenticación por PIN
app/templates/              Dashboard y login
app/static/                 CSS, JS y Chart.js local
scripts/                    Scripts CLI
tests/test_service.py       Pruebas de la lógica de automatización
tests/test_router.py        Pruebas del cliente y recuperación de sesión
README.md                   Guía de uso
SUMMARY.md                  Este resumen
```

## Cómo ejecutar

```powershell
python run.py
```

Para probar sin bloquear:

```powershell
python scripts/check_now.py --dry-run
```

Para levantar el bloqueo, por ejemplo 45 minutos:

```powershell
python scripts/unblock_day.py --actor "Nombre" --reason "Motivo" --minutes 45
```

## Notas

- La MAC de la tablet está en `config.yaml`; si cambia el equipo, se actualiza
  ahí.
- `mac_auth.ssid_index: 0` corresponde a `ZAGU` / `ZAGU-5GHz`.
- El portal admite una sola sesión. Si otro proceso o el navegador inicia
  sesión, el cliente detecta la página de reemplazo y se reautentica solo.
- El cierre TLS abrupto del router se tolera al leer las respuestas.
- El PC debe estar encendido para que el scheduler funcione.
- Si se expone el dashboard fuera de la LAN, usar HTTPS/VPN y cambiar el PIN.
- Las advertencias `InsecureRequestWarning` son esperadas por el certificado
  autofirmado del router y no afectan el funcionamiento.
