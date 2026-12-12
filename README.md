# Control de pantallas y red — MitraStar

Plataforma local para gestionar el tiempo de pantalla de **varios dispositivos**
desde un dashboard, usando el router MitraStar como mecanismo de bloqueo. Incluye:

- **Registro de dispositivos en SQLite**: alta manual o descubrimiento de los
  clientes conectados y del mapa de red del router.
- Verificación de los dispositivos monitoreados en 2.4 GHz y 5 GHz.
- Bloqueo por MAC usando **MAC Authentication** del router (modo Deny), por
  dispositivo o por selección múltiple.
- **Edición de cada bloqueo activo**: acortarlo por minutos, resto del día, una
  fecha/hora exacta o terminarlo inmediatamente.
- **Programación del desbloqueo** de cada bloqueo activo.
- **Control parental propio**, con reglas para uno o varios dispositivos, días,
  horario, slider, “omitir hoy”, registro y gráfico de minutos bloqueados.
- **Detección manual o automática de una MAC nueva** para cualquier dispositivo,
  con historial, número de cambios y promedio de días. La tablet se actualiza
  sola cuando aparece conectada con un nombre que contenga `ipad` o `johan`.
- **Configuración interactiva** desde la web: automatización, tiempos, zona
  horaria, objetivo, monitoreados, SSID y conexión al router se aplican en
  caliente.
- Auditoría en **SQLite** con timestamps, actor, IP, MAC y user-agent.
- Dashboard web con pestañas, gráficos, tablas y acciones protegidas por PIN.
- Scripts de bloqueo, desbloqueo y diagnóstico.

> La app no modifica las reglas parentales del router. Sus reglas parentales son
> propias y se aplican mediante MAC Authentication. Si mantienes reglas del
> router para los mismos equipos, se aplicarían por separado.

---

## 1. Requisitos

- Windows (probado con Python 3.13) o Linux.
- Python 3.11+.
- Acceso al portal del router en `https://192.168.1.1:8000`.
- La contraseña del router configurada en `.env`.

## 2. Instalación

Desde la carpeta del proyecto:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

También puedes ejecutar `.\setup.ps1` en PowerShell.

El archivo `.env` ya viene con la contraseña del router y un PIN de dashboard.
Cámbialos si lo necesitas:

```ini
ROUTER_PASSWORD=...
DASHBOARD_PIN=795522
FLASK_SECRET_KEY=...
```

> `.env` está en `.gitignore`. No lo subas a un repositorio público.

## 3. Ejecutar la plataforma

```powershell
python run.py
```

Esto inicia al mismo tiempo:

- El **scheduler**: verifica según `check_interval_minutes`, procesa expiraciones
  cada 30 segundos y aplica las reglas parentales cada 30 segundos. Sigue
  corriendo aunque la automatización esté deshabilitada, para liberar bloqueos
  programados y mantener el control parental.
- El **dashboard**: `http://localhost:8080` (o `http://IP-DEL-PC:8080` desde
  otro equipo).

PIN inicial del dashboard: **795522**.

Si el objetivo y los monitoreados están conectados en la primera verificación, el
objetivo se bloqueará según la duración configurada. Para probar sin bloquear:

```powershell
python scripts/check_now.py --dry-run
```

En Windows puedes iniciar todo con `start.bat`. Para que arranque solo al
encender el PC, crea una tarea en el **Programador de tareas** que ejecute
`start.bat` al iniciar sesión.

## 4. Scripts manuales

| Script | Uso |
|---|---|
| `scripts/unblock_day.py` | Levanta el bloqueo por minutos o por el resto del día. |
| `scripts/block_now.py` | Bloquea manualmente uno o varios dispositivos por minutos o resto del día. |
| `scripts/check_now.py` | Ejecuta una verificación puntual. |
| `scripts/check_now.py --dry-run` | Solo informa, no modifica nada. |
| `scripts/router_diagnostics.py` | Muestra clientes, MAC Authentication y reglas parentales. |
| `scripts/router_smoke_test.py` | Prueba el alta/baja de una regla parental temporal (diagnóstico). |

Ejemplos:

```powershell
python scripts/unblock_day.py --actor "Juan Pérez" --reason "Tarea escolar" --minutes 45
python scripts/unblock_day.py --actor "Juan Pérez" --rest-of-day
python scripts/block_now.py --actor "Juan Pérez" --reason "Prueba" --minutes 30
python scripts/block_now.py --actor "Juan Pérez" --rest-of-day
python scripts/block_now.py --actor "Juan Pérez" --minutes 30 --force
python scripts/check_now.py --dry-run
```

`block_now.py` conserva la validación antigua: exige que objetivo y monitoreados
estén conectados. Usa `--force` para omitirla. Ambos scripts aceptan `--device`
repetido para elegir dispositivos por clave (`projector`, `tablet`, etc.).
El dashboard, en cambio, permite bloquear cualquier dispositivo sin esa
validación.

El script de desbloqueo registra en la base:

- Nombre del actor (`--actor`, obligatorio).
- IP local detectada.
- MAC del equipo que ejecuta el script, si se puede obtener.
- Fecha/hora y motivo.

## 5. Bloqueo automático, manual y edición

Cada `check_interval_minutes` (3 por defecto):

1. Consulta los clientes asociados en 2.4 GHz y 5 GHz.
2. Si el **dispositivo objetivo** y todos los **monitoreados** están conectados:
   - Si el objetivo no tiene un bloqueo activo, no hay una excepción para hoy y
     no hay un bloqueo reciente en cooldown, activa **MAC Authentication en modo
     Deny** y agrega su MAC a las listas Deny de 2.4 GHz y 5 GHz.
   - Guarda el modo previo de MAC Authentication de cada banda para poder
     restaurarlo.
   - Registra el bloqueo y su hora de fin.
3. Si el bloqueo **automático** del objetivo sigue activo y un dispositivo
   monitoreado distinto del objetivo (la tablet) se desconectó, el mismo chequeo
   levanta ese bloqueo y verifica la ausencia de la MAC en 2.4 GHz y 5 GHz. Solo
   aplica a bloqueos `auto`; un bloqueo manual conserva su hora de fin. Si el
   router no confirma el desbloqueo, se registra `unblock_error`, el bloqueo
   sigue activo y se reintenta en el próximo chequeo.
4. Si algún bloqueo cumple su hora de fin:
   - Se recalcula la lista Deny (otras MACs pueden seguir bloqueadas por sus
     propios bloqueos o reglas parentales).
   - Se cierra ese bloqueo y se deja un cooldown de un intervalo de chequeo.

Un bloqueo manual de otro dispositivo no impide el bloqueo automático del
objetivo, y una supresión de otro dispositivo tampoco lo pausa.

### Acciones manuales

- **Bloquear dispositivos**: selecciona uno o varios equipos registrados.
  Permite minutos (1–1440) o resto del día. No exige que estén conectados, y no
  depende de la regla automática del proyector.
- **Desbloquear dispositivos**: quita los bloqueos seleccionados y pausa la
  automatización **solo para esos dispositivos** por minutos o hasta medianoche.
  El dashboard muestra una barra de progreso mientras se consultan, liberan y
  verifican las dos bandas. Si el router no confirma la ausencia de la MAC en
  2.4 GHz y 5 GHz, se reintenta dos veces más (tres intentos en total); si sigue
  apareciendo, se registra un evento **Error de desbloqueo**, el bloqueo no se
  cierra y no se crea la supresión. Las reglas parentales activas siguen
  aplicándose.
- **Acotar**: cambia el fin de un bloqueo activo a menos minutos, resto del día o
  una fecha/hora exacta.
- **Programar desbloqueo**: disponible con un bloqueo activo; cambia su fin a la
  fecha/hora elegida.
- **Terminar ahora**: quita ese bloqueo y aplica el cooldown normal.

El portal del router tiene dos páginas independientes de **MAC Authentication**:
una para 2.4 GHz (`wlan_MACAuthentication.cgi`) y otra para 5 GHz
(`wlan5_MACAuthentication.cgi`). La app aplica el bloqueo en ambas y, al
desbloquear, verifica que la MAC haya desaparecido de las dos listas. No asumas
que una sola lista cubre las dos bandas.

> Si el modo de MAC Authentication está en **Allow**, la app rechaza la operación
> para no invertir la política de acceso. Cambia ese modo a Disable o Deny
> manualmente.

## 6. Control parental propio

La pestaña **Control parental** permite crear reglas por **dispositivo
registrado**, no por MAC. Al crear una regla puedes marcar varios dispositivos:
se guarda una sola regla agrupada, con una fila interna por dispositivo.

- Nombre de la regla.
- Días de la semana.
- Horario de inicio y fin con slider y entradas pequeñas `HH:MM`.
- Soporte de rangos que cruzan medianoche, por ejemplo `22:00–02:00`.
- `24:00` como hora de fin.
- Regla habilitada/deshabilitada.
- **Omitir hoy**: desactiva la regla solo por la fecha local actual; se
  reactiva automáticamente al día siguiente. Puedes omitir la regla completa
  desde su encabezado o solo un dispositivo dentro del desplegable.
- Editar o eliminar una regla desde su encabezado afecta a todos sus
  dispositivos. Al editar una regla agrupada puedes agregar o quitar
  dispositivos; la regla se mantiene como un solo grupo.
- Registro de creación, edición, eliminación, omisión y reactivación.
- Gráfico de minutos bloqueados por día y dispositivo (14 días).

Las reglas se aplican mediante las listas Deny de MAC Authentication de ambas
bandas. El coordinador calcula la unión de:

- bloqueos automáticos/manuales activos;
- dispositivos bloqueados por reglas parentales activas.

Cuando ya no queda ninguna MAC gestionada, restaura el modo previo de cada banda
del router. La app no crea reglas en el Control Parental del router.

Si la hora de un desbloqueo programado coincide con una regla parental activa,
la MAC permanece en Deny y la auditoría registra un evento **Desbloqueo denegado**
con el nombre de la regla y su horario, para explicar por qué el dispositivo
continúa bloqueado.

> El PC debe quedar encendido. Si se apaga mientras una regla parental está
> activa, el router mantiene la MAC en Deny hasta que la app vuelva a arrancar y
> reconcilie el estado.

## 7. Cambio de MAC de cualquier dispositivo

Cuando un dispositivo está desconectado, la pestaña **MAC e historial** permite
elegirlo y:

1. Pulsar **Buscar MAC en el router**.
2. La app consulta el mapa de red del router
   (`network_map_draw.cgi`) y busca equipos cuyo nombre se parezca al del
   dispositivo o contenga `ipad` o `johan` (sin distinguir mayúsculas).
3. Muestra los candidatos con nombre, IP y MAC. También permite abrir otros
   dispositivos detectados si el nombre no coincide.
4. Confirmar manualmente la nueva MAC con nombre de actor.

Además, durante cada chequeo automático (si la automatización está habilitada y
no es dry-run) la app intenta actualizar sola la MAC de la tablet (`tablet`):

- solo actúa si la MAC actual de la tablet **no** está conectada;
- busca en el mapa de red equipos conectados cuyo nombre contenga `ipad` o
  `johan` (sin distinguir mayúsculas);
- exige **exactamente un** candidato. Si hay varios, no cambia nada para evitar
  reasignar la tablet al equipo equivocado;
- registra el cambio con actor `sistema`, trigger `auto` y fuente `scheduler`;
- reaplica de inmediato los bloqueos activos y las reglas parentales de la
  tablet con la MAC nueva.

La MAC vigente se guarda en la tabla `devices` de **SQLite**, no se reescribe
`config.yaml`. El valor inicial de `config.yaml` queda como respaldo. El cambio
se aplica en memoria y se usa inmediatamente para:

- el estado de dispositivos;
- los bloqueos activos de ese dispositivo;
- las reglas parentales, que siguen apuntando al dispositivo, no a la MAC vieja.

Se guarda un historial con MAC anterior, MAC nueva, nombre detectado, IP, actor
y fecha. El panel muestra:

- número total de cambios;
- promedio de días entre cambios;
- último cambio;
- gráfico de cambios por mes (12 meses);
- tabla de historial.

## 8. Base de datos

Archivo: `data/audit.db` (SQLite). Tablas principales:

- `devices`: registro de dispositivos (clave, nombre, MAC y fechas). Es la
  fuente de verdad para bloqueos, reglas parentales y la UI.
- `settings`: overrides de la configuración interactiva guardados desde la web.
- `blocks`: cada bloqueo, MAC, dispositivo, inicio, fin previsto, fin real,
  motivo, trigger y `router_state`.
- `events`: auditoría de bloqueos, desbloqueos, ediciones, cambios de MAC,
  dispositivos y configuración. Incluye `actor_name`, `actor_ip`, `actor_mac`,
  `user_agent` y `source`.
- `suppressions`: periodos de desbloqueo manual por dispositivo (`device_key`;
  las filas antiguas con `NULL` equivalen a pausa global).
- `device_macs`: compatibilidad con versiones anteriores.
- `mac_changes`: historial de cambios de MAC.
- `parental_rules`, `parental_skips`, `parental_sessions`, `parental_events`:
  reglas parentales, omisiones por día, sesiones para estadísticas y auditoría.
- `state`: última verificación, último error, cooldown y estado del coordinador
  de MAC Authentication.

## 9. Dashboard

### Resumen

- Estado de los dispositivos y última verificación.
- Lista de bloqueos activos, con tiempo restante y acciones por bloqueo.
- Desbloqueos activos por dispositivo y hora en que terminan.
- **Dispositivos bloqueados ahora**: bloqueos manuales, automáticos y reglas
  parentales activas, con la próxima hora de desbloqueo.
- **Próximos bloqueos y desbloqueos de hoy**: agenda con hora local, dispositivo
  y origen. Solo muestra cambios reales de estado (por ejemplo, no anuncia un
  desbloqueo si otra regla mantiene el equipo bloqueado).
- Gráfico de eventos por día (14 días).
- Gráfico de motivos de desbloqueo (30 días).
- Ranking de personas que más desbloquean (30 días).
- Tabla de bloqueos recientes y auditoría completa.
- Botones para bloquear o desbloquear con selección múltiple.

La **pantalla de acceso con PIN** también muestra, sin autenticación, los
dispositivos bloqueados y la agenda de hoy. El endpoint público
`/api/public-status` omite MAC e identificadores internos.

### Dispositivos

- Tabla con nombre, MAC, conexión, reglas y bloqueo activo.
- Alta manual con nombre y MAC.
- Descubrimiento de clientes conectados y equipos del mapa de red, indicando
  cuáles ya están registrados.
- Selección múltiple para bloquear, desbloquear o crear reglas parentales.
- Acciones para editar el nombre, eliminar, cambiar MAC y abrir una regla.

### Control parental

- Reglas agrupadas en desplegables, con estado actual y próxima ejecución.
- Creación para varios dispositivos a la vez.
- Acciones de la regla (omitir/reactivar, editar o eliminar) en el encabezado.
- Omisión independiente por cada dispositivo dentro del desplegable.
- Estadísticas y gráfico de minutos bloqueados.
- Registro parental.

### MAC e historial

- Selector de cualquier dispositivo registrado.
- MAC actual, valor inicial de `config.yaml` y estado de conexión.
- Estadísticas de cambios de MAC y gráfico mensual.
- Búsqueda manual en el mapa de red y confirmación de la nueva MAC.
- Actualización automática de la tablet al detectar `ipad` o `johan`.
- Historial de cambios, incluidos los automáticos.

### Configuración

- Automatización, dry-run, intervalo de chequeo y duración por defecto.
- Objetivo y dispositivos monitoreados para el bloqueo automático.
- Zona horaria IANA.
- URL del router, timeout, verificación TLS y SSID index.
- Botón para restablecer los overrides y volver a `config.yaml`.
- Valores de servidor y archivos en modo lectura con aviso de reinicio.

## 10. Seguridad y limitaciones

- El dashboard usa HTTP local. Si lo expones fuera de la LAN, ponlo detrás de
  HTTPS/VPN y cambia el PIN.
- El PIN protege las acciones, pero no reemplaza un sistema de autenticación
  fuerte.
- La pantalla de acceso muestra un resumen público de bloqueos y agenda sin
  pedir PIN; no incluye MACs ni identificadores internos. Si no quieres esa
  exposición, no publiques el puerto fuera de la LAN.
