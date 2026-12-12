"""Pruebas del cliente del router sin tocar la red real."""

from __future__ import annotations

import unittest
from unittest.mock import patch

import requests

from app.router import RouterClient, RouterError

MAC_PAGE = """
<FORM METHOD="POST" ACTION="/cgi-bin/wlan5_MACAuthentication.cgi">
<INPUT TYPE="HIDDEN" NAME="FltMacMode0" VALUE="1">
<input id="wlFltMacMode_5GDeny" name="wlFltMacMode" type="radio" value="1" checked />
</FORM>
"""

SESSION_EXPIRED_PAGE = """
<head>
<script language="javascript">
window.parent.location.href="/cgi-bin/logIn_soporte.cgi";
</script>
</head>
"""

# Algunos CGI del portal (network_map_draw.cgi) responden 302 sin cabecera
# Location y escriben el destino dentro del cuerpo.
BROKEN_LOGIN_REDIRECT_PAGE = """
<html><body>
Location: /cgi-bin/logIn_mhs.cgi
</body></html>
"""


class ChunkedRaw:
    """Simula el cuerpo y el cierre TLS abrupto del portal."""

    def __init__(self, chunks: list[bytes | Exception]):
        self.chunks = list(chunks)

    def read(self, size: int) -> bytes:
        if not self.chunks:
            return b""
        item = self.chunks.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def make_response(
    chunks: list[bytes | Exception],
    *,
    status_code: int = 200,
    url: str = "https://router.test/cgi-bin/test.cgi",
) -> requests.Response:
    response = requests.Response()
    response.status_code = status_code
    response.url = url
    response.encoding = "utf-8"
    response.raw = ChunkedRaw(chunks)
    return response


def make_router() -> RouterClient:
    return RouterClient("https://router.test", "secreto")


