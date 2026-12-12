# Resumen de implementación

## Objetivo

Plataforma local de gestión de pantallas para el router MitraStar:

- registrar y descubrir varios dispositivos, con alta manual o desde el router;
- bloquear y desbloquear cualquier dispositivo, individualmente o en lote;
- mantener el bloqueo automático opcional del objetivo cuando los monitoreados
  están conectados y levantarlo en cuanto la tablet se desconecta;
- editar o programar el fin de cada bloqueo activo;
- gestionar reglas parentales propias para uno o varios dispositivos;
- detectar manual o automáticamente la nueva MAC de cualquier dispositivo;
- configurar automatización, tiempos, objetivo, monitoreados, zona horaria,
  SSID y conexión al router desde la web y aplicar los cambios en caliente;
- consultar sin PIN los dispositivos bloqueados y la agenda de bloqueos y
  desbloqueos del día;
- auditar todo en SQLite y mostrarlo en un dashboard.

## Resultado

Implementación terminada en `D:\Documentos\Fast_AI_Local\MAC_Restriction`:

- Scheduler dinámico según `check_interval_minutes`; expiraciones y reglas
  parentales cada 30 s. Corre aunque la automatización esté deshabilitada.
- Dispositivos en SQLite (`devices`), con alta manual y descubrimiento de
  clientes/mapa de red; `config.yaml` solo siembra la primera vez.
- Configuración interactiva en SQLite (`settings`) con aplicación en caliente;
  host, puerto, rutas y credenciales siguen requiriendo reinicio.
- Bloqueo real mediante **MAC Authentication** del router en modo **Deny**.
- Bloqueo manual por dispositivo o selección múltiple, por minutos o resto del
  día, sin exigir conexión ni depender del proyector.
- Desbloqueo automático inmediato del objetivo cuando la tablet se desconecta,
  aplicado solo a bloqueos `auto` y conservando los bloqueos manuales.
- Edición de cada bloqueo activo:
  - terminar ahora, con cooldown normal;
  - acotar por minutos;
  - acotar hasta el resto del día;
  - programar un fin con fecha y hora exactas.
- Supresión temporal por dispositivo; un desbloqueo de la tablet no pausa el
  bloqueo automático del proyector.
- Control parental propio:
  - reglas para uno o varios dispositivos a la vez;
  - reglas por días y horario;
  - slider y entradas `HH:MM`/`24:00`;
  - rangos que cruzan medianoche;
  - habilitar/deshabilitar;
  - omitir solo por hoy y reactivar.
- Detección manual o automática de nueva MAC para cualquier dispositivo:
  - consulta el mapa de red del router;
  - busca nombres parecidos al dispositivo o que contengan `ipad` o `johan`;
  - confirma la MAC manualmente o la actualiza sola para la tablet;
  - exige un único candidato conectado para el cambio automático;
  - guarda la MAC vigente y el historial en SQLite;
  - reaplica bloqueos y reglas parentales con la MAC nueva.
- Estadísticas:
  - cambios de MAC, promedio de días y gráfico mensual;
  - minutos bloqueados por día y dispositivo;
  - auditoría de bloqueos, ediciones, cambios de MAC y reglas parentales.
- Estado y agenda de bloqueos:
  - tarjeta de dispositivos bloqueados por bloqueo manual/automático o regla
    parental, con su próxima hora de desbloqueo;
  - agenda de los bloqueos y desbloqueos que ocurrirán hoy, sin anunciar
    desbloqueos que otra regla impediría;
  - misma información visible en la pantalla de acceso sin PIN, sin MAC ni IDs
    internos.
- Pruebas unitarias y de API: **100/100 OK**.
- UI validada en navegador sin errores JavaScript.

## Hallazgos técnicos importantes

### 1. MAC Authentication es el mecanismo de bloqueo

El orden correcto es:

1. Cambiar el modo a **Deny**.
2. Agregar la MAC a la lista Deny.

