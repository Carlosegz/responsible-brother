# Bloqueo automático por exceso de pantallas

Automatización local para el router MitraStar que detecta cuándo el **proyector**
y la **tablet** están conectados al mismo tiempo y bloquea el proyector durante
**2 horas**. Incluye:

- Verificación de dispositivos cada **30 minutos** por 2.4 GHz y 5 GHz.
- Bloqueo por MAC usando **MAC Authentication** del router (modo Deny).
- Desbloqueo automático a las 2 horas.
- Botón y script para **levantar el bloqueo por el resto del día**.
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
| `scripts/unblock_day.py` | Levanta el bloqueo y evita bloqueos automáticos hasta medianoche. |
| `scripts/block_now.py` | Bloquea manualmente el proyector durante 2 horas. |
| `scripts/check_now.py` | Ejecuta una verificación puntual. |
| `scripts/check_now.py --dry-run` | Solo informa, no modifica nada. |
| `scripts/router_diagnostics.py` | Muestra clientes, MAC Authentication y reglas parentales. |
| `scripts/router_smoke_test.py` | Prueba el alta/baja de una regla parental temporal (diagnóstico). |

Ejemplos:

```powershell
python scripts/unblock_day.py --actor "Juan Pérez" --reason "Tarea escolar"
python scripts/block_now.py --actor "Juan Pérez" --reason "Prueba"
python scripts/check_now.py --dry-run
```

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
4. Si el usuario pulsa **Levantar bloqueo por hoy** o ejecuta el script:
   - Quita la MAC del proyector de la lista Deny.
   - Restaura el modo anterior de MAC Authentication.
   - Cierra el bloqueo activo, si existe.
   - Crea una **supresión** hasta la medianoche local.
   - No se vuelve a bloquear automáticamente hasta el día siguiente.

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
- `suppressions`: días en que se levantó el bloqueo manualmente.
- `state`: última verificación, último error, cooldown y estado interno.

## 7. Dashboard

- Estado de los dispositivos y última verificación.
- Bloqueo activo y tiempo restante.
- Excepción activa por el resto del día.
- Gráfico de eventos por día (14 días).
- Gráfico de motivos de desbloqueo (30 días).
- Ranking de personas que más desbloquean (30 días).
- Tabla de bloqueos recientes y auditoría completa.
- Botón **Levantar bloqueo por hoy**, con nombre y motivo.

## 8. Seguridad y limitaciones

- El dashboard usa HTTP local. Si lo expones fuera de la LAN, ponlo detrás de
  HTTPS/VPN y cambia el PIN.
- El PIN protege el botón de desbloqueo, pero no reemplaza un sistema de
  autenticación fuerte.
- El PC que ejecuta `run.py` debe estar encendido para la automatización.
- La MAC de la tablet se infirió de la lista original de dos dispositivos.
  Si no es correcta, cámbiala en `config.yaml`.
- `mac_auth.ssid_index: 0` corresponde a la red principal `ZAGU` / `ZAGU-5GHz`.
  Si los dispositivos están en otra SSID, cambia el índice (0, 1 o 2).
- Las advertencias `InsecureRequestWarning` son esperadas por el certificado
  autofirmado del router y no afectan el funcionamiento.

## 9. Pruebas

```powershell
python -m unittest discover -s tests -v
```

Cubren: bloqueo por ambos conectados, no duplicación, expiración a las 2 horas,
cooldown, desbloqueo manual, supresión por el día, modo Allow rechazado, fallos
del router y dry-run.

Pruebas reales realizadas:

- Bloqueo del teléfono de prueba con MAC Authentication (Deny + MAC): ping
  inalcanzable mientras duró la regla.
- Desbloqueo del teléfono: MAC eliminada y modo restaurado a Deshabilitado.
- Reglas parentales originales: 4/4 intactas.
- Diagnóstico final: `mode=0`, lista Deny vacía.
