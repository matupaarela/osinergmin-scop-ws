# osinergmin_client.py

import time
import logging
from datetime import datetime
from typing import Optional

import requests
import undetected_chromedriver as uc
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import TimeoutException, WebDriverException
from bs4 import BeautifulSoup

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)
log = logging.getLogger(__name__)


# ─────────────────────────────────────────────
#  CONFIGURACIÓN
# ─────────────────────────────────────────────
BASE_URL    = "https://pvo.osinergmin.gob.pe"
LOGIN_URL   = f"{BASE_URL}/seguridad/login"
MENU_URL    = f"{BASE_URL}/scop6/servlet/com.osinerg.scop.servlets.MenuServlet"
LISTADO_URL = f"{BASE_URL}/scop6/jsp/ordenes/opsimple_listado.jsp"
SERVLET_URL = f"{BASE_URL}/scop6/servlet/com.osinerg.scop.servlets.OrdenPedidoListarServlet"
LISTADO_LISTA_URL = f"{BASE_URL}/scop6/jsp/ordenes/opsimple_listado_lista.jsp"


# ─────────────────────────────────────────────
#  CLIENTE PRINCIPAL
# ─────────────────────────────────────────────
class OsinergminClient:

    def __init__(self, headless: bool = True):
        self.headless = headless
        self.session: Optional[requests.Session] = None
        self._logged_in = False

    # ------------------------------------------
    #  LOGIN (Selenium para pasar el reCAPTCHA)
    # ------------------------------------------
    def login(self, user: str, password: str) -> None:
        log.info("Iniciando login con Selenium...")

        driver = self._build_driver()

        # ← SIN try/finally, el driver debe quedar vivo
        driver.get(LOGIN_URL)

        wait = WebDriverWait(driver, 60)
        wait.until(EC.presence_of_element_located((By.ID, "j_username")))

        driver.find_element(By.ID, "j_username").send_keys(user)
        driver.find_element(By.ID, "j_password").send_keys(password)

        log.info("Credenciales ingresadas, enviando formulario...")
        driver.find_element(By.CSS_SELECTOR, "button[type=submit]").click()

        try:
            wait.until(EC.url_contains("validaSegUsuario"))
            log.info(f"Login exitoso → {driver.current_url}")
            wait.until(lambda d: d.execute_script("return document.readyState") == "complete")

        except TimeoutException:
            driver.quit()  # ← solo matar si el login FALLÓ
            page_src = driver.page_source
            if "incorrecto" in page_src.lower():
                raise ValueError("Credenciales incorrectas")
            raise RuntimeError(f"Login falló. URL actual: {driver.current_url}")

        # log.info("Navegando al menú...")
        # driver.get(MENU_URL)
        # wait.until(lambda d: d.execute_script("return document.readyState") == "complete")

        # ← sin driver.get(LISTADO_URL)
        self.driver = driver
        self._logged_in = True
        log.info("Driver guardado con sesión activa")

    def _is_driver_alive(self) -> bool:
        try:
            _ = self.driver.current_url
            return True
        except Exception:
            return False

    # ------------------------------------------
    #  GET ÓRDENES
    # ------------------------------------------
    def get_ordenes(self, inicio: datetime, fin: datetime, pagina: int = 1) -> list[dict]:
        self._check_session()

        wait = WebDriverWait(self.driver, 30)

        # 1. Ver en qué URL estamos actualmente
        log.info(f"URL actual antes de buscar: {self.driver.current_url}")

        # 2. Buscar y clickear el link "Listado de Ordenes de Pedido" del menú
        try:
            link = wait.until(EC.element_to_be_clickable(
                (By.XPATH, "//a[contains(text(), 'Listado de Ordenes de Pedido')]")
            ))
            log.info(f"Link encontrado: {link.text}")
            link.click()
            time.sleep(2)
        except TimeoutException:
            log.warning("No se encontró el link en el menú, intentando navegar directo al JSP...")
            self.driver.get(LISTADO_URL)
            wait.until(lambda d: d.execute_script("return document.readyState") == "complete")

        log.info(f"URL después del click: {self.driver.current_url}")

        # 3. Buscar el iframe donde carga el listado
        iframes = self.driver.find_elements(By.TAG_NAME, "iframe")
        log.info(f"Iframes encontrados: {[f.get_attribute('name') for f in iframes]}")

        # 4. Rellenar formulario y submitear
        self.driver.execute_script(f"""
            var f = document.frmOrdenListado;
            if (!f) {{ console.log('formulario no encontrado'); return; }}
            f.txt_fecini.value = '{inicio.strftime('%d/%m/%Y')}';
            f.txt_fecfin.value = '{fin.strftime('%d/%m/%Y')}';
            f.hid_pagina.value = '{pagina}';
            f.hid_busqueda.value = '1';
            f.hid_mayorista.value = '-1';
            f.target = 'ifrmOrdenListado';
            f.action = '../../servlet/com.osinerg.scop.servlets.OrdenPedidoListarServlet';
            f.submit();
        """)

        time.sleep(3)

        # 5. Extraer HTML del iframe
        html = self.driver.execute_script("""
            var iframe = document.querySelector('iframe[name="ifrmOrdenListado"]');
            if (!iframe) return 'IFRAME NO ENCONTRADO';
            var doc = iframe.contentDocument || iframe.contentWindow.document;
            return doc.documentElement.outerHTML;
        """)

        log.info(f"HTML obtenido: {len(html)} chars")
        with open("debug_response.html", "w", encoding="utf-8") as f:
            f.write(html)

        if "sesión expirada" in html.lower():
            raise SessionExpiredError("Sesión expirada")

        return self._parse_ordenes(html)


    def close(self) -> None:
        """Llamar al terminar para cerrar el browser"""
        if hasattr(self, "driver") and self.driver:
            self.driver.quit()
            log.info("Driver cerrado")
    # ------------------------------------------
    #  TODAS LAS PÁGINAS (paginación automática)
    # ------------------------------------------
    def get_ordenes_all(self, inicio: datetime, fin: datetime) -> list[dict]:
        all_ordenes = []
        pagina = 1

        while True:
            ordenes = self.get_ordenes(inicio, fin, pagina)
            if not ordenes:
                log.info(f"Página {pagina} vacía, fin de paginación")
                break

            all_ordenes.extend(ordenes)
            log.info(f"Página {pagina}: {len(ordenes)} órdenes obtenidas")
            pagina += 1

        log.info(f"Total órdenes: {len(all_ordenes)}")
        return all_ordenes

    # ------------------------------------------
    #  PARSING HTML → lista de dicts
    # ------------------------------------------
    def _parse_ordenes(self, html: str) -> list[dict]:
        soup = BeautifulSoup(html, "html.parser")
        ordenes = []

        # Ajustar el selector según la tabla real del servlet
        tabla = soup.find("table", {"class": lambda c: c and "listado" in c.lower()})
        if not tabla:
            tabla = soup.find("table")  # fallback: primera tabla

        if not tabla:
            log.warning("No se encontró tabla en la respuesta")
            return []

        filas = tabla.find_all("tr")
        if len(filas) <= 1:
            return []  # solo header o vacía

        # Extraer headers desde la primera fila
        headers = [th.get_text(strip=True) for th in filas[0].find_all(["th", "td"])]

        for fila in filas[1:]:
            celdas = fila.find_all("td")
            if not celdas:
                continue

            valores = [c.get_text(strip=True) for c in celdas]

            # Mapear a dict usando headers si coinciden, si no usar índices
            if len(headers) == len(valores):
                orden = dict(zip(headers, valores))
            else:
                orden = {f"col_{i}": v for i, v in enumerate(valores)}

            ordenes.append(orden)

        return ordenes

    # ------------------------------------------
    #  HELPERS INTERNOS
    # ------------------------------------------
    def _build_driver(self) -> uc.Chrome:
        options = uc.ChromeOptions()
        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
        options.add_argument("--disable-blink-features=AutomationControlled")
        options.add_argument("--lang=es-PE")
        options.add_argument("--window-size=1920,1080")

        # ← Permitir popups
        options.add_argument("--disable-popup-blocking")

        # ← Permitir popups específicamente para este sitio
        options.add_experimental_option("prefs", {
            "profile.default_content_setting_values.popups": 1,
            "profile.default_content_settings.popups": 1
        })

        # if self.headless:
        #     options.add_argument("--headless=new")  # headless moderno de Chrome

        return uc.Chrome(
            options=options,
            use_subprocess=True,
            version_main=146,
            keep_alive=True
        )

    def _build_session(self, driver: uc.Chrome) -> requests.Session:
        session = requests.Session()

        session.headers.update({
            "User-Agent":      "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
            "Accept":          "text/html,application/xhtml+xml,*/*",
            "Accept-Language": "es-PE,es;q=0.9",
        })

        for cookie in driver.get_cookies():
            session.cookies.set(
                cookie["name"],
                cookie["value"],
                domain=cookie.get("domain", ""),
                path=cookie.get("path", "/"),
            )
            log.debug(f"  Cookie: {cookie['name']} = {cookie['value'][:30]}...")

        return session

    def _check_session(self) -> None:
        if not self._logged_in or not hasattr(self, "driver") or self.driver is None:
            raise RuntimeError("No hay sesión activa. Llama a login() primero.")


# ─────────────────────────────────────────────
#  EXCEPCIÓN PERSONALIZADA
# ─────────────────────────────────────────────
class SessionExpiredError(Exception):
    pass


# ─────────────────────────────────────────────
#  USO
# ─────────────────────────────────────────────
if __name__ == "__main__":
    client = OsinergminClient(headless=True)

    try:
        client.login(
            user="16481000",
            password="Fidela321"
        )

        ordenes = client.get_ordenes_all(
            inicio=datetime(2026, 2, 24),
            fin=datetime(2026, 3, 26)
        )

        for o in ordenes:
            print(o)
    finally:
        client.close()