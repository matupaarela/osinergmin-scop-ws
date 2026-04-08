import time
import logging
from datetime import datetime
from typing import Optional
from urllib.parse import urlencode

import undetected_chromedriver as uc
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import TimeoutException
from bs4 import BeautifulSoup

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)
log = logging.getLogger(__name__)

BASE_URL = "https://pvo.osinergmin.gob.pe"
LOGIN_URL = f"{BASE_URL}/seguridad/login"


class OsinergminClient:
    def __init__(self, headless: bool = False):
        self.headless = headless
        self.driver: Optional[uc.Chrome] = None
        self._logged_in = False

    def login(self, user: str, password: str) -> None:
        log.info("Iniciando login con Selenium...")
        self.driver = self._build_driver()
        self.driver.get(LOGIN_URL)

        wait = WebDriverWait(self.driver, 60)
        wait.until(EC.presence_of_element_located((By.ID, "j_username")))

        self.driver.find_element(By.ID, "j_username").send_keys(user)
        self.driver.find_element(By.ID, "j_password").send_keys(password)

        log.info("Credenciales ingresadas, enviando formulario...")
        self.driver.find_element(By.CSS_SELECTOR, "button[type=submit]").click()

        try:
            wait.until(EC.url_contains("validaSegUsuario"))
            log.info(f"Login exitoso → {self.driver.current_url}")
            wait.until(lambda d: d.execute_script("return document.readyState") == "complete")
        except TimeoutException:
            self.driver.quit()
            page_src = self.driver.page_source
            if "incorrecto" in page_src.lower():
                raise ValueError("Credenciales incorrectas")
            raise RuntimeError(f"Login falló. URL actual: {self.driver.current_url}")

        self._logged_in = True
        log.info("Sesión activa en página de validación.")

    def get_ordenes(self, inicio: datetime, fin: datetime, pagina: int = 1) -> list[dict]:
        self._check_session()

        log.info("Ejecutando muestraPagina('33','NO','NO')...")
        ventanas_antes = self.driver.window_handles
        self.driver.execute_script("muestraPagina('33','NO','NO');")
        time.sleep(3)

        # Cambiar a la nueva ventana
        ventanas_despues = self.driver.window_handles
        nuevas = [v for v in ventanas_despues if v not in ventanas_antes]
        if nuevas:
            self.driver.switch_to.window(nuevas[0])
            log.info(f"Cambiado a nueva ventana: {self.driver.current_url}")
        else:
            log.warning("No se detectó nueva ventana. Intentando con la última.")
            self.driver.switch_to.window(ventanas_despues[-1])

        wait = WebDriverWait(self.driver, 30)
        wait.until(lambda d: d.execute_script("return document.readyState") == "complete")

        # Cambiar al iframe
        try:
            iframe = wait.until(EC.presence_of_element_located((By.NAME, "ifrmOrdenListado")))
            self.driver.switch_to.frame(iframe)
            log.info("Dentro del iframe 'ifrmOrdenListado'")
        except TimeoutException:
            log.error("No se encontró el iframe 'ifrmOrdenListado'.")
            with open("debug_ventana_sin_iframe.html", "w", encoding="utf-8") as f:
                f.write(self.driver.page_source)
            raise

        # Esperar que el iframe esté listo
        wait.until(lambda d: d.execute_script("return document.readyState") == "complete")
        time.sleep(2)

        # Construir URL del servlet con parámetros
        params = {
            "hid_mayorista": "-1",
            "hid_default": "1",
            "hid_pagina": str(pagina),
            "hid_busqueda": "1",
            "txt_autorizacion": "",
            "numeroOrdenPedido": "",
            "cmb_estado": "",
            "cmb_mayorista": "-1",
            "txt_fecini": inicio.strftime('%d/%m/%Y'),
            "txt_fecfin": fin.strftime('%d/%m/%Y')
        }
        query_string = urlencode(params)
        servlet_url = f"../../servlet/com.osinerg.scop.servlets.OrdenPedidoListarServlet?{query_string}"

        log.info(f"Navegando dentro del iframe a: {servlet_url}")
        self.driver.get(servlet_url)  # Navegar dentro del iframe a la URL del servlet
        time.sleep(5)  # Esperar redirección y carga de resultados

        html = self.driver.execute_script("return document.documentElement.outerHTML;")
        with open("debug_resultados.html", "w", encoding="utf-8") as f:
            f.write(html)

        if "sesión expirada" in html.lower():
            raise SessionExpiredError("Sesión expirada")

        # Volver al contexto principal (por si se necesita después)
        self.driver.switch_to.default_content()

        return self._parse_ordenes(html)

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

    def _parse_ordenes(self, html: str) -> list[dict]:
        soup = BeautifulSoup(html, "html.parser")
        ordenes = []
        # Buscar la tabla de resultados (clase 'cabeceratabla' en el thead)
        tabla = soup.find("table", {"class": "cabeceratabla"})
        if not tabla:
            for t in soup.find_all("table"):
                if t.find("tr", {"class": "cabeceratabla"}):
                    tabla = t
                    break
        if not tabla:
            log.warning("No se encontró la tabla de resultados")
            return []
        filas = tabla.find_all("tr")
        if len(filas) < 2:
            return []
        for fila in filas[1:]:
            celdas = fila.find_all("td")
            if len(celdas) >= 5:
                orden = {
                    "cod_autorizacion": celdas[0].get_text(strip=True),
                    "empresa": celdas[1].get_text(strip=True),
                    "canal": celdas[2].get_text(strip=True),
                    "fecha_pedido": celdas[3].get_text(strip=True),
                    "estado": celdas[4].get_text(strip=True),
                }
                ordenes.append(orden)
        return ordenes

    def close(self) -> None:
        if self.driver:
            try:
                self.driver.quit()
            except Exception as e:
                log.warning(f"Error al cerrar driver: {e}")

    def _build_driver(self) -> uc.Chrome:
        options = uc.ChromeOptions()
        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
        options.add_argument("--disable-blink-features=AutomationControlled")
        options.add_argument("--lang=es-PE")
        options.add_argument("--window-size=1920,1080")
        options.add_argument("--disable-popup-blocking")
        options.add_experimental_option("prefs", {
            "profile.default_content_setting_values.popups": 1,
            "profile.default_content_settings.popups": 1
        })
        if self.headless:
            options.add_argument("--headless=new")
        return uc.Chrome(
            options=options,
            use_subprocess=True,
            version_main=146,
            keep_alive=True
        )

    def _check_session(self) -> None:
        if not self._logged_in or not self.driver:
            raise RuntimeError("No hay sesión activa. Llama a login() primero.")


class SessionExpiredError(Exception):
    pass


if __name__ == "__main__":
    client = OsinergminClient(headless=False)
    try:
        client.login(user="16481000", password="Fidela321")
        ordenes = client.get_ordenes_all(
            inicio=datetime(2026, 3, 8),
            fin=datetime(2026, 4, 7)
        )
        for o in ordenes:
            print(o)
    finally:
        client.close()