# Control de pantallas y red — MitraStar

Plataforma local para gestionar el tiempo de pantalla del **proyector** y la
**tablet/iPad** desde un dashboard, usando el router MitraStar como mecanismo de
bloqueo. Incluye:

- Verificación de dispositivos cada **30 minutos** por 2.4 GHz y 5 GHz.
- Bloqueo por MAC usando **MAC Authentication** del router (modo Deny).
- **Edición del bloqueo activo**: acortarlo por minutos, resto del día, una
  fecha/hora exacta o terminarlo inmediatamente.
- **Programación del desbloqueo** de un bloqueo activo.
- **Control parental propio por dispositivo**, con días, horario, slider,
  “omitir hoy”, registro y gráfico de minutos bloqueados.
- **Detección manual de la nueva MAC de la tablet** cuando su nombre de red
  contiene “ipad”, con historial, número de cambios y promedio de días.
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

- El **scheduler**: verifica cada 30 minutos, procesa expiraciones cada 30
  segundos y aplica las reglas parentales cada 30 segundos.
- El **dashboard**: `http://localhost:8080` (o `http://IP-DEL-PC:8080` desde
  otro equipo).

PIN inicial del dashboard: **795522**.

Si el proyector y la tablet están conectados en la primera verificación, el
proyector se bloqueará según la duración configurada. Para probar sin bloquear:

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
| `scripts/block_now.py` | Bloquea manualmente el proyector por minutos o por el resto del día. |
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

`block_now.py` exige que proyector y tablet estén conectados. Usa `--force`
solo si quieres bloquear aunque falte uno de los dos.

El script de desbloqueo registra en la base:

- Nombre del actor (`--actor`, obligatorio).
- IP local detectada.
- MAC del equipo que ejecuta el script, si se puede obtener.
- Fecha/hora y motivo.

## 5. Bloqueo automático, manual y edición

Cada 30 minutos:

1. Consulta los clientes asociados en 2.4 GHz y 5 GHz.
2. Si **proyector y tablet** están conectados:
   - Si no hay bloqueo activo, no hay una excepción para hoy y no hay un
     bloqueo reciente en cooldown, activa **MAC Authentication en modo Deny** y
     agrega la MAC del proyector a la lista Deny.
   - Guarda el modo previo de MAC Authentication para poder restaurarlo.
   - Registra el bloqueo y su hora de fin.
3. Si hay un bloqueo activo y se cumple su hora de fin:
   - Se recalcula la lista Deny (puede seguir bloqueada la tablet por una regla
     parental).
   - Se cierra el bloqueo y se deja un cooldown de 30 minutos antes de permitir
     otro bloqueo automático.

### Acciones manuales

- **Bloquear proyector ahora**: solo si ambos equipos están conectados. Permite
  minutos (1–1440) o resto del día.
- **Levantar bloqueo**: quita el bloqueo manual/automático y pausa la
  automatización por minutos o hasta medianoche. Las reglas parentales activas
  siguen aplicándose.
- **Acotar**: cambia el fin del bloqueo activo a menos minutos, resto del día o
  una fecha/hora exacta.
- **Programar desbloqueo**: disponible con un bloqueo activo; cambia su fin a la
  fecha/hora elegida.
- **Terminar ahora**: quita el bloqueo y aplica el cooldown normal de 30 minutos.

La configuración de MAC Authentication es compartida entre 2.4 GHz y 5 GHz: al
aplicar Deny y agregar la MAC, el bloqueo cubre ambas bandas.

> Si el modo de MAC Authentication está en **Allow**, la app rechaza la operación
> para no invertir la política de acceso. Cambia ese modo a Disable o Deny
> manualmente.

## 6. Control parental propio

La pestaña **Control parental** permite crear reglas por **dispositivo**
(`Proyector` o `Tablet`), no por MAC:

- Nombre de la regla.
- Días de la semana.
- Horario de inicio y fin con slider y entradas pequeñas `HH:MM`.
- Soporte de rangos que cruzan medianoche, por ejemplo `22:00–02:00`.
- `24:00` como hora de fin.
- Regla habilitada/deshabilitada.
- **Omitir hoy**: desactiva la regla solo por la fecha local actual; se
  reactiva automáticamente al día siguiente.
- Registro de creación, edición, eliminación, omisión y reactivación.
- Gráfico de minutos bloqueados por día y dispositivo (14 días).

Las reglas se aplican mediante la misma lista Deny de MAC Authentication. El
coordinador calcula la unión de:

- bloqueos automáticos/manuales activos;
- dispositivos bloqueados por reglas parentales activas.

Cuando ya no queda ninguna MAC gestionada, restaura el modo previo del router.
La app no crea reglas en el Control Parental del router.

> El PC debe quedar encendido. Si se apaga mientras una regla parental está
> activa, el router mantiene la MAC en Deny hasta que la app vuelva a arrancar y
> reconcilie el estado.

## 7. Cambio de MAC de la tablet/iPad

Cuando la tablet está desconectada, la pestaña **Tablet / MAC** permite:

1. Pulsar **Buscar iPad por nombre**.
2. La app consulta el mapa de red del router
   (`network_map_draw.cgi`) y busca equipos cuyo nombre contenga `ipad`
   (sin distinguir mayúsculas).
3. Muestra los candidatos con nombre, IP y MAC. También permite abrir otros
   dispositivos detectados si el nombre no coincide.
4. Confirmar manualmente la nueva MAC con nombre de actor.

La MAC vigente se guarda en **SQLite**, no se reescribe `config.yaml`. El valor
de `config.yaml` queda como respaldo inicial. El cambio se aplica en memoria y
se usa inmediatamente para:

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

- `blocks`: cada bloqueo, MAC, inicio, fin previsto, fin real, motivo, trigger
  y `router_state`.
- `events`: auditoría de bloqueos, desbloqueos, ediciones de bloqueo y cambios
  de MAC. Incluye `actor_name`, `actor_ip`, `actor_mac`, `user_agent` y `source`.
- `suppressions`: periodos de desbloqueo manual.
- `device_macs`: MAC vigente por dispositivo cuando se actualizó manualmente.
- `mac_changes`: historial de cambios de MAC.
- `parental_rules`, `parental_skips`, `parental_sessions`, `parental_events`:
  reglas parentales, omisiones por día, sesiones para estadísticas y auditoría.
- `state`: última verificación, último error, cooldown y estado del coordinador
  de MAC Authentication.

## 9. Dashboard

### Resumen

- Estado de los dispositivos y última verificación.
- Bloqueo activo y tiempo restante.
- Desbloqueo activo y hora en que termina.
- Gráfico de eventos por día (14 días).
- Gráfico de motivos de desbloqueo (30 días).
- Ranking de personas que más desbloquean (30 días).
- Tabla de bloqueos recientes y auditoría completa.
- Botones para bloquear, levantar, acotar y programar el desbloqueo.

### Control parental

- Reglas por dispositivo, estado actual y próxima ejecución.
- Botones para omitir/reactivar hoy, editar o eliminar.
- Estadísticas y gráfico de minutos bloqueados.
- Registro parental.

### Tablet / MAC

- MAC actual, valor inicial de `config.yaml` y estado de conexión.
- Estadísticas de cambios de MAC y gráfico mensual.
- Búsqueda manual por nombre “ipad” y confirmación de la nueva MAC.
- Historial de cambios.

## 10. Seguridad y limitaciones

- El dashboard usa HTTP local. Si lo expones fuera de la LAN, ponlo detrás de
  HTTPS/VPN y cambia el PIN.
- El PIN protege las acciones, pero no reemplaza un sistema de autenticación
  fuerte.
- El PC que ejecuta `run.py` debe estar encendido para la automatización y para
  liberar reglas parentales cuando terminan.
- La MAC de la tablet está configurada en `config.yaml`; si cambias de equipo,
  puedes actualizarla desde el dashboard, que la guarda en SQLite.
- `mac_auth.ssid_index: 0` corresponde a la red principal `ZAGU` / `ZAGU-5GHz`.
  Si los dispositivos están en otra SSID, cambia el índice (0, 1 o 2).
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

- bloqueo por ambos conectados, no duplicación, expiración, cooldown;
- bloqueo manual por minutos y resto del día;
- edición del bloqueo por minutos, fecha/hora y terminación inmediata;
- desbloqueo manual y supresión temporal;
- reglas parentales activas, omitidas, nocturnas y convivencia con el bloqueo;
- cambio de MAC y estadísticas de historial;
- lectura tolerante al cierre TLS, sesión reemplazada y parseo del modo de MAC
  Authentication;
- modo Allow rechazado, fallos del router, dry-run y endpoints web.

Actualmente son **43/43 pruebas OK**.

Pruebas reales realizadas:

- Bloqueo del teléfono de prueba con MAC Authentication (Deny + MAC): ping
  inalcanzable mientras duró la regla.
- Desbloqueo del teléfono: MAC eliminada y modo restaurado a Deshabilitado.
- Bloqueo manual real del proyector por 10 minutos desde el script y desde la
  API web: Deny activo con la MAC correcta.
- Desbloqueo real desde la API tras reemplazar la sesión del router: el cliente
  reautenticó solo y restauró el modo 0 con la lista Deny vacía.
- Lectura real del mapa de red del router con nombres, IP y MAC.
- Pruebas de interfaz en navegador: pestañas, edición de bloqueo, slider
  parental, omisión por hoy y actualización de MAC.
- Diagnóstico final: `mode=0`, lista Deny vacía, sin bloqueo ni supresión activos.
