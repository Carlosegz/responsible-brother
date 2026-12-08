# Resumen de implementación

## Objetivo

Convertir la automatización del proyector en una plataforma local de gestión de
pantallas para el router MitraStar:

- bloquear el proyector cuando proyector y tablet estén conectados;
- editar o programar el fin de un bloqueo activo;
- gestionar reglas parentales propias por dispositivo;
- detectar manualmente la nueva MAC de la tablet/iPad;
- auditar todo en SQLite y mostrarlo en un dashboard.

## Resultado

Implementación terminada en `D:\Documentos\Fast_AI_Local\MAC_Restriction`:

- Scheduler cada 30 minutos y tick de expiraciones/reglas parentales cada 30 s.
- Bloqueo real mediante **MAC Authentication** del router en modo **Deny**.
- Bloqueo manual por minutos o resto del día.
- Edición del bloqueo activo:
  - terminar ahora, con cooldown normal;
  - acotar por minutos;
  - acotar hasta el resto del día;
  - programar un fin con fecha y hora exactas.
- Control parental propio por dispositivo:
  - reglas por días y horario;
  - slider y entradas `HH:MM`/`24:00`;
  - rangos que cruzan medianoche;
  - habilitar/deshabilitar;
  - omitir solo por hoy y reactivar.
- Detección manual de nueva MAC:
  - consulta el mapa de red del router;
  - busca nombres que contengan `ipad`;
  - confirma la MAC manualmente;
  - guarda la MAC vigente y el historial en SQLite.
- Estadísticas:
  - cambios de MAC, promedio de días y gráfico mensual;
  - minutos bloqueados por día y dispositivo;
  - auditoría de bloqueos, ediciones, cambios de MAC y reglas parentales.
- Pruebas unitarias y de API: **43/43 OK**.
- UI validada en navegador sin errores JavaScript.

## Hallazgos técnicos importantes

### 1. MAC Authentication es el mecanismo de bloqueo

El orden correcto es:

1. Cambiar el modo a **Deny**.
2. Agregar la MAC a la lista Deny.

Si se agrega la MAC estando en Disable y luego se cambia a Deny, la MAC queda en
una lista que no se aplica. La configuración es global para 2.4 GHz y 5 GHz, así
que una sola lista Deny cubre ambas bandas.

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

1. Cada 30 minutos se consultan los clientes de 2.4 GHz y 5 GHz.
2. Si proyector y tablet están conectados, y no hay bloqueo, supresión o
   cooldown, se activa Deny y se agrega la MAC del proyector.
3. Cada 30 segundos se revisan expiraciones. Al cumplirse el fin programado se
   recalcula la lista Deny y se cierra el bloqueo.
4. El bloqueo manual exige ambos equipos conectados y permite minutos o resto
   del día.
5. `edit_active_block` permite:
   - `now`: termina el bloqueo y aplica cooldown;
   - `minutes`: fija un nuevo fin;
   - `rest_of_day`: fija la medianoche local;
   - `datetime`: programa fecha y hora exactas.
6. El desbloqueo manual crea una supresión temporal. Las reglas parentales
   activas no se desactivan con ese botón.

### Coordinador de MAC Authentication

`app/mac_auth.py` es la pieza central. Calcula la unión de MACs que deben estar
bloqueadas:

- MACs de bloqueos activos;
- MACs de dispositivos con reglas parentales activas.

Aplica solo diferencias, conserva el modo previo del router y lo restaura cuando
ya no queda ninguna MAC gestionada por la app. También serializa las
reconciliaciones para evitar carreras entre scheduler y dashboard.

### Control parental

`parental_rules` guarda dispositivo, días, minutos de inicio/fin y estado.
`parental_skips` guarda las omisiones por fecha local. `process_parental`:

- calcula reglas activas, incluyendo rangos nocturnos;
- abre/cierra sesiones para estadísticas;
- reconcilia la lista Deny;
- repara el router cada 5 minutos si hay reglas activas;
- reacciona a “omitir hoy” también en la cola después de medianoche.

La app no usa las reglas parentales del router. Si el PC se apaga con una regla
activa, el router mantiene la MAC en Deny hasta que la app vuelva a arrancar.

### Cambio de MAC de la tablet

`RouterClient.get_network_devices()` lee `network_map_draw.cgi`, que entrega
nombre, IP y MAC. El dashboard:

