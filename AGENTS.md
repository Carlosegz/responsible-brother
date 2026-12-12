# AGENTS.md

## Qué es y para qué sirve

Aplicación local en Python (Flask + SQLite + waitress) para gestionar el tiempo
de pantalla de varios dispositivos en una red MitraStar. El bloqueo real se hace
con **MAC Authentication del router en modo Deny**; la app no usa ni modifica el
Control Parental del router. El PC que ejecuta `run.py` es parte del sistema: si
se apaga, el router conserva las MACs en Deny.

Funciones actuales:

- Registro de dispositivos en SQLite con alta manual o descubrimiento desde los
  clientes y el mapa de red del router.
- Bloqueo automático opcional del objetivo cuando los dispositivos monitoreados
  están conectados.
- Desbloqueo inmediato del bloqueo automático del objetivo cuando un
  dispositivo monitoreado distinto del objetivo (la tablet) se desconecta. Los
  bloqueos manuales conservan su hora de fin.
- Bloqueo y desbloqueo manual por dispositivo o por selección múltiple, sin
  depender del proyector ni de la regla automática.
- Edición de cada bloqueo activo (minutos, resto del día, fecha/hora exacta,
  terminar ahora) y programación del desbloqueo.
- Supresión temporal **por dispositivo** y auditoría de actores.
- Reglas parentales propias, incluyendo creación rápida para varios dispositivos
  a la vez, días/horario, rangos nocturnos, `24:00`, omitir hoy y estadísticas.
- Actualización manual o automática de la MAC de cualquier dispositivo, con
  candidatos por nombre, historial y estadísticas. La tablet se actualiza sola
  durante el chequeo si aparece conectada con un nombre que contenga `ipad` o
  `johan`.
- Configuración interactiva desde la web: automatización, tiempos, zona horaria,
  objetivo, monitoreados y conexión al router se aplican en caliente.
- Dashboard con PIN en cinco pestañas: Resumen, Dispositivos, Control parental,
  MAC e historial y Configuración. La pantalla de acceso muestra sin PIN los
  dispositivos bloqueados y la agenda de bloqueos/desbloqueos del día.

## Puesta en marcha y comandos

Requisitos: Python 3.11+ (probado con 3.13) y `tzdata` en Windows.

```powershell
.\setup.ps1                  # crea .venv e instala requirements.txt
Copy-Item .env.example .env  # solo la primera vez; completar ROUTER_PASSWORD
python run.py                # waitress en :8080 + scheduler
```

- `start.bat` usa `.venv` si existe.
- El PIN se lee de `DASHBOARD_PIN`; si está vacío, el dashboard queda sin auth
  (solo para pruebas locales). No publiques el puerto fuera de la LAN.
- `python run.py` ejecuta un chequeo real inmediato al arrancar
  (`run_immediately`): puede bloquear el proyector. No lo inicies "solo para
  mirar" si no quieres ese efecto.

Verificación:

```powershell
python -m unittest discover -s tests -v
python -m unittest tests.test_service.AutomationServiceTests.test_blocks_when_both_connected -v
node --check app/static/js/dashboard.js
python -m compileall -q app tests scripts run.py
python scripts/check_now.py --dry-run   # lee el router, no bloquea
```

No hay lint, typecheck, build de frontend ni CI. El frontend es HTML/Jinja, CSS
y JS vanilla; Chart.js está vendorizado. El runner es `unittest`; `pytest` no
está configurado. La suite usa `FakeRouter` y bases temporales/en memoria, no
toca el router ni `data/audit.db`. Pero los tests importan `load_app_config()`,
así que necesitan `config.yaml` válido y `.env` con `ROUTER_PASSWORD`.

## Arquitectura

```text
run.py -> app.bootstrap.build_context()
              -> Database.init_schema()       SQLite + migraciones
              -> RouterClient                 portal MitraStar
              -> AutomationService
                    -> Scheduler (hilo)       tick 30 s; chequeo según config
                    -> MacAuthCoordinator     listas Deny 2.4/5G
              -> Flask/waitress (:8080)
```

- `app/service.py`: lógica de negocio (dispositivos, configuración interactiva,
  bloqueos, expiraciones, supresiones, parental, cambio de MAC, serialización).
  Es el punto de entrada para cambios de comportamiento.
- `app/mac_auth.py`: **única fuente de verdad** de las listas Deny. Calcula la
  unión de MACs de bloqueos activos y reglas parentales activas, aplica solo
  diferencias en 2.4 GHz y 5 GHz, conserva el modo previo de cada banda y lo
  restaura al quedarse sin MACs gestionadas.
- `app/router.py`: cliente del portal (CGI), login, parsing de clientes/mapa de
  red/MAC Authentication y recuperación de sesión/TLS.
- `app/db.py`: esquema, consultas y migraciones idempotentes en `init_schema()`.
- `app/web.py`, `app/templates/`, `app/static/`: Flask, PIN, API y dashboard.
- `scripts/`: CLI (`block_now`, `unblock_day`, `check_now`,
  `router_diagnostics`, `router_smoke_test`).
- `tests/`: 100 pruebas unitarias/API; `test_router.py` usa HTML capturado, no
  red real.

API principal bajo `/api/`: `dashboard`, `public-status`, `status`, `connectivity`,
`settings`,
`devices` (CRUD y `discover`), `block-now`, `unblock` (con `async: true`
inicia un job), `unblock/jobs/<id>`, `block/<id>/edit`,
`devices/<key>/mac`, `parental/*`. El PIN protege todo salvo `/healthz`,
`/api/public-status`, `/login` y los estáticos.

## Configuración vigente

Hay dos capas:

1. `config.yaml` + `.env`: valores iniciales, credenciales y arranque del
   servidor.
2. SQLite (`devices`, `settings`): fuente de verdad de los dispositivos y
   overrides de la configuración interactiva.

Valores iniciales de `config.yaml`:

- objetivo: `projector`; monitoreados: `projector` + `tablet`;
- `check_interval_minutes: 3`;
- `block_duration_hours: 0.25` (15 min);
- `timezone: America/Bogota`, `mac_auth.ssid_index: 0` (red principal
  ZAGU/ZAGU-5GHz), web `:8080`;
- `automation.dry_run: false`.

Los cambios de automatización, tiempos, zona horaria, objetivo, monitoreados,
SSID index y conexión al router se guardan en `settings` y se aplican en caliente
al guardar en la pestaña Configuración; no se reescribe `config.yaml`. El botón
“Restablecer config.yaml” borra los overrides de `settings`. Host,
puerto, rutas de base de datos/logs y nivel de logs siguen siendo de solo lectura
en la web y requieren reiniciar `run.py`. `.env` (PIN y contraseña del router)
también requiere reinicio.

- Dispositivos: la tabla `devices` es la fuente de verdad. La primera vez se
  siembra desde `config.yaml` y desde `device_macs` (compatibilidad). El
  dashboard agrega, renombra y elimina dispositivos en SQLite; no reescribe
  `config.yaml`.
- `device_macs` y `mac_changes` se conservan por compatibilidad e historial. Un
  cambio de MAC actualiza `devices` y sigue registrando el historial.
- Estados de MAC Authentication: `0` Disable, `1` Deny, `2` Allow. La app
  rechaza trabajar en Allow y no activa Deny si la lista deshabilitada tiene
  MACs no gestionadas. El portal expone **dos páginas independientes**:
  `wlan_MACAuthentication.cgi` (2.4 GHz) y `wlan5_MACAuthentication.cgi`
  (5 GHz). El coordinador debe aplicar y verificar cada banda por separado; no
  asumas que una sola lista cubre ambas.
- Las fechas se guardan en UTC (`to_iso`) y se muestran en la zona horaria
  efectiva (por defecto `America/Bogota`).
- Reglas parentales: días con `weekday()` (0=lunes…6=domingo), minutos desde
  medianoche y fin `1440` para `24:00`; los rangos nocturnos se calculan por
  fecha de ocurrencia, no con una comparación simple de horas.

## Invariantes que hay que respetar

- Para bloquear: primero `set_mac_auth_mode(1)` y después agregar la MAC a Deny.
  Nunca al revés (la MAC quedaría en una lista inactiva).
- Todo desbloqueo debe verificar la **ausencia** de la MAC en 2.4 GHz y 5 GHz.
  Si el router no la confirma, se reintenta hasta 3 veces; si sigue apareciendo,
  se registra `unblock_error`, el bloqueo permanece activo y no se crea la
  supresión. La restauración del modo previo se hace solo después de la
  verificación final. No reportes un desbloqueo como exitoso sin esa verificación.
- No manipules MACs ajenas a las gestionadas por la app. El estado se guarda por
  banda en `mac_auth_band_state`; `mac_auth_managed_macs` se conserva como la
  unión plana para compatibilidad. El coordinador solo debe quitar las MACs que
  gestionó y restaurar el modo previo de cada banda.
- En un desbloqueo parcial (otras MACs siguen deseadas en la misma banda) no
  restaures el modo: mantén Deny hasta que no queden MACs gestionadas. Restaurar
  antes de tiempo puede dejar sin bloqueo efectivo a las MACs restantes.
- El bloqueo manual es por dispositivo y **no exige que todos estén conectados**.
  El parámetro legado `require_both_connected=True` y `block_now.py` sin
  `--force` mantienen la validación antigua para el flujo del proyector.
- El desbloqueo por desconexión solo aplica a bloques con `trigger='auto'`
  (creados por la regla de objetivo + monitoreados). Nunca debe levantar un
  bloqueo manual, y al liberar una MAC debe conservar los demás bloqueos o
  reglas parentales activas.
- La actualización automática de MAC de la tablet ocurre en `check_cycle` antes
  de calcular los estados. Solo aplica a la clave `tablet`, solo si su MAC actual
  no está conectada, solo con **un único** candidato conectado cuyo nombre
  contenga `ipad` o `johan`, y nunca en dry-run. Debe usar
  `update_device_mac(..., trigger="auto")` para conservar el historial y
  reaplicar bloqueos y reglas parentales.