class RouterClientTests(unittest.TestCase):
    def test_read_response_keeps_body_after_abrupt_close(self):
        router = make_router()
        try:
            response = make_response(
                [b"<html>datos completos</html>", RuntimeError("cierre abrupto")]
            )
            text, error = router._read_response_text(response)
            self.assertEqual(text, "<html>datos completos</html>")
            self.assertIsInstance(error, RuntimeError)
        finally:
            router.close()

    def test_read_response_empty_body_reports_error(self):
        router = make_router()
        try:
            response = make_response([RuntimeError("sin datos")])
            text, error = router._read_response_text(response)
            self.assertEqual(text, "")
            self.assertIsInstance(error, RuntimeError)
        finally:
            router.close()

    def test_session_expired_page_is_detected(self):
        router = make_router()
        try:
            self.assertTrue(router._looks_like_session_expired(SESSION_EXPIRED_PAGE))
            self.assertFalse(router._looks_like_session_expired(MAC_PAGE))
        finally:
            router.close()

    def test_parse_mac_auth_mode_hidden_input(self):
        mode = RouterClient._parse_mac_auth_mode(MAC_PAGE, 0)
        self.assertEqual(mode, 1)

    def test_parse_mac_auth_mode_reversed_attributes(self):
        html = '<input value="2" type="hidden" name="FltMacMode0">'
        self.assertEqual(RouterClient._parse_mac_auth_mode(html, 0), 2)

    def test_parse_mac_auth_mode_falls_back_to_checked_radio(self):
        html = """
        <input id="wlFltMacMode_5GDisable" name="wlFltMacMode"
               type="radio" value="0" />
        <input id="wlFltMacMode_5GDeny" name="wlFltMacMode"
               type="radio" value="1" checked />
        """
        self.assertEqual(RouterClient._parse_mac_auth_mode(html, 0), 1)

    def test_mac_auth_band_paths_are_independent(self):
        self.assertEqual(
            RouterClient.mac_auth_main_path("2.4G"),
            "/cgi-bin/wlan_MACAuthentication.cgi",
        )
        self.assertEqual(
            RouterClient.mac_auth_main_path("5G"),
            "/cgi-bin/wlan5_MACAuthentication.cgi",
        )
        self.assertEqual(RouterClient.mac_auth_band_label("2.4G"), "2.4 GHz")
        self.assertEqual(RouterClient.mac_auth_band_label("5GHz"), "5 GHz")
        with self.assertRaises(ValueError):
            RouterClient.mac_auth_main_path("6G")

    def test_get_mac_auth_mode_reads_the_requested_band(self):
        router = make_router()
        seen: list[str] = []

        def fake_mac_main(band: str = "5G") -> str:
            seen.append(band)
            return MAC_PAGE

        try:
            router._mac_auth_main = fake_mac_main  # type: ignore[method-assign]
            self.assertEqual(router.get_mac_auth_mode(0, band="2.4G"), 1)
            self.assertEqual(router.get_mac_auth_mode(0, band="5G"), 1)
        finally:
            router.close()
        self.assertEqual(seen, ["2.4G", "5G"])

    def test_request_reauthenticates_when_session_was_replaced(self):
        router = make_router()
        try:
            router.session = QueuedSession(
                [
                    make_response([SESSION_EXPIRED_PAGE.encode("utf-8")]),
                    make_response([MAC_PAGE.encode("utf-8")]),
                ]
            )
            logins: list[bool] = []
            router.login = lambda: logins.append(True)  # type: ignore[method-assign]

            with patch("app.router.time.sleep"):
                response = router._request("GET", "/cgi-bin/wlan5_MACAuthentication.cgi")

            self.assertEqual(len(logins), 1)
            self.assertIn('NAME="FltMacMode0"', response.text)
        finally:
            router.close()

    def test_request_reauthenticates_when_redirect_location_is_in_body(self):
        router = make_router()
        try:
            router.session = QueuedSession(
                [
                    make_response(
                        [BROKEN_LOGIN_REDIRECT_PAGE.encode("utf-8")],
                        status_code=302,
                        url="https://router.test/cgi-bin/network_map_draw.cgi",
                    ),
                    make_response([MAC_PAGE.encode("utf-8")]),
                ]
            )
            logins: list[bool] = []
            router.login = lambda: logins.append(True)  # type: ignore[method-assign]

            with patch("app.router.time.sleep"):
                response = router._request("GET", "/cgi-bin/network_map_draw.cgi")

            self.assertEqual(len(logins), 1)
            self.assertIn('NAME="FltMacMode0"', response.text)
        finally:
            router.close()

    def test_redirect_location_from_body(self):
        self.assertEqual(
            RouterClient._redirect_location_from_body(BROKEN_LOGIN_REDIRECT_PAGE),
            "/cgi-bin/logIn_mhs.cgi",
        )
        self.assertIsNone(RouterClient._redirect_location_from_body(MAC_PAGE))

    def test_get_mac_auth_mode_retries_until_field_appears(self):
        router = make_router()
        try:
            pages = ["<html>marco incompleto</html>", MAC_PAGE]

            def fake_mac_main(band: str = "5G") -> str:
                return pages.pop(0)

            router._mac_auth_main = fake_mac_main  # type: ignore[method-assign]
            with patch("app.router.time.sleep"):
                mode = router.get_mac_auth_mode(0)
            self.assertEqual(mode, 1)
        finally:
            router.close()

    def test_get_mac_auth_mode_raises_after_three_invalid_pages(self):
        router = make_router()
        try:
            router._mac_auth_main = lambda band="5G": "<html>marco incompleto</html>"  # type: ignore[method-assign]
            with patch("app.router.time.sleep"):
                with self.assertRaises(RouterError):
                    router.get_mac_auth_mode(0)
        finally:
            router.close()


class QueuedSession:
    def __init__(self, responses: list[requests.Response]):
        self.responses = list(responses)

    def request(self, *args, **kwargs) -> requests.Response:
        return self.responses.pop(0)

    def close(self) -> None:
        return None


if __name__ == "__main__":
    unittest.main()
