"""Cliente HTTP para el portal del router MitraStar."""

from __future__ import annotations

import hashlib
import html
import logging
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Iterable, Optional
from urllib.parse import urljoin

import requests
from requests.adapters import HTTPAdapter

from .utils import normalize_mac, strip_html_tags

LOGGER = logging.getLogger(__name__)


class RouterError(RuntimeError):
    """Error genérico de comunicación o de formato del router."""


class RouterAuthError(RouterError):
    """No fue posible autenticarse contra el router."""


class RouterRuleLimitError(RouterError):
    """La página de control parental ya tiene el máximo de reglas."""


@dataclass(frozen=True)
class ClientInfo:
    mac: str
    ip: Optional[str]
    band: str
    associated: bool


@dataclass(frozen=True)
class ParentalRule:
    index: int
    name: str
    mac: str
    days: tuple[str, ...]
    start: str
    stop: str


@dataclass(frozen=True)
class NetworkDevice:
    name: str
    ip: str | None
    mac: str


class RouterClient:
    """Cliente del portal. Mantiene una sesión y se reautentica si expira."""

    LOGIN_PATH = "/cgi-bin/logIn_mhs.cgi"
    PARENTAL_PATH = "/cgi-bin/controlparental.cgi"
    PARENTAL_ADD_PATH = "/cgi-bin/controlparental_add.cgi"
    DAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")

    def __init__(
        self,
        base_url: str,
        password: str,
        *,
        verify_tls: bool = False,
        timeout: float = 25.0,
    ):
        self.base_url = base_url.rstrip("/")
        self.password = password
        self.verify_tls = verify_tls
        self.timeout = timeout
        self.session = requests.Session()
        self.session.verify = verify_tls
        self.session.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/124.0 Safari/537.36"
                ),
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "es-CO,es;q=0.9,en;q=0.8",
            }
        )
        adapter = HTTPAdapter(max_retries=0)
        self.session.mount("https://", adapter)
        self.session.mount("http://", adapter)
        self.session.headers["Connection"] = "close"
        self._min_request_interval = 0.4
        self._last_request_at = 0.0
        # El portal del router mantiene estado de sesión y no soporta bien las
        # peticiones simultáneas. Un lock reentrante serializa el acceso desde
        # el scheduler y los hilos del dashboard.
        self._lock = threading.RLock()

    def configure(
        self,
        *,
        base_url: str | None = None,
        verify_tls: bool | None = None,
        timeout: float | None = None,
        password: str | None = None,
    ) -> None:
        """Aplica cambios de conexión sin recrear el cliente compartido."""
        with self._lock:
            if base_url is not None:
                new_url = base_url.rstrip("/")
                if new_url != self.base_url:
                    self.base_url = new_url
                    # Galletas del portal anterior no aplican al nuevo host.
                    self.session.cookies.clear()
            if verify_tls is not None:
                self.verify_tls = bool(verify_tls)
                self.session.verify = self.verify_tls
            if timeout is not None:
                self.timeout = float(timeout)
            if password is not None:
                self.password = password

    # ------------------------------------------------------------------
    # Sesión
    # ------------------------------------------------------------------
    def _url(self, path: str) -> str:
        return urljoin(self.base_url + "/", path.lstrip("/"))

    def _referer(self, path: str) -> str:
        return self._url(path)

    def _throttle(self) -> None:
        """Evita ráfagas contra el mini_httpd del router, que es frágil."""
        elapsed = time.monotonic() - self._last_request_at
        if elapsed < self._min_request_interval:
            time.sleep(self._min_request_interval - elapsed)
        self._last_request_at = time.monotonic()

    def _read_response_text(
        self, response: requests.Response
    ) -> tuple[str, Exception | None]:
        """Lee el cuerpo sin fallar por el cierre TLS abrupto del router.

        El portal MitraStar cierra la conexión sin enviar ``close_notify``.
        urllib3 puede lanzar un error al intentar leer el último bloque aunque
        los datos ya hayan llegado completos. Acumulamos todo lo recibido y
        solo propagamos el error si no llegó ningún byte.
        """
        data = bytearray()
        read_error: Exception | None = None
        try:
            while True:
                chunk = response.raw.read(8192)
                if not chunk:
                    break
                data.extend(chunk)
        except Exception as exc:
            read_error = exc

        if not data:
            return "", read_error

        # Reutiliza la decodificación normal de requests (encoding, etc.).
        response._content = bytes(data)
        response._content_consumed = True
        if read_error is not None:
            LOGGER.debug(
                "Cierre abrupto de %s tras %s bytes; respuesta conservada.",
                response.url,
                len(data),
            )
        return response.text, read_error

    def login(self) -> None:
        LOGGER.info("Autenticando contra el router %s", self.base_url)
        with self._lock:
            login_page = None
            login_text = ""
            last_error: Exception | None = None
            for attempt in range(3):
                self._throttle()
                try:
                    login_page = self.session.get(
                        self._url(self.LOGIN_PATH),
                        timeout=self.timeout,
                        allow_redirects=True,
                        verify=self.verify_tls,
                        stream=True,
                    )
                except requests.RequestException as exc:
                    last_error = exc
                    LOGGER.warning(
                        "Fallo abriendo el login del router (intento %s/3): %s",
                        attempt + 1,
                        exc,
                    )
                    time.sleep(1.5 * (attempt + 1))
                    continue

                login_text, read_error = self._read_response_text(login_page)
                login_page.close()
                if not login_text and read_error is not None:
                    last_error = read_error
                    login_page = None
                    LOGGER.warning(
                        "Respuesta vacía del login del router (intento %s/3): %s",
                        attempt + 1,
                        read_error,
                    )
                    time.sleep(1.5 * (attempt + 1))
                    continue
                break
            if login_page is None:
                raise RouterError(
                    f"No se pudo abrir el login del router: {last_error}"
                ) from last_error

            if login_page.status_code != 200:
                raise RouterAuthError(
                    f"El login del router respondió HTTP {login_page.status_code}."
                )

            sid_match = re.search(r"var\s+sid\s*=\s*'([^']+)'", login_text)
            if not sid_match:
                raise RouterAuthError(
                    "No se encontró el identificador de sesión (sid) en la página de login."
                )
            sid = sid_match.group(1)
            password_hash = hashlib.md5(
                f"{self.password}:{sid}".encode("utf-8")
            ).hexdigest()

            data = {
                "sessionKey": "",
                "syspasswd": password_hash,
                "syspasswd_1": "",
                "leaveBlur": "0",
                "submitValue": "1",
                "Submit": "Entrar",
            }
            response = None
            response_text = ""
            last_error = None
            for attempt in range(3):
                self._throttle()
                try:
                    response = self.session.post(
                        self._url(self.LOGIN_PATH),
                        data=data,
                        headers={"Referer": self._url(self.LOGIN_PATH)},
                        timeout=self.timeout,
                        allow_redirects=False,
                        verify=self.verify_tls,
                        stream=True,
                    )
                except requests.RequestException as exc:
                    last_error = exc
                    LOGGER.warning(
                        "Fallo enviando el login al router (intento %s/3): %s",
                        attempt + 1,
                        exc,
                    )
                    time.sleep(1.5 * (attempt + 1))
                    continue

                response_text, read_error = self._read_response_text(response)
                response.close()
                if not response_text and read_error is not None:
                    last_error = read_error
                    response = None
                    LOGGER.warning(
                        "Respuesta vacía al enviar el login (intento %s/3): %s",
                        attempt + 1,
                        read_error,
                    )
                    time.sleep(1.5 * (attempt + 1))
                    continue
                break
            if response is None:
                raise RouterError(
                    f"Error enviando el login al router: {last_error}"
                ) from last_error

            if self.session.cookies.get("COOKIE_SESSION_KEY"):
                LOGGER.info("Sesión del router iniciada correctamente.")
                return

            if (
                "Password is wrong" in response_text
                or "Contraseña incorrecta" in response_text
            ):
                raise RouterAuthError("El router rechazó la contraseña configurada.")
            raise RouterAuthError(
                "El router no entregó la cookie de sesión. "
                "Verifica ROUTER_PASSWORD y que el portal esté disponible."
            )

    def _looks_like_login(self, text: str) -> bool:
        return "syspasswd" in text and "logIn_mhs.cgi" in text

    @staticmethod
    def _redirect_location_from_body(text: str) -> str | None:
        """Extrae un redirect que algunos CGI devuelven dentro del cuerpo.

        ``network_map_draw.cgi`` responde HTTP 302 sin cabecera ``Location``
        cuando la sesión ya no es válida; en su lugar escribe una línea
        ``Location: /cgi-bin/logIn_mhs.cgi`` dentro del HTML. Sin este respaldo
        el cliente ve una redirección vacía y no intenta reautenticarse.
        """
        match = re.search(r"(?im)^\s*Location:\s*([^\s<]+)", text)
        return match.group(1).strip() if match else None

    def _looks_like_session_expired(self, text: str) -> bool:
        """Detecta la página de sesión reemplazada que devuelve el router.

        El portal admite una sola sesión. Cuando otro proceso entra, las
        peticiones de la sesión anterior reciben HTTP 200 con un pequeño
        HTML que redirige a ``logIn_soporte.cgi``.
        """
        if not text:
            return False
        lowered = text.lower()
        if "login_soporte.cgi" in lowered:
            return True
        return (
            "window.parent.location.href" in lowered
            and "login" in lowered
        )

    def _request(
        self,
        method: str,
        path: str,
        *,
        data: Any = None,
        referer: str | None = None,
        retry_auth: bool = True,
    ) -> requests.Response:
        headers: dict[str, str] = {}
        if referer:
            headers["Referer"] = self._referer(referer)

        attempts = 3 if method.upper() == "GET" else 1
        response: requests.Response | None = None
        response_text = ""
        last_error: Exception | None = None
        with self._lock:
            for attempt in range(attempts):
                self._throttle()
                try:
                    response = self.session.request(
                        method,
                        self._url(path),
                        data=data,
                        headers=headers,
                        timeout=self.timeout,
                        allow_redirects=False,
                        verify=self.verify_tls,
                        stream=True,
                    )
                except requests.RequestException as exc:
                    last_error = exc
                    if attempt + 1 < attempts:
                        LOGGER.warning(
                            "Fallo de red en %s (intento %s/%s): %s",
                            path,
                            attempt + 1,
                            attempts,
                            exc,
                        )
                        time.sleep(1.2 * (attempt + 1))
                    continue

                response_text, read_error = self._read_response_text(response)
                response.close()
                if not response_text and read_error is not None:
                    last_error = read_error
                    response = None
                    if attempt + 1 < attempts:
                        LOGGER.warning(
                            "Respuesta vacía en %s (intento %s/%s): %s",
                            path,
                            attempt + 1,
                            attempts,
                            read_error,
                        )
                        time.sleep(1.2 * (attempt + 1))
                    continue
                break
            if response is None:
                raise RouterError(
                    f"Error de red con {path}: {last_error}"
                ) from last_error

            if response.status_code in {301, 302, 303, 307, 308}:
                location = response.headers.get("Location", "")
                if not location:
                    location = self._redirect_location_from_body(response_text) or ""
                if retry_auth and (
                    "login" in location.lower() or "logIn" in location
                ):
                    LOGGER.info("La sesión del router expiró; reautenticando.")
                    self.login()
                    return self._request(
                        method, path, data=data, referer=referer, retry_auth=False
                    )
                raise RouterError(
                    f"Redirección inesperada en {path}: "
                    f"HTTP {response.status_code} -> {location}"
                )

            if response.status_code == 403 and retry_auth:
                LOGGER.info("HTTP 403 en %s; reintentando con nueva sesión.", path)
                self.login()
                return self._request(
                    method, path, data=data, referer=referer, retry_auth=False
                )

            if response.status_code >= 400:
                raise RouterError(
                    f"El router respondió HTTP {response.status_code} en {path}."
                )

            if self._looks_like_session_expired(response_text):
                if retry_auth:
                    LOGGER.info(
                        "La sesión del router fue reemplazada por otra; "
                        "reautenticando para %s.",
                        path,
                    )
                    self.login()
                    return self._request(
                        method, path, data=data, referer=referer, retry_auth=False
                    )
                raise RouterAuthError(
                    f"La sesión del router no es válida para {path}."
                )

            if self._looks_like_login(response_text):
                if retry_auth:
                    LOGGER.info(
                        "El router devolvió el login en %s; reautenticando.", path
                    )
                    self.login()
                    return self._request(
                        method, path, data=data, referer=referer, retry_auth=False
                    )
                raise RouterAuthError(f"La sesión no es válida para {path}.")

            return response

    # ------------------------------------------------------------------
    # Dispositivos conectados
    # ------------------------------------------------------------------
    @staticmethod
    def _parse_client_rows(html: str, band: str) -> list[ClientInfo]:
        clients: list[ClientInfo] = []
        rows = re.findall(r"<tr[^>]*>(.*?)</tr>", html, flags=re.S | re.I)
        for row in rows:
            mac_match = re.search(
                r'id="Sta_Info_MAC_Address[^"]*"[^>]*>([^<]+)<', row, re.I
            )
            if not mac_match:
                continue
            associated_match = re.search(
                r'id="Sta_Info_Associated_Value[^"]*"[^>]*>([^<]+)<', row, re.I
            )
            ip_match = re.search(
                r'id="Sta_Info_IP_Address[^"]*"[^>]*>([^<]+)<', row, re.I
            )
            try:
                mac = normalize_mac(mac_match.group(1).strip())
            except ValueError:
                continue
            associated = bool(
                associated_match
                and associated_match.group(1).strip().lower() == "yes"
            )
            clients.append(
                ClientInfo(
                    mac=mac,
                    ip=ip_match.group(1).strip() if ip_match else None,
                    band=band,
                    associated=associated,
                )
            )
        return clients

    def get_clients(self) -> list[ClientInfo]:
        """Devuelve los clientes de 2.4 GHz y 5 GHz, conectados o no."""
        sources = (
            (
                "/cgi-bin/wlan_staionInfo_list.cgi",
                "2.4G",
                "/cgi-bin/wlan_staionInfo.cgi",
            ),
            (
                "/cgi-bin/wlan5_staionInfo_list.cgi",
                "5G",
                "/cgi-bin/wlan_staionInfo.cgi",
            ),
        )
        all_clients: list[ClientInfo] = []
        for path, band, referer in sources:
            response = self._request("GET", path, referer=referer)
            all_clients.extend(self._parse_client_rows(response.text, band))
        return all_clients

    def connected_macs(self) -> set[str]:
        return {client.mac for client in self.get_clients() if client.associated}

    def get_network_devices(self) -> list[NetworkDevice]:
        """Devuelve los equipos del mapa de red con su nombre, IP y MAC.

        El mapa incluye el nombre configurado en el router (por ejemplo
        ``iPad-de-...``) o la IP cuando el equipo no reporta nombre.
        """
        response = self._request(
            "GET",
            "/cgi-bin/network_map_draw.cgi",
            referer="/cgi-bin/network_map.cgi",
        )
        found: dict[str, NetworkDevice] = {}
        for raw_name, raw_ip, raw_mac in re.findall(
            r"showElement\('([^']*)',\s*\d+,\s*'([^']*)',\s*'"
            r"([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5})',\s*\d+\)",
            response.text,
            re.I,
        ):
            try:
                mac = normalize_mac(raw_mac)
            except ValueError:
                continue
            name = html.unescape(raw_name).strip()
            ip = html.unescape(raw_ip).strip() or None
            device = NetworkDevice(name=name or (ip or mac), ip=ip, mac=mac)
            current = found.get(mac)
            if current is None or (current.name == current.ip and device.name != device.ip):
                found[mac] = device
        return sorted(found.values(), key=lambda item: item.name.lower())

    # ------------------------------------------------------------------
    # Reglas de control parental
    # ------------------------------------------------------------------
    @staticmethod
    def _parse_parental_rules(html: str) -> tuple[int, list[ParentalRule]]:
        count_match = re.search(
            r"var\s+currentCount\s*=\s*parseInt\(\s*\"(\d+)\"", html
        )
        current_count = int(count_match.group(1)) if count_match else 0

        rules: list[ParentalRule] = []
        rows = re.findall(r"<tr[^>]*>(.*?)</tr>", html, flags=re.S | re.I)
        for row in rows:
            index_match = re.search(r"removeEntry\((\d+)\)", row)
            if not index_match:
                continue
            cells = re.findall(r"<td[^>]*>(.*?)</td>", row, flags=re.S | re.I)
            if len(cells) < 11:
                continue
            cleaned = [strip_html_tags(cell) for cell in cells]
            name = cleaned[0]
            mac_raw = cleaned[1]
            try:
                mac = normalize_mac(mac_raw)
            except ValueError:
                mac = mac_raw.upper()
            day_flags = cleaned[2:9]
            days = tuple(
                day
                for day, flag in zip(RouterClient.DAY_NAMES, day_flags)
                if flag.strip().upper() == "X"
            )
            rules.append(
                ParentalRule(
                    index=int(index_match.group(1)),
                    name=name,
                    mac=mac,
                    days=days,
                    start=cleaned[9],
                    stop=cleaned[10],
                )
            )
        return current_count, rules

    def list_parental_rules(self) -> list[ParentalRule]:
        response = self._request("GET", self.PARENTAL_PATH, referer=self.PARENTAL_PATH)
        _, rules = self._parse_parental_rules(response.text)
        return rules

    def parental_rule_count(self) -> int:
        response = self._request("GET", self.PARENTAL_PATH, referer=self.PARENTAL_PATH)
        count, _ = self._parse_parental_rules(response.text)
        return count

    def add_parental_block(
        self,
        mac: str,
        name: str,
        *,
        days: Optional[Iterable[str]] = None,
        start: str = "00:00",
        stop: str = "23:59",
        max_rules: int = 20,
        ca_entry: int | None = None,
    ) -> ParentalRule:
        """Crea una regla de bloqueo absoluto (por defecto todos los días)."""
        normalized_mac = normalize_mac(mac)
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("El nombre de la regla no puede estar vacío.")
        if len(clean_name) > 17:
            raise ValueError("El nombre de la regla no puede superar 17 caracteres.")
        if not re.match(r"^\d{2}:\d{2}$", start) or not re.match(r"^\d{2}:\d{2}$", stop):
            raise ValueError("Las horas deben tener formato HH:MM.")
        if start > stop:
            raise ValueError(
                "La hora de inicio no puede ser mayor que la hora de fin; "
                "divide el bloqueo en dos reglas."
            )

        selected_days = tuple(days) if days is not None else self.DAY_NAMES
        invalid_days = [day for day in selected_days if day not in self.DAY_NAMES]
        if invalid_days:
            raise ValueError(f"Días inválidos: {invalid_days}")

        rules_before = self.list_parental_rules()
        current_count = len(rules_before)
        if current_count >= max_rules:
            raise RouterRuleLimitError(
                f"El router ya tiene {max_rules} reglas de control parental. "
                "Elimina alguna antes de que la automatización intente bloquear."
            )

        if ca_entry is None:
            occupied = {rule.index for rule in rules_before}
            free_slots = [
                slot for slot in range(1, max_rules + 1) if slot not in occupied
            ]
            if not free_slots:
                raise RouterRuleLimitError(
                    "No hay índices libres en la tabla de control parental."
                )
            ca_entry = free_slots[0] - 1

        start_hour, start_minute = start.split(":")
        stop_hour, stop_minute = stop.split(":")

        data: list[tuple[str, str]] = [
            ("Addflag", "1"),
            ("PCPenableck", "Enable"),
            # El formulario original envía CAEntry = currentCount (índice 0-based).
            # Tras eliminar reglas quedan huecos; se usa el primer índice libre
            # para no sobrescribir una regla existente.
            ("CAEntry", str(ca_entry)),
        ]
        for day in self.DAY_NAMES:
            data.append((f"FWRCfg_{day}_H", "Yes" if day in selected_days else "No"))
        data.extend(
            [
                ("serviceAction", "Block"),
                ("pcpname", clean_name),
                ("userselect", "1"),
                ("UserCustom", normalized_mac),
                ("FWRCfg_Start_hour", start_hour),
                ("FWRCfg_Start_minute", start_minute),
                ("FWRCfg_End_hour", stop_hour),
                ("FWRCfg_End_minute", stop_minute),
            ]
        )

        response = self._request(
            "POST",
            self.PARENTAL_ADD_PATH,
            data=data,
            referer=self.PARENTAL_ADD_PATH,
        )

        # El router aplica la regla de forma asíncrona; se reintenta por unos segundos.
        for _ in range(6):
            rules = self.list_parental_rules()
            for rule in rules:
                if rule.name == clean_name and rule.mac == normalized_mac:
                    if len(rules) <= current_count:
                        raise RouterError(
                            "El router no incrementó el número de reglas; "
                            "la nueva regla pudo haber sobrescrito una existente. "
                            "Revisa la lista antes de continuar."
                        )
                    LOGGER.info(
                        "Regla '%s' creada para %s (índice %s, total %s).",
                        clean_name,
                        normalized_mac,
                        rule.index,
                        len(rules),
                    )
                    return rule
            time.sleep(0.5)

        snippet = strip_html_tags(response.text)[:400]
        raise RouterError(
            "El router no confirmó la creación de la regla de bloqueo. "
            f"Respuesta: {snippet}"
        )

    def remove_parental_rule(self, name: str, mac: str | None = None) -> bool:
        """Elimina una regla por nombre (y MAC opcional). Devuelve si encontró alguna."""
        target_mac = normalize_mac(mac) if mac else None
        removed_any = False

        for _ in range(5):
            rules = self.list_parental_rules()
            matches = [
                rule
                for rule in rules
                if rule.name == name and (target_mac is None or rule.mac == target_mac)
            ]
            if not matches:
                return removed_any

            # Se elimina de mayor a menor índice para que no se desplacen las posiciones.
            for rule in sorted(matches, key=lambda item: item.index, reverse=True):
                remove_data: list[tuple[str, str]] = [
                    ("delFlag", "1"),
                    ("rm_lst", f"{rule.index},"),
                ]
                for position in range(1, 21):
                    remove_data.append(
                        ("rule_index", "1" if position == rule.index else "0")
                    )
                self._request(
                    "POST",
                    self.PARENTAL_PATH,
                    data=remove_data,
                    referer=self.PARENTAL_PATH,
                )
                removed_any = True
                time.sleep(0.5)

            remaining = self.list_parental_rules()
            still_there = [
                rule
                for rule in remaining
                if rule.name == name and (target_mac is None or rule.mac == target_mac)
            ]
            if not still_there:
                LOGGER.info("Regla '%s' eliminada del router.", name)
                return True

        raise RouterError(
            f"No se pudo eliminar la regla '{name}' del router después de varios intentos."
        )

    def rule_exists(self, name: str, mac: str | None = None) -> bool:
        target_mac = normalize_mac(mac) if mac else None
        for rule in self.list_parental_rules():
            if rule.name == name and (target_mac is None or rule.mac == target_mac):
                return True
        return False

    # ------------------------------------------------------------------
    # MAC Authentication (mecanismo de bloqueo de la automatización)
    # ------------------------------------------------------------------
    MAC_AUTH_BANDS = ("2.4G", "5G")
    MAC_AUTH_BAND_LABELS = {"2.4G": "2.4 GHz", "5G": "5 GHz"}
    # El portal expone una página independiente por banda. La lista Deny no es
    # compartida: hay que aplicar y verificar cada banda por separado.
    MAC_AUTH_MAIN_PATHS = {
        "2.4G": "/cgi-bin/wlan_MACAuthentication.cgi",
        "5G": "/cgi-bin/wlan5_MACAuthentication.cgi",
    }
    MAC_AUTH_MAIN_PATH = MAC_AUTH_MAIN_PATHS["5G"]
    MAC_AUTH_ADD_PATHS = {
        "2.4G": "/cgi-bin/wlan_macfilter_add.cgi",
        "5G": "/cgi-bin/wlan5_macfilter_add.cgi",
    }
    MAC_AUTH_ADD_PATH = MAC_AUTH_ADD_PATHS["5G"]
    MAC_AUTH_LIST_PATH = "/cgi-bin/wlan_mac_address_list.cgi"

    @classmethod
    def normalize_mac_auth_band(cls, band: str | None) -> str:
        key = str(band or "5G").strip().upper().replace(" ", "")
        aliases = {
            "2.4": "2.4G",
            "2.4GHZ": "2.4G",
            "24": "2.4G",
            "24G": "2.4G",
            "2G": "2.4G",
            "5": "5G",
            "5GHZ": "5G",
        }
        key = aliases.get(key, key)
        if key not in cls.MAC_AUTH_MAIN_PATHS:
            raise ValueError(f"Banda de MAC Authentication desconocida: {band!r}.")
        return key

    @classmethod
    def mac_auth_band_label(cls, band: str | None) -> str:
        return cls.MAC_AUTH_BAND_LABELS[cls.normalize_mac_auth_band(band)]

    @classmethod
    def mac_auth_main_path(cls, band: str | None = "5G") -> str:
        return cls.MAC_AUTH_MAIN_PATHS[cls.normalize_mac_auth_band(band)]

    @classmethod
    def mac_auth_add_path(cls, band: str | None = "5G") -> str:
        return cls.MAC_AUTH_ADD_PATHS[cls.normalize_mac_auth_band(band)]

    def _mac_auth_main(self, band: str = "5G") -> str:
        return self._request(
            "GET",
            self.mac_auth_main_path(band),
            referer="/cgi-bin/indexmain.cgi",
        ).text

    def _select_mac_auth_ssid(self, ssid_index: int, band: str = "5G") -> None:
        """Selecciona el SSID en la página de la banda antes de listar sus MACs."""
        path = self.mac_auth_main_path(band)
        self._request(
            "POST",
            path,
            data=[
                ("wlSsidIdx", str(int(ssid_index))),
                ("wlanWEPFlag", "2"),
            ],
            referer=path,
        )

    @staticmethod
    def _parse_mac_auth_mode(html: str, ssid_index: int) -> int | None:
        """Extrae el modo del campo oculto (o del radio marcado como respaldo)."""
        if not html:
            return None

        # Forma normal: <INPUT NAME="FltMacMode0" VALUE="0">
        match = re.search(
            rf"\bname\s*=\s*[\"']?FltMacMode{ssid_index}(?!\d)[\"']?"
            rf"[^>]*?\bvalue\s*=\s*[\"']?(\d)",
            html,
            re.I,
        )
        # Variante por si el router cambia el orden de los atributos.
        if not match:
            match = re.search(
                rf"\bvalue\s*=\s*[\"']?(\d)[\"']?[^>]*?"
                rf"\bname\s*=\s*[\"']?FltMacMode{ssid_index}(?!\d)[\"']?",
                html,
                re.I,
            )
        if match:
            return int(match.group(1))

        # Último recurso: el radio del formulario que está seleccionado.
        # En esta página el SSID 0 es el que se muestra por defecto.
        if ssid_index == 0:
            radio = re.search(
                r"<input[^>]*\bname\s*=\s*[\"']?wlFltMacMode[\"']?[^>]*?"
                r"\bvalue\s*=\s*[\"']?(\d)[\"']?[^>]*?\bchecked\b",
                html,
                re.I,
            )
            if radio:
                return int(radio.group(1))
        return None

    def get_mac_auth_mode(self, ssid_index: int = 0, *, band: str = "5G") -> int:
        band = self.normalize_mac_auth_band(band)
        last_length = 0
        for attempt in range(3):
            html = self._mac_auth_main(band)
            last_length = len(html)
            mode = self._parse_mac_auth_mode(html, ssid_index)
            if mode is not None:
                return mode
            LOGGER.warning(
                "Respuesta de MAC Authentication %s sin FltMacMode%s "
                "(intento %s/3, %s bytes).",
                self.mac_auth_band_label(band),
                ssid_index,
                attempt + 1,
                len(html),
            )
            if attempt < 2:
                time.sleep(0.7)
        raise RouterError(
            f"No se pudo leer el modo de MAC Authentication para SSID "
            f"{ssid_index} en {self.mac_auth_band_label(band)} (respuesta de "
            f"{last_length} bytes sin el campo FltMacMode{ssid_index})."
        )

    def get_mac_auth_entries(
        self,
        mode: int | None = None,
        ssid_index: int = 0,
        *,
        band: str = "5G",
    ) -> list[str]:
        band = self.normalize_mac_auth_band(band)
        if mode is None:
            mode = self.get_mac_auth_mode(ssid_index, band=band)
        # El listado usa el estado de la última página cargada; se refresca primero.
        text = ""
        for attempt in range(3):
            self._mac_auth_main(band)
            if int(ssid_index) != 0:
                self._select_mac_auth_ssid(int(ssid_index), band)
            response = self._request(
                "GET",
                f"{self.MAC_AUTH_LIST_PATH}?flitermode={int(mode)}",
                referer=self.mac_auth_main_path(band),
            )
            text = response.text
            if "</table>" in text.lower():
                break
            LOGGER.warning(
                "Lista de MACs %s incompleta (modo %s, intento %s/3, %s bytes).",
                self.mac_auth_band_label(band),
                mode,
                attempt + 1,
                len(text),
            )
            if attempt < 2:
                time.sleep(0.5)
        else:
            raise RouterError(
                f"No se pudo leer la lista de MACs para el modo {mode} en "
                f"{self.mac_auth_band_label(band)} (respuesta de {len(text)} bytes)."
            )

        found: set[str] = set()
        for raw in re.findall(
            r"([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5})", text
        ):
            try:
                found.add(normalize_mac(raw))
            except ValueError:
                continue
        return sorted(found)

    def set_mac_auth_mode(
        self, mode: int, ssid_index: int = 0, *, band: str = "5G"
    ) -> None:
        if mode not in {0, 1, 2}:
            raise ValueError("El modo de MAC Authentication debe ser 0, 1 o 2.")
        band = self.normalize_mac_auth_band(band)
        path = self.mac_auth_main_path(band)
        data = [
            ("saveflag", "1"),
            ("wlFltMacMode", str(mode)),
            ("wlSsidIdx", str(ssid_index)),
            ("wlanWEPFlag", "1"),
            ("disableWPS", "1"),
        ]
        self._request(
            "POST",
            path,
            data=data,
            referer=path,
        )
        for _ in range(5):
            if self.get_mac_auth_mode(ssid_index, band=band) == mode:
                LOGGER.info(
                    "MAC Authentication %s SSID %s en modo %s.",
                    self.mac_auth_band_label(band),
                    ssid_index,
                    mode,
                )
                return
            time.sleep(0.5)
        raise RouterError(
            f"El router no confirmó el modo {mode} de MAC Authentication "
            f"para SSID {ssid_index} en {self.mac_auth_band_label(band)}."
        )

    def _delete_mac_auth_entry(
        self, mac: str, ssid_index: int = 0, *, band: str = "5G"
    ) -> bool:
        normalized = normalize_mac(mac)
        band = self.normalize_mac_auth_band(band)
        path = self.mac_auth_main_path(band)
        data = [
            ("saveflag", "1"),
            ("delMAC", normalized),
            ("wlanWEPFlag", "4"),
            ("wlSsidIdx", str(ssid_index)),
            ("disableWPS", "1"),
        ]
        self._request(
            "POST",
            path,
            data=data,
            referer=path,
        )
        for _ in range(5):
            if normalized not in self.get_mac_auth_entries(
                1, ssid_index, band=band
            ):
                return True
            time.sleep(0.5)
        return False

    def prepare_mac_auth_block(
        self, mac: str, ssid_index: int = 0, *, band: str = "5G"
    ) -> dict[str, Any]:
        """Activa Deny y agrega la MAC. Devuelve el estado para revertir."""
        normalized = normalize_mac(mac)
        band = self.normalize_mac_auth_band(band)
        previous_mode = self.get_mac_auth_mode(ssid_index, band=band)
        if previous_mode == 2:
            raise RouterError(
                "MAC Authentication está en modo Allow. La automatización no "
                "puede cambiar a Deny sin invertir la política de acceso. "
                "Cambia manualmente el modo a Disable o Deny."
            )
        if previous_mode == 0:
            disabled_entries = self.get_mac_auth_entries(
                0, ssid_index, band=band
            )
            if disabled_entries:
                raise RouterError(
                    "MAC Authentication tiene MACs guardadas en la lista "
                    "deshabilitada. Activar Deny automáticamente podría bloquear "
                    "esos equipos. Revisa y vacía esa lista manualmente."
                )

        changed_mode = False
        added = False
        try:
            if previous_mode == 0:
                self.set_mac_auth_mode(1, ssid_index, band=band)
                changed_mode = True
            elif previous_mode != 1:
                raise RouterError(
                    f"Modo de MAC Authentication desconocido: {previous_mode}."
                )

            entries = self.get_mac_auth_entries(1, ssid_index, band=band)
            if normalized in entries:
                LOGGER.info(
                    "La MAC %s ya estaba en la lista Deny de %s.",
                    normalized,
                    self.mac_auth_band_label(band),
                )
            else:
                data = [
                    ("saveflag", "1"),
                    ("wlanWEPFlag", "3"),
                    ("MACAddr", normalized),
                    ("wlSsidIdx", str(ssid_index)),
                ]
                self._request(
                    "POST",
                    self.mac_auth_main_path(band),
                    data=data,
                    referer=f"{self.mac_auth_add_path(band)}?ssididx={ssid_index}",
                )
                added = True
                for _ in range(6):
                    if normalized in self.get_mac_auth_entries(
                        1, ssid_index, band=band
                    ):
                        break
                    time.sleep(0.5)
                else:
                    raise RouterError(
                        f"El router no confirmó la MAC {normalized} en la lista "
                        f"Deny de {self.mac_auth_band_label(band)}."
                    )
            LOGGER.info(
                "MAC Authentication bloqueando %s en %s (modo previo %s).",
                normalized,
                self.mac_auth_band_label(band),
                previous_mode,
            )
            return {
                "mechanism": "mac_auth",
                "mac": normalized,
                "ssid_index": ssid_index,
                "band": band,
                "previous_mode": previous_mode,
                "changed_mode": changed_mode,
                "added": added,
            }
        except Exception:
            # Intenta revertir lo que se alcanzó a cambiar.
            try:
                if added:
                    self._delete_mac_auth_entry(
                        normalized, ssid_index, band=band
                    )
                if changed_mode:
                    self.set_mac_auth_mode(
                        previous_mode, ssid_index, band=band
                    )
            except Exception:
                LOGGER.exception("No se pudo revertir MAC Authentication.")
            raise

    def release_mac_auth_blocks(
        self,
        macs: Iterable[str],
        state: dict[str, Any] | None = None,
        *,
        restore_mode: bool = True,
    ) -> list[str]:
        """Quita varias MACs de una banda manteniendo Deny hasta terminar.

        Si ``restore_mode`` es falso, deja el modo Deny activo para no
        desbloquear otras MACs que sigan en la lista. El coordinador lo usa en
        desbloqueos parciales y restaura al final si corresponde.

        Si alguna eliminación no se confirma, deja el modo Deny activo para que
        las MACs restantes sigan bloqueadas y el coordinador pueda reintentar.
        """
        state = state or {}
        previous_mode = int(state.get("previous_mode", 0))
        changed_mode = bool(state.get("changed_mode", previous_mode == 0))
        ssid_index = int(state.get("ssid_index", 0))
        band = self.normalize_mac_auth_band(str(state.get("band") or "5G"))
        normalized = {normalize_mac(mac) for mac in macs if mac}

        current_mode = self.get_mac_auth_mode(ssid_index, band=band)
        if current_mode == 2:
            raise RouterError(
                "MAC Authentication está en modo Allow; no se modificará "
                "automáticamente para no invertir la política."
            )

        entries = set(
            self.get_mac_auth_entries(1, ssid_index, band=band)
        )
        targets = normalized & entries
        if not targets:
            return []

        temporarily_deny = False
        if current_mode != 1:
            self.set_mac_auth_mode(1, ssid_index, band=band)
            temporarily_deny = True

        removed: list[str] = []
        failed: list[str] = []
        for mac in sorted(targets):
            try:
                if self._delete_mac_auth_entry(mac, ssid_index, band=band):
                    removed.append(mac)
                else:
                    failed.append(mac)
            except RouterError as exc:
                LOGGER.warning(
                    "No se pudo quitar %s de %s: %s",
                    mac,
                    self.mac_auth_band_label(band),
                    exc,
                )
                failed.append(mac)

        if failed:
            # No se restaura el modo: las MACs que quedaron deben seguir
            # bloqueadas hasta que el siguiente intento las confirme fuera.
            raise RouterError(
                f"No se pudieron quitar de {self.mac_auth_band_label(band)}: "
                + ", ".join(sorted(failed))
            )

        if restore_mode:
            if changed_mode:
                self.set_mac_auth_mode(previous_mode, ssid_index, band=band)
            elif temporarily_deny:
                self.set_mac_auth_mode(current_mode, ssid_index, band=band)

        for mac in removed:
            LOGGER.info(
                "MAC Authentication liberó %s de %s.",
                mac,
                self.mac_auth_band_label(band),
            )
        return removed

    def release_mac_auth_block(
        self, mac: str, state: dict[str, Any] | None = None
    ) -> bool:
        """Quita la MAC de la lista Deny y restaura el modo previo si aplica."""
        normalized = normalize_mac(mac)
        return normalized in self.release_mac_auth_blocks([normalized], state)

    def get_mac_auth_snapshot(
        self, ssid_index: int = 0, *, band: str = "5G"
    ) -> dict[str, Any]:
        band = self.normalize_mac_auth_band(band)
        mode = self.get_mac_auth_mode(ssid_index, band=band)
        return {
            "ssid_index": ssid_index,
            "band": band,
            "band_label": self.mac_auth_band_label(band),
            "mode": mode,
            "deny_entries": self.get_mac_auth_entries(
                1, ssid_index, band=band
            ),
            "allow_entries": self.get_mac_auth_entries(
                2, ssid_index, band=band
            ),
        }

    def close(self) -> None:
        self.session.close()
