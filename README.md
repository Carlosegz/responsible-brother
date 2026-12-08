# Bloqueo automático por exceso de pantallas

Automatización local para el router MitraStar que detecta cuándo el **proyector**
y la **tablet** están conectados al mismo tiempo y bloquea el proyector durante
**2 horas**. Incluye:

- Verificación de dispositivos cada **30 minutos** por 2.4 GHz y 5 GHz.
- Bloqueo por MAC usando **MAC Authentication** del router (modo Deny).
- Desbloqueo automático a las 2 horas.
- Botón para **bloquear ahora** cuando ambos equipos están conectados, con
  duración en minutos o hasta el final del día.
- Botón y script para **levantar el bloqueo** por minutos o por el resto del día.
- Auditoría en **SQLite** con timestamps, actor, IP, MAC y user-agent.
- Dashboard web con gráficos, tablas y acción manual protegida por PIN.
- Las reglas parentales por horario que ya tienes configuradas **no se tocan**.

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

## 3. Ejecutar la automatización

```powershell
python run.py
```

Esto inicia al mismo tiempo:

- El **scheduler**: revisa cada 30 minutos y procesa expiraciones cada 30 segundos.
- El **dashboard**: `http://localhost:8080` (o `http://IP-DEL-PC:8080` desde otro equipo).

PIN inicial del dashboard: **795522**.

Si el proyector y la tablet están conectados en la primera verificación, el
proyector se bloqueará inmediatamente. Para probar sin bloquear usa:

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

## 5. Cómo funciona la decisión

Cada 30 minutos:

1. Consulta los clientes asociados en 2.4 GHz y 5 GHz.
2. Si **proyector y tablet** están conectados:
   - Si no hay bloqueo activo, no hay una excepción para hoy y no hay un
     bloqueo reciente en cooldown, activa **MAC Authentication en modo Deny**
     y agrega la MAC del proyector a la lista Deny.
   - Guarda en el bloqueo el modo previo y si se cambió, para poder restaurarlo.
   - Registra el bloqueo y su hora de fin (inicio + 2 horas).
3. Si hay un bloqueo activo y ya pasaron las 2 horas:
   - Quita la MAC del proyector de la lista Deny.
   - Restaura el modo anterior de MAC Authentication (normalmente Deshabilitado).
   - Registra el desbloqueo automático.
   - Deja un cooldown de un intervalo (30 min) antes de poder volver a bloquear.
4. Si el usuario pulsa **Bloquear proyector**:
   - Se consulta el estado actual del router; solo se permite si ambos están
     conectados.
   - Se activa Deny y se agrega la MAC del proyector.
   - Se registra el bloqueo con la duración elegida: minutos (1–1440) o hasta la
     medianoche local.
   - Al terminar la duración se quita la MAC y se restaura el modo anterior.
5. Si el usuario pulsa **Levantar bloqueo** o ejecuta el script:
   - Quita la MAC del proyector de la lista Deny.
   - Restaura el modo anterior de MAC Authentication.
   - Cierra el bloqueo activo, si existe.
   - Crea una **supresión** por los minutos elegidos o hasta la medianoche local.
   - La automatización se reanuda al terminar ese plazo.
6. Si no hay bloqueo activo y se levanta el bloqueo, se registra una excepción
   manual y se pausa la automatización por el tiempo elegido.

La configuración de MAC Authentication del router es compartida entre 2.4 GHz y
5 GHz: al aplicar Deny y agregar la MAC, el bloqueo cubre ambas bandas. Está
verificado con el teléfono de prueba conectado en 5 GHz y la regla aplicada desde
la página de 2.4 GHz.

> Si el modo de MAC Authentication está en **Allow**, la automatización se
> detiene y registra un error, porque cambiar a Deny invertiría la política de
> acceso. Cambia ese modo a Disable o Deny manualmente.

## 6. Base de datos

Archivo: `data/audit.db` (SQLite).

Tablas principales:

- `blocks`: cada bloqueo, MAC, inicio, fin previsto, fin real, motivo, trigger
  y `router_state` (modo previo de MAC Authentication para restaurar).
- `events`: auditoría de bloqueos, desbloqueos y excepciones manuales.
  Incluye `actor_name`, `actor_ip`, `actor_mac`, `user_agent` y `source`.
- `suppressions`: periodos de desbloqueo manual (minutos o resto del día).
- `state`: última verificación, último error, cooldown y estado interno.

## 7. Dashboard

- Estado de los dispositivos y última verificación.
- Bloqueo activo y tiempo restante.
- Desbloqueo activo y hora en que termina.
- Gráfico de eventos por día (14 días).
- Gráfico de motivos de desbloqueo (30 días).
- Ranking de personas que más desbloquean (30 días).
- Tabla de bloqueos recientes y auditoría completa.
- Botón **Bloquear proyector** con duración en minutos o resto del día.
- Botón **Levantar bloqueo** con duración en minutos o resto del día.
- El diálogo de bloqueo verifica la conectividad actual y deshabilita la
  confirmación si falta alguno de los dos dispositivos.

## 8. Seguridad y limitaciones

- El dashboard usa HTTP local. Si lo expones fuera de la LAN, ponlo detrás de
  HTTPS/VPN y cambia el PIN.
- El PIN protege el botón de desbloqueo, pero no reemplaza un sistema de
  autenticación fuerte.
- El PC que ejecuta `run.py` debe estar encendido para la automatización.
- La MAC de la tablet está configurada en `config.yaml`. Si cambias de equipo,
  actualízala ahí.
- `mac_auth.ssid_index: 0` corresponde a la red principal `ZAGU` / `ZAGU-5GHz`.
  Si los dispositivos están en otra SSID, cambia el índice (0, 1 o 2).
- Las advertencias `InsecureRequestWarning` son esperadas por el certificado
  autofirmado del router y no afectan el funcionamiento.
- El portal del router admite **una sola sesión activa**. Si abres el portal en
  el navegador o ejecutas un script mientras el dashboard está en uso, la sesión
  anterior se reemplaza. El cliente lo detecta y se reautentica automáticamente.
- El router cierra la conexión TLS de forma abrupta. El cliente conserva la
  respuesta completa aunque `requests`/`urllib3` reporten un error al final.

### Si aparece “No se pudo leer el modo de MAC Authentication”

Ese error se producía cuando el router devolvía una página de sesión reemplazada
o una página truncada. Ya está corregido con reautenticación y reintentos. Si
aun así aparece:

1. Cierra el portal del router en el navegador y cualquier otro script que esté
   usando la misma sesión.
2. Pulsa **Verificar de nuevo** o recarga el dashboard.
3. Revisa que `ROUTER_PASSWORD` en `.env` siga siendo correcta.

## 9. Pruebas

```powershell
python -m unittest discover -s tests -v
```

Cubren: bloqueo por ambos conectados, no duplicación, expiración a las 2 horas,
cooldown, bloqueo manual por minutos y por el resto del día, desbloqueo temporal,
supresión por minutos, modo Allow rechazado, fallos del router y dry-run. También
cubren la lectura tolerante al cierre TLS, la detección de sesión reemplazada, el
parseo del modo y la reautenticación automática. Actualmente son **29/29 pruebas
OK**.

Pruebas reales realizadas:

- Bloqueo del teléfono de prueba con MAC Authentication (Deny + MAC): ping
  inalcanzable mientras duró la regla.
- Desbloqueo del teléfono: MAC eliminada y modo restaurado a Deshabilitado.
- Bloqueo manual real del proyector por 10 minutos desde el script y desde la
  API web: Deny activo con la MAC correcta.
- Desbloqueo real desde la API tras reemplazar la sesión del router: el cliente
  reautenticó solo y restauró el modo 0 con la lista Deny vacía.
- Reglas parentales originales: 4/4 intactas.
- Diagnóstico final: `mode=0`, lista Deny vacía, sin bloqueo ni supresión activos.