Si se agrega la MAC estando en Disable y luego se cambia a Deny, la MAC queda en
una lista que no se aplica. El portal tiene **dos páginas independientes** de MAC
Authentication: `wlan_MACAuthentication.cgi` para 2.4 GHz y
`wlan5_MACAuthentication.cgi` para 5 GHz. El coordinador debe aplicar y verificar
cada banda por separado.

Por eso no se usó el Control Parental del router para la automatización: su
límite práctico es de 4 reglas y su edición por MAC es rígida. La app tiene su
propio motor parental y aplica las reglas con MAC Authentication.

### 2. Sesión única y cierre TLS abrupto

El portal del router admite **una sola sesión activa**. Si otro proceso inicia
sesión, la anterior recibe HTTP 200 con una página de 385 bytes que redirige a
`logIn_soporte.cgi`. Además, el router cierra la conexión TLS sin
`close_notify`, y `urllib3` puede lanzar un error al leer el último bloque.

Correcciones en `app/router.py`:

- lectura por streaming que conserva el cuerpo completo;
- detección de la página de sesión reemplazada y reautenticación automática;
- detección del 302 sin cabecera `Location` de `network_map_draw.cgi`, que
  escribe el destino dentro del cuerpo;
- lock reentrante para serializar el acceso;
- parseo flexible de `FltMacMode0` y reintentos;
- reintento de la lista de MACs si llega incompleta.

### 3. Estado actual del router

En la última revisión:

- MAC Authentication en `mode=0`.
- Lista Deny vacía.
- Reglas parentales del router: **0**.
- La app no crea ni modifica reglas en el Control Parental del router.

## Lógica implementada

### Bloqueo automático, manual y edición

1. Cada `check_interval_minutes` se consultan los clientes de 2.4 y 5 GHz.
2. Si el objetivo y los monitoreados están conectados, y el objetivo no tiene
   bloqueo, supresión o cooldown, se activa Deny y se agrega su MAC.
3. Si el bloqueo automático del objetivo sigue activo y un dispositivo
   monitoreado distinto del objetivo (la tablet) se desconecta, el chequeo
   levanta ese bloqueo, verifica ambas bandas y registra
   `auto_monitored_disconnect`. Solo aplica a bloqueos `auto`; si falla la
   verificación se conserva el bloqueo y se reintenta en el próximo chequeo.
4. Cada 30 segundos se revisan expiraciones. Al cumplirse el fin programado se
   recalcula la lista Deny y se cierra ese bloqueo.
5. El bloqueo manual acepta `device_keys` y permite minutos o resto del día.
   No exige conexión; el parámetro `require_both_connected=True` conserva la
   validación antigua para scripts/CLI.
6. `edit_active_block` permite:
   - `now`: termina el bloqueo y aplica cooldown;
   - `minutes`: fija un nuevo fin;
   - `rest_of_day`: fija la medianoche local;
   - `datetime`: programa fecha y hora exactas.
7. El desbloqueo manual crea una supresión por dispositivo. Las reglas
   parentales activas no se desactivan con ese botón.

### Coordinador de MAC Authentication

`app/mac_auth.py` es la pieza central. Calcula la unión de MACs que deben estar
bloqueadas:

- MACs de bloqueos activos;
- MACs de dispositivos con reglas parentales activas.

Mantiene estado por banda (`mac_auth_band_state`), aplica solo diferencias en
2.4 GHz y 5 GHz, conserva el modo previo de cada página y lo restaura cuando ya
no queda ninguna MAC gestionada. Todo desbloqueo vuelve a leer ambas listas Deny
y compara; si la MAC sigue presente, reintenta hasta tres veces. Si no se
confirma la ausencia, registra un evento `unblock_error`, deja el bloqueo activo
y no crea la supresión. El dashboard sigue el proceso con un trabajo en segundo
plano y una barra de progreso. También serializa las reconciliaciones para evitar
carreras entre scheduler y dashboard.