1. consulta el estado real de la tablet;
2. si está desconectada, busca nombres con `ipad`;
3. muestra candidatos y permite abrir otros dispositivos;
4. confirma la nueva MAC manualmente.

La MAC vigente se guarda en `device_macs`; `config.yaml` queda como respaldo
inicial. `mac_changes` guarda el historial. Las reglas parentales y los bloqueos
activos se reasignan al dispositivo usando la MAC nueva.

## Base de datos

`data/audit.db`:

- `blocks`: bloqueos, fin previsto, fin real, trigger y estado del router.
- `events`: bloqueos, desbloqueos, `block_edit`, `mac_change`, actor e IP.
- `suppressions`: desbloqueos manuales temporales.
- `device_macs`: MAC vigente cuando se actualizó desde el dashboard.
- `mac_changes`: historial de cambios de MAC.
- `parental_rules`: reglas parentales propias.
- `parental_skips`: omisiones por día.
- `parental_sessions`: historial de sesiones para el gráfico de minutos.
- `parental_events`: auditoría parental.
- `state`: última verificación, errores, cooldown y estado del coordinador.

## Dashboard

Tres pestañas:

- **Resumen**: estado, bloqueo activo, tiempo restante, acciones de bloqueo,
  edición/programación, gráficos y auditoría.
- **Control parental**: reglas, estado, omitir hoy, editar/eliminar, gráfico de
  minutos bloqueados y registro parental.
- **Tablet / MAC**: MAC actual, estadísticas de cambios, búsqueda por nombre
  “ipad”, confirmación manual, gráfico mensual e historial.

URL: `http://localhost:8080`

PIN inicial: `795522` (configurable en `.env`).

## Pruebas realizadas

| Prueba | Resultado |
|---|---|
| `python -m unittest discover -s tests -v` | 43/43 OK |
| Login real al router y lectura de clientes | OK |
| Lectura real del mapa de red con nombres/IP/MAC | OK |
| Lectura de MAC Authentication con sesión reemplazada | OK, reautentica solo |
| Lectura tolerante al cierre TLS abrupto | OK, conserva el cuerpo |
| Bloqueo manual real del proyector por 10 minutos | OK, Deny + MAC correcta |
| Desbloqueo real tras robo de sesión | OK, modo 0 y lista vacía |
| Coordinador con 1 y 2 MACs | OK, conserva modo hasta la última |
| Reglas parentales activas, omitidas y nocturnas | OK |
| Convivencia bloqueo + regla parental | OK, la MAC parental permanece |
| Cambio de MAC con regla parental activa | OK, migra la MAC bloqueada |
| Edición de bloqueo por minutos/fecha/ahora | OK |
| APIs `/api/block/<id>/edit`, `/api/parental/*`, `/api/devices/*` | OK |
| UI: pestañas, slider, omitir hoy, candidatos y edición | OK, sin errores JS |

No se aplicaron reglas parentales reales sobre la tablet para no interrumpir su
uso; esa parte se validó con router falso y pruebas de servicio/API.

## Archivos principales

```
config.yaml                 Configuración de dispositivos, tiempos y SSID
.env                        Credenciales y PIN (ignorado por git)
requirements.txt            Dependencias
run.py                      Dashboard + scheduler
app/config.py               Carga y validación
app/router.py               Cliente del portal, MAC Authentication y mapa de red
app/db.py                   SQLite, migraciones y consultas
app/mac_auth.py             Coordinador de la lista Deny
app/service.py              Bloqueos, edición, parental y cambio de MAC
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

- La MAC de la tablet se puede actualizar desde el dashboard; queda en SQLite y
  `config.yaml` se conserva como respaldo.
- `mac_auth.ssid_index: 0` corresponde a `ZAGU` / `ZAGU-5GHz`.
- El portal admite una sola sesión. Si otro proceso o el navegador inicia
  sesión, el cliente detecta la página de reemplazo y se reautentica solo.
- El cierre TLS abrupto del router se tolera al leer las respuestas.
- El PC debe estar encendido para que el scheduler y las reglas parentales
  funcionen. Si se apaga, el router conserva los Deny activos.
- No agregues reglas parentales en el router para los mismos equipos si usas el
  panel parental de la app.
- Si se expone el dashboard fuera de la LAN, usar HTTPS/VPN y cambiar el PIN.
- Las advertencias `InsecureRequestWarning` son esperadas por el certificado
  autofirmado del router y no afectan el funcionamiento.