- El PC que ejecuta `run.py` debe estar encendido para la automatización y para
  liberar reglas parentales cuando terminan.
- Los dispositivos se administran desde la web y viven en SQLite. `config.yaml`
  solo siembra la lista la primera vez.
- La configuración interactiva se guarda en SQLite y se aplica en caliente.
  Host, puerto, base de datos, logs y credenciales de `.env` requieren reiniciar.
- `mac_auth.ssid_index: 0` corresponde a la red principal `ZAGU` / `ZAGU-5GHz`.
  Puedes cambiarlo en Configuración, pero no mientras haya bloqueos o reglas
  parentales activas.
- Las advertencias `InsecureRequestWarning` son esperadas por el certificado
  autofirmado del router y no afectan el funcionamiento.
- El portal del router admite **una sola sesión activa**. Si abres el portal en
  el navegador o ejecutas un script mientras el dashboard está en uso, la sesión
  anterior se reemplaza. El cliente lo detecta y se reautentica automáticamente.
- El router cierra la conexión TLS de forma abrupta. El cliente conserva la
  respuesta completa aunque `requests`/`urllib3` reporten un error al final.
- No agregues reglas parentales en el router para los mismos equipos si usas el
  panel parental de la app: se aplicarían por separado.

### Si aparece “No se pudo leer el modo de MAC Authentication”

Ese error se producía cuando el router devolvía una página de sesión reemplazada
o una página truncada. Ya está corregido con reautenticación y reintentos. Si
aun así aparece:

1. Cierra el portal del router en el navegador y cualquier otro script que esté
   usando la misma sesión.
2. Pulsa **Verificar de nuevo** o recarga el dashboard.
3. Revisa que `ROUTER_PASSWORD` en `.env` siga siendo correcta.

## 11. Pruebas

```powershell
python -m unittest discover -s tests -v
```

Cubren:

- bloqueo automático por objetivo/monitoreados, no duplicación, expiración,
  cooldown y desbloqueo al desconectarse la tablet;
- que el desbloqueo por desconexión no levante bloqueos manuales y conserve
  otros bloqueos activos;
- bloqueo manual por minutos y resto del día, por dispositivo y múltiple;
- edición de cada bloqueo por minutos, fecha/hora y terminación inmediata;
- desbloqueo manual y supresión temporal por dispositivo;
- convivencia de bloqueos de varios dispositivos y bloqueo automático;
- reglas parentales activas, omitidas, nocturnas, múltiples y convivencia con el
  bloqueo;
- registro, descubrimiento, edición y borrado protegido de dispositivos;
- persistencia y aplicación de la configuración interactiva;
- cambio de MAC manual y automático de la tablet, con estadísticas de historial,
  reaplicación de bloqueos/reglas y protección ante candidatos ambiguos;
- estado de dispositivos bloqueados y agenda de bloqueos/desbloqueos del día,
  incluyendo reglas que cruzan medianoche;
- lectura tolerante al cierre TLS, sesión reemplazada y parseo del modo de MAC
  Authentication;
- modo Allow rechazado, fallos del router, dry-run y endpoints web.

Actualmente son **100/100 pruebas OK**.

Pruebas reales realizadas:

- Bloqueo del teléfono de prueba con MAC Authentication (Deny + MAC): ping
  inalcanzable mientras duró la regla.
- Desbloqueo del teléfono: MAC eliminada de las listas Deny de 2.4 GHz y
  5 GHz, ausencia verificada y modos restaurados a Deshabilitado.
- Bloqueo manual real del proyector por 10 minutos desde el script y desde la
  API web: Deny activo con la MAC correcta.
- Desbloqueo real desde la API tras reemplazar la sesión del router: el cliente
  reautenticó solo y restauró el modo 0 con la lista Deny vacía.
- Lectura real del mapa de red del router con nombres, IP y MAC.
- Pruebas de interfaz en navegador: pestañas, edición de bloqueo, slider
  parental, omisión por hoy y actualización de MAC.
- Diagnóstico final: `mode=0`, lista Deny vacía, sin bloqueo ni supresión activos.
