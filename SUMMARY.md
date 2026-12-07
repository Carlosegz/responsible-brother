# Resumen de implementación

## Objetivo

Bloquear automáticamente el proyector (`34:5E:08:51:DA:82`) cuando el proyector
y la tablet (`9C:58:84:AB:A9:84`) estén conectados al mismo tiempo. El bloqueo
dura 2 horas y puede levantarse manualmente por el resto del día. Todo queda
auditado en SQLite y visible en un dashboard con gráficos.

## Resultado

Implementación terminada en `D:\Documentos\Fast_AI_Local\MAC_Restriction`:

- Scheduler cada 30 minutos.
- Expiración automática cada 30 segundos (para respetar las 2 horas).
- Bloqueo real mediante **MAC Authentication** del router en modo **Deny**.
- Restauración del modo previo al desbloquear.
- Desbloqueo manual con supresión hasta medianoche.
- Base de datos `data/audit.db`.
- Dashboard Flask con Chart.js, PIN y auditoría de actores.
- Scripts CLI de bloqueo, desbloqueo, diagnóstico y smoke test.
- Pruebas unitarias (14/14).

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
   - Crea una supresión hasta la medianoche local.
   - Registra actor, IP, MAC y user-agent.
5. Si no hay bloqueo activo y se pulsa el botón, se registra una excepción
   `manual_skip` y se suprime la automatización hasta mañana. En ese caso no se
   toca MAC Authentication.
6. Si el modo de MAC Authentication está en **Allow**, la automatización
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
- Estado de dispositivos, bloqueo activo, tiempo restante y excepción del día.
- Tres gráficos: eventos por día, motivos de desbloqueo y desbloqueos por actor.
- Tablas de bloqueos recientes y auditoría.
- Botón **Levantar bloqueo por hoy** con nombre y motivo.
- La acción del dashboard llama al mismo servicio que `scripts/unblock_day.py`.

## Pruebas realizadas

| Prueba | Resultado |
|---|---|
| `python -m unittest discover -s tests -v` | 14/14 OK |
| Login real al router y lectura de clientes | OK |
| Lectura de reglas parentales | OK, 4 originales intactas |
| MAC Authentication: Deny + agregar teléfono de prueba | OK, ping inalcanzable |
| MAC Authentication: quitar MAC + restaurar Disable | OK, modo 0 y lista vacía |
| Configuración desde página 2.4 GHz bloqueando cliente 5 GHz | OK (configuración global) |
| E2E del servicio: bloqueo, BD, desbloqueo manual | OK |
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
tests/test_service.py       Pruebas unitarias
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

Para levantar el bloqueo por hoy:

```powershell
python scripts/unblock_day.py --actor "Nombre" --reason "Motivo"
```

## Notas

- La MAC de la tablet se infirió de la lista original de dos dispositivos. Si no
  corresponde, se cambia en `config.yaml`.
- `mac_auth.ssid_index: 0` corresponde a `ZAGU` / `ZAGU-5GHz`.
- El PC debe estar encendido para que el scheduler funcione.
- Si se expone el dashboard fuera de la LAN, usar HTTPS/VPN y cambiar el PIN.
- Las advertencias `InsecureRequestWarning` son esperadas por el certificado
  autofirmado del router y no afectan el funcionamiento.
