"""
osinergmin_scraper.py
=====================
Flujo HTTP:
  1. Playwright  → login con reCAPTCHA (headless=False o 2captcha)
  2. requests    → transfiere cookies
  3. GET servlet → 302 → opsimple_listado_lista.jsp  (página 1, hid_busqueda=1)
  4. GET servlet → 302 → opsimple_listado_lista.jsp  (páginas 2..N, hid_busqueda=0)
  5. BeautifulSoup → parsea tabla en cada página
"""

import asyncio
import logging
import time
import re
from datetime import datetime
from typing import Optional

import requests
from bs4 import BeautifulSoup
from playwright.async_api import async_playwright

# ── Logging ───────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger(__name__)

# ── URLs ──────────────────────────────────────────────────────────────────────
BASE_SEG    = "https://pvo.osinergmin.gob.pe/seguridad"
BASE_SCOP   = "https://pvo.osinergmin.gob.pe/scop6"

LOGIN_URL   = f"{BASE_SEG}/login"
VALIDA_URL  = f"{BASE_SEG}/autenticacion/validaSegUsuario"
SESION_URL  = f"{BASE_SEG}/homeController/validaSesion"

LISTADO_JSP = f"{BASE_SCOP}/jsp/ordenes/opsimple_listado.jsp"
SERVLET_URL = f"{BASE_SCOP}/servlet/com.osinerg.scop.servlets.OrdenPedidoListarServlet"
LISTA_JSP   = f"{BASE_SCOP}/jsp/ordenes/opsimple_listado_lista.jsp"