- Las supresiones (`suppressions.device_key`) pausan solo el dispositivo
  seleccionado. Las filas antiguas con `device_key NULL` se interpretan como
  pausa global.
- Un bloqueo activo de otro dispositivo no impide el bloqueo automático del
  objetivo, y una supresión de otro dispositivo tampoco lo pausa.
- El "cooldown" posterior a una expiración o a "Terminar ahora" es **un
  intervalo de chequeo** (`check_interval_seconds`; hoy 3 min), no un valor fijo
  de 30 min.
- Las reglas parentales de la app son propias y se aplican por MAC
  Authentication. No crees, edites ni borres reglas en el Control Parental del
  router. La creación múltiple genera una fila por dispositivo unida por
  `group_key`; editar, eliminar u omitir la regla completa actúa sobre todas sus
  filas. La omisión individual sigue siendo por dispositivo.
- Un desbloqueo manual no desactiva las reglas parentales activas; la MAC puede
  seguir en Deny hasta que la regla termine o se omita.
- No elimines el dispositivo objetivo ni el último dispositivo registrado. Un
  dispositivo con bloqueo activo o reglas parentales tampoco se elimina hasta
  limpiar esas dependencias.
- Cambiar `mac_auth.ssid_index` se rechaza mientras haya bloqueos o reglas
  parentales activas, para no dejar MACs huérfanas en otra configuración.
- El scheduler y el dashboard comparten el mismo `AutomationService`; conserva
  los locks (`MacAuthCoordinator._lock`, `AutomationService._parental_lock`) y
  no ejecutes dos instancias/scripts contra el router a la vez. El scheduler
  corre siempre; `automation_enabled=false` solo desactiva el chequeo automático,
  no las expiraciones ni el control parental.

## Trampas operativas

- `run.py` arranca el scheduler con chequeo inmediato: si el objetivo y los
  monitoreados están conectados, puede crear un bloqueo real. Para validar usa
  tests o `check_now.py --dry-run`.
- La configuración interactiva se aplica sobre la marcha. Si cambias el
  dispositivo objetivo o los monitoreados, el siguiente chequeo puede bloquear
  otro equipo; revisa la pestaña Configuración antes de guardar. El desbloqueo
  por desconexión se evalúa en `check_cycle` (cada `check_interval_minutes`),
  no en cada tick de 30 s.
- La lista de dispositivos no se puede quedar vacía. Para retirar un equipo con
  reglas parentales, primero elimina sus reglas; si tiene bloqueo, termínalo.
- El portal MitraStar admite **una sola sesión**. Si abres el navegador o
  ejecutas otro script, la sesión se reemplaza; `RouterClient` lo detecta y se
  reautentica, pero puede interferir con una operación en curso. No uses
  `requests` directo contra el portal: centraliza todo en `RouterClient`.
- El router cierra TLS sin `close_notify`; `InsecureRequestWarning` y errores de
  lectura al final son esperados y ya se toleran en `_read_response_text()`.
- `data/audit.db` es la base de producción (ignorada por git). Los scripts y
  `run.py` ejecutan migraciones al arrancar; haz copia antes de cambiar el
  esquema. No la borres.
- `scripts/router_smoke_test.py` crea una regla temporal **real** en el Control
  Parental del router. No lo ejecutes sin intención; usa una MAC que no sea la
  del proyector y comprueba que la limpieza terminó.
- `.env`, `data/*.db` y `logs/*.log` están en `.gitignore`. No los subas.
  `config.yaml` contiene valores locales del usuario; no lo sobrescribas con
  defaults.
- Si el PC se apaga con un bloqueo o una regla parental activa, el router
  mantiene el Deny hasta que la app vuelva a arrancar y reconcilie.

## Mapa rápido de cambios

| Necesitas cambiar... | Toca... |
|---|---|
| bloqueo, expiración, cooldown, supresión | `app/service.py` |
| dispositivos, descubrimiento, alta/edición | `app/service.py` + `app/db.py` |
| configuración interactiva y overrides | `app/service.py` + `settings` en `app/db.py` |
| unión Deny / restauración de modo | `app/mac_auth.py` |
| CGI, login, parsing, TLS/sesión | `app/router.py` |
| esquema o consultas SQLite | `app/db.py` (`SCHEMA` + `init_schema`) |
| endpoints, PIN, payloads | `app/web.py` |
| dashboard | `app/templates/index.html`, `app/static/js/dashboard.js`, `app/static/css/style.css` |
| CLI | `scripts/` |
| documentación | `README.md` (uso), `SUMMARY.md` (técnico) |

## Convenciones

- UI, mensajes, documentación y comentarios en español; identificadores de
  Python/JS en inglés.
- No hay build de frontend ni framework JS; mantén el estilo existente.
- Cualquier cambio de esquema debe entrar en `SCHEMA` y, si aplica, en la
  migración de `init_schema()` para no romper `data/audit.db`.