### Control parental

`parental_rules` guarda dispositivo, `group_key`, días, minutos de inicio/fin y
estado. Las reglas creadas para varios dispositivos comparten `group_key` y se
editan/eliminan como una sola regla, aunque conserven una fila y una omisión
independiente por equipo. Al editar un grupo se pueden agregar o quitar
dispositivos; las filas afectadas y sus eventos de auditoría se confirman en una
sola transacción. `parental_skips` guarda las omisiones por fecha local.
`process_parental`:

- calcula reglas activas, incluyendo rangos nocturnos;
- abre/cierra sesiones para estadísticas;
- reconcilia la lista Deny;
- repara el router cada 5 minutos si hay reglas activas;
- reacciona a “omitir hoy” también en la cola después de medianoche;
- registra **Desbloqueo denegado** cuando un desbloqueo programado vence pero
  una regla parental sigue activa, indicando la regla y su horario.

La app no usa las reglas parentales del router. Si el PC se apaga con una regla
activa, el router mantiene la MAC en Deny hasta que la app vuelva a arrancar.

### Cambio de MAC por dispositivo

`RouterClient.get_network_devices()` lee `network_map_draw.cgi`, que entrega
nombre, IP y MAC. El dashboard:

1. permite elegir cualquier dispositivo registrado;
2. consulta su estado real;
3. si está desconectado, busca nombres parecidos o con `ipad`/`johan`;
4. muestra candidatos y permite abrir otros dispositivos;
5. confirma la nueva MAC manualmente.

Durante `check_cycle`, si la automatización está habilitada y no es dry-run,
`_sync_tablet_mac()` intenta actualizar sola la tablet cuando su MAC actual no
está conectada y hay exactamente un equipo conectado en el mapa de red cuyo
nombre contenga `ipad` o `johan`. Registra el cambio con actor `sistema`,
trigger `auto` y fuente `scheduler`. Si hay varios candidatos, omite el cambio.

La MAC vigente se guarda en `devices`; `config.yaml` queda como respaldo inicial.
`mac_changes` guarda el historial. Las reglas parentales y los bloqueos activos
se reasignan al dispositivo usando la MAC nueva.

## Base de datos

`data/audit.db`:

- `devices`: registro de dispositivos (fuente de verdad).
- `settings`: overrides de configuración interactiva.
- `blocks`: bloqueos, fin previsto, fin real, trigger y estado del router.
- `events`: bloqueos, desbloqueos, `block_edit`, `mac_change`, `device_*`,
  `settings_change`, actor e IP.
- `suppressions`: desbloqueos manuales temporales por `device_key`.
- `device_macs`: compatibilidad con versiones anteriores.
- `mac_changes`: historial de cambios de MAC.
- `parental_rules`: reglas parentales propias.
- `parental_skips`: omisiones por día.
- `parental_sessions`: historial de sesiones para el gráfico de minutos.
- `parental_events`: auditoría parental.
- `state`: última verificación, errores, cooldown y estado del coordinador.

## Dashboard

Cinco pestañas:

- **Resumen**: estado, bloqueos activos, dispositivos bloqueados ahora con su
  próximo desbloqueo, agenda de bloqueos/desbloqueos de hoy, tiempo restante,
  acciones de bloqueo/desbloqueo múltiple, edición/programación, gráficos y
  auditoría.
- **Dispositivos**: tabla, alta manual, descubrimiento desde el router,
  selección múltiple, edición, borrado protegido y accesos a MAC/reglas.
- **Control parental**: reglas agrupadas en desplegables, estado, omitir la
  regla completa o un dispositivo, editar/eliminar la regla, gráfico de minutos
  bloqueados y registro parental.
- **MAC e historial**: selector de dispositivo, MAC actual, estadísticas de
  cambios, búsqueda en el mapa de red, confirmación manual, gráfico e historial.
- **Configuración**: automatización, tiempos, objetivo/monitoreados, zona
  horaria, router/SSID y valores de solo lectura con aviso de reinicio.

URL: `http://localhost:8080`

PIN inicial: `795522` (configurable en `.env`).

## Pruebas realizadas

| Prueba | Resultado |
|---|---|
| `python -m unittest discover -s tests -v` | 100/100 OK |
| Login real al router y lectura de clientes | OK |
| Lectura real del mapa de red con nombres/IP/MAC | OK |
| Descubrimiento con sesión reemplazada | OK, reautentica solo y devuelve los equipos |
| Lectura de MAC Authentication con sesión reemplazada | OK, reautentica solo |
| Lectura tolerante al cierre TLS abrupto | OK, conserva el cuerpo |
| Bloqueo manual real del proyector por 10 minutos | OK, Deny + MAC correcta |
| Desbloqueo real tras robo de sesión | OK, modo 0 y lista vacía |
| Coordinador con 1 y 2 MACs | OK, conserva modo hasta la última |
| Reglas parentales activas, omitidas y nocturnas | OK |
| Convivencia bloqueo + regla parental | OK, la MAC parental permanece |
| Cambio de MAC con regla parental activa | OK, migra la MAC bloqueada |
| Edición de bloqueo por minutos/fecha/ahora | OK |
| APIs `/api/block/<id>/edit`, `/api/parental/*`, `/api/devices/*`, `/api/settings` | OK |
| UI: pestañas, slider, omitir hoy, candidatos y edición | OK, sin errores JS |
| UI: pantalla PIN pública, dispositivos bloqueados y agenda | OK, sin errores JS |

No se aplicaron reglas parentales reales sobre la tablet para no interrumpir su
uso; esa parte se validó con router falso y pruebas de servicio/API.

## Archivos principales

```
config.yaml                 Valores iniciales de configuración y dispositivos
.env                        Credenciales y PIN (ignorado por git)
requirements.txt            Dependencias
run.py                      Dashboard + scheduler
app/config.py               Carga y validación inicial
app/router.py               Cliente del portal, MAC Authentication y mapa de red
app/db.py                   SQLite, migraciones, dispositivos y settings
app/mac_auth.py             Coordinador de las listas Deny 2.4/5G
app/service.py              Dispositivos, configuración, bloqueos, parental y MAC
app/scheduler.py            Planificador
app/web.py                  Flask, API y autenticación por PIN
app/templates/              Dashboard y login
app/static/                 CSS, JS y Chart.js local
scripts/                    Scripts CLI
tests/test_service.py       Lógica de automatización
tests/test_router.py        Cliente y recuperación de sesión
tests/test_mac_auth.py      Coordinador de MAC Authentication
tests/test_web.py           API web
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

- Los dispositivos y la configuración interactiva viven en SQLite; `config.yaml`
  solo aporta valores iniciales y credenciales de arranque.
- `mac_auth.ssid_index: 0` corresponde a `ZAGU` / `ZAGU-5GHz` y se puede cambiar
  en Configuración solo sin bloqueos ni reglas parentales activas.
- Host, puerto, base de datos, logs y credenciales de `.env` siguen requiriendo
  reiniciar `run.py`; el resto se aplica al guardar.
- El portal admite una sola sesión. Si otro proceso o el navegador inicia
  sesión, el cliente detecta la página de reemplazo o el redirect anómalo de
  `network_map_draw.cgi` y se reautentica solo.
- El cierre TLS abrupto del router se tolera al leer las respuestas.
- El PC debe estar encendido para que el scheduler y las reglas parentales
  funcionen. Si se apaga, el router conserva los Deny activos.
- No agregues reglas parentales en el router para los mismos equipos si usas el
  panel parental de la app.
- Si se expone el dashboard fuera de la LAN, usar HTTPS/VPN y cambiar el PIN.
- Las advertencias `InsecureRequestWarning` son esperadas por el certificado
  autofirmado del router y no afectan el funcionamiento.