# ══════════════════════════════════════════════════════════════════════════════
class OsinergminScraper:
    """
    Uso:
        scraper = OsinergminScraper()
        await scraper.login("16481000", "Fidela321")
        ordenes = scraper.get_ordenes_all(datetime(2026,2,25), datetime(2026,3,27))
        scraper.close()
    """

    def __init__(self, headless: bool = False):
        """
        headless=False  → abre Chrome visible para que puedas resolver el
                          reCAPTCHA manualmente (recomendado).
        headless=True   → requiere integración con 2captcha/anticaptcha.
        """
        self.headless = headless
        self.session: Optional[requests.Session] = None
        self._playwright = None
        self._browser = None

    # ──────────────────────────────────────────────────────────────────────────
    # 1. LOGIN
    # ──────────────────────────────────────────────────────────────────────────
    async def login(self, user: str, password: str) -> None:
        """
        Peticiones involucradas:
          GET  /seguridad/login
          POST /seguridad/login  (j_username, j_password, g-recaptcha-response)
          GET  /seguridad/autenticacion/validaSegUsuario   (redirect post-login)
          GET  /seguridad/homeController/validaSesion
        """
        log.info("Abriendo navegador para login…")
        self._playwright = await async_playwright().start()
        self._browser    = await self._playwright.chromium.launch(
            headless=self.headless,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        context = await self._browser.new_context(
            locale="es-PE",
            viewport={"width": 1280, "height": 800},
        )
        page = await context.new_page()

        # ── GET /seguridad/login
        log.info(f"GET {LOGIN_URL}")
        await page.goto(LOGIN_URL, wait_until="networkidle")

        # ── Rellena credenciales
        await page.fill("#j_username", user)
        await page.fill("#j_password", password)
        log.info("Credenciales ingresadas.")

        if not self.headless:
            log.warning(
                ">>> Resuelve el reCAPTCHA en el navegador y luego "
                "haz clic en 'Ingresar'. Esperando hasta 120 s…"
            )

        # ── Espera a que la URL cambie (sale del /login)
        # wait_for_url con lambda falla en algunos entornos Windows;
        # usamos polling manual cada 1 segundo hasta 120 s.
        import asyncio as _asyncio
        timeout_s = 120
        for _ in range(timeout_s):
            await _asyncio.sleep(1)
            current = page.url
            if "login" not in current:
                break
        else:
            raise TimeoutError(
                f"El login no completó en {timeout_s}s. "
                f"URL actual: {page.url}"
            )

        log.info(f"Login OK → URL actual: {page.url}")

        # ── Espera a que cargue completamente el home
        try:
            await page.wait_for_load_state("networkidle", timeout=15_000)
        except Exception:
            pass  # si ya cargó, ignoramos el timeout

        # ── GET /seguridad/homeController/validaSesion  (ping sesión)
        # El JS del home lo llama automáticamente; lo forzamos también
        # para asegurarnos de que la sesión quede "caliente".
        response = await page.evaluate(
            """async () => {
                const r = await fetch('/seguridad/homeController/validaSesion');
                return await r.json();
            }"""
        )
        log.info(f"validaSesion → {response}")

        # ── Transfiere cookies Playwright → requests.Session
        cookies = await context.cookies()
        self.session = self._build_session(cookies)
        log.info(f"Cookies transferidas: {list(self.session.cookies.keys())}")

        # ── Carga el JSP del formulario para "inicializar" la sesión SCOP
        # (equivale a abrir la ventana popup del menú)
        log.info(f"GET {LISTADO_JSP}  (inicializa sesión SCOP)")
        r = self.session.get(LISTADO_JSP)
        r.raise_for_status()
        log.info(f"  → {r.status_code}")

    # ──────────────────────────────────────────────────────────────────────────
    # 2. OBTENER UNA PÁGINA DE ÓRDENES
    # ──────────────────────────────────────────────────────────────────────────
    def get_ordenes_pagina(
        self,
        inicio: datetime,
        fin: datetime,
        pagina: int = 1,
    ) -> tuple[list[dict], int]:
        """
        Retorna (lista_ordenes, total_paginas).

        Peticiones involucradas:
          GET  /scop6/servlet/...OrdenPedidoListarServlet?params
               → 302 redirect →
          GET  /scop6/jsp/ordenes/opsimple_listado_lista.jsp
               (el servidor guarda resultados en sesión HttpSession de Java)
        """
        self._check_session()

        params = {
            "hid_mayorista": "-1",
            "hid_default":   "1",
            "hid_pagina":    str(pagina),
            # hid_busqueda=1 → nueva búsqueda (aplica filtros de fecha)
            # hid_busqueda=0 → solo paginación (usa datos en sesión)
            "hid_busqueda":  "1" if pagina == 1 else "0",
            "txt_autorizacion":   "",
            "numeroOrdenPedido":  "",
            "cmb_estado":         "",
            "cmb_mayorista":      "-1",
            "txt_fecini": inicio.strftime("%d/%m/%Y"),
            "txt_fecfin": fin.strftime("%d/%m/%Y"),
        }

        headers = {
            "Referer": LISTADO_JSP,
        }

        log.info(
            f"GET servlet  página={pagina}  "
            f"{inicio.strftime('%d/%m/%Y')} → {fin.strftime('%d/%m/%Y')}"
        )

        # requests sigue automáticamente el 302 → opsimple_listado_lista.jsp
        resp = self.session.get(
            SERVLET_URL,
            params=params,
            headers=headers,
            allow_redirects=True,
        )
        resp.raise_for_status()

        log.info(f"  URL final: {resp.url}  ({resp.status_code})")

        if "sesionExpiro" in resp.url or "expirada" in resp.text.lower():
            raise SessionExpiredError("La sesión SCOP expiró.")

        ordenes, total_paginas = self._parse_lista(resp.text)
        log.info(f"  → {len(ordenes)} órdenes  |  total_páginas={total_paginas}")
        return ordenes, total_paginas

    # ──────────────────────────────────────────────────────────────────────────
    # 3. PAGINACIÓN AUTOMÁTICA
    # ──────────────────────────────────────────────────────────────────────────
    def get_ordenes_all(
        self,
        inicio: datetime,
        fin: datetime,
        delay: float = 0.5,
    ) -> list[dict]:
        """Itera todas las páginas y retorna todas las órdenes."""
        todas = []
        pagina = 1

        while True:
            ordenes, total_paginas = self.get_ordenes_pagina(inicio, fin, pagina)
            todas.extend(ordenes)

            if pagina >= total_paginas or not ordenes:
                break

            pagina += 1
            time.sleep(delay)          # pausa cortés entre peticiones

        log.info(f"Total órdenes obtenidas: {len(todas)}")
        return todas

    # ──────────────────────────────────────────────────────────────────────────
    # 4. PARSEO HTML
    # ──────────────────────────────────────────────────────────────────────────
    def _parse_lista(self, html: str) -> tuple[list[dict], int]:
        """
        Parsea opsimple_listado_lista.jsp.

        Estructura de la tabla de datos:
          Columnas fijas (según el HTML real):
            Codigo Autorizacion | Empresa Mayorista | Canal |
            Fecha de Pedido     | Estado            | (iconos)
        """
        soup = BeautifulSoup(html, "html.parser")

        # ── Total de páginas: viene del <select name="cmb_paginacion">
        total_paginas = 1
        select = soup.find("select", {"name": "cmb_paginacion"})
        if select:
            opciones = select.find_all("option")
            total_paginas = len(opciones) if opciones else 1

        # ── Tabla principal (la segunda tabla de la página)
        tablas = soup.find_all("table")
        tabla_datos = None
        for t in tablas:
            filas = t.find_all("tr")
            # La tabla de datos tiene cabecera con "Codigo Autorizacion"
            if filas and "Codigo Autorizacion" in filas[0].get_text():
                tabla_datos = t
                break

        if not tabla_datos:
            log.warning("No se encontró la tabla de datos en la respuesta.")
            return [], total_paginas

        filas = tabla_datos.find_all("tr")
        if len(filas) <= 1:
            return [], total_paginas

        # Extrae headers de la primera fila
        headers_raw = [
            th.get_text(strip=True)
            for th in filas[0].find_all(["th", "td"])
        ]
        # Solo columnas de datos (descarta columnas de iconos vacías)
        COLUMNAS_DATOS = {
            "Codigo Autorizacion",
            "Empresa Mayorista",
            "Canal",
            "Fecha de Pedido",
            "Estado",
        }

        ordenes = []
        for fila in filas[1:]:
            celdas = fila.find_all("td")
            if not celdas:
                continue

            valores = [c.get_text(strip=True) for c in celdas]

            # Mapea usando los headers
            if len(headers_raw) == len(valores):
                row = {
                    h: v
                    for h, v in zip(headers_raw, valores)
                    if h in COLUMNAS_DATOS
                }
            else:
                # Fallback por posición (columnas conocidas)
                row = {
                    "Codigo Autorizacion": valores[0] if len(valores) > 0 else "",
                    "Empresa Mayorista":   valores[1] if len(valores) > 1 else "",
                    "Canal":               valores[2] if len(valores) > 2 else "",
                    "Fecha de Pedido":     valores[3] if len(valores) > 3 else "",
                    "Estado":              valores[4] if len(valores) > 4 else "",
                }

            # Filtra filas vacías
            if any(row.values()):
                ordenes.append(row)

        return ordenes, total_paginas

    # ──────────────────────────────────────────────────────────────────────────
    # 5. HELPERS
    # ──────────────────────────────────────────────────────────────────────────
    @staticmethod
    def _build_session(playwright_cookies: list[dict]) -> requests.Session:
        session = requests.Session()
        session.headers.update({
            "User-Agent":      "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                               "AppleWebKit/537.36 (KHTML, like Gecko) "
                               "Chrome/124.0 Safari/537.36",
            "Accept":          "text/html,application/xhtml+xml,*/*",
            "Accept-Language": "es-PE,es;q=0.9",
        })
        for c in playwright_cookies:
            session.cookies.set(
                c["name"],
                c["value"],
                domain=c.get("domain", ""),
                path=c.get("path", "/"),
            )
        return session

    def _check_session(self) -> None:
        if self.session is None:
            raise RuntimeError("Sin sesión activa. Llama a await login() primero.")

    async def close(self) -> None:
        if self._browser:
            await self._browser.close()
        if self._playwright:
            await self._playwright.stop()
        log.info("Navegador cerrado.")


# ══════════════════════════════════════════════════════════════════════════════
class SessionExpiredError(Exception):
    pass


# ══════════════════════════════════════════════════════════════════════════════
# MAIN
# ══════════════════════════════════════════════════════════════════════════════
async def main():
    scraper = OsinergminScraper(headless=False)   # False = resuelves captcha tú

    try:
        # ── Paso 1: Login
        await scraper.login("16481000", "Fidela321")

        # ── Paso 2: Obtener todas las órdenes
        ordenes = scraper.get_ordenes_all(
            inicio=datetime(2026, 2, 25),
            fin=datetime(2026, 3, 27),
        )

        # ── Paso 3: Mostrar resultados
        print(f"\n{'='*70}")
        print(f"{'CÓDIGO AUTORIZACIÓN':<20} {'EMPRESA MAYORISTA':<35} {'ESTADO':<15} FECHA")
        print(f"{'='*70}")
        for o in ordenes:
            print(
                f"{o.get('Codigo Autorizacion',''):<20} "
                f"{o.get('Empresa Mayorista','')[:34]:<35} "
                f"{o.get('Estado',''):<15} "
                f"{o.get('Fecha de Pedido','')}"
            )
        print(f"{'='*70}")
        print(f"Total: {len(ordenes)} órdenes")

        # ── Opcional: exportar a CSV
        import csv, io
        if ordenes:
            buf = io.StringIO()
            writer = csv.DictWriter(buf, fieldnames=ordenes[0].keys())
            writer.writeheader()
            writer.writerows(ordenes)
            with open("ordenes.csv", "w", encoding="utf-8-sig", newline="") as f:
                f.write(buf.getvalue())
            log.info("Exportado → ordenes.csv")

    finally:
        await scraper.close()


if __name__ == "__main__":
    asyncio.run(main())