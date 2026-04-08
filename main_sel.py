import time
import logging
from datetime import datetime
from typing import Optional

import undetected_chromedriver as uc
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import TimeoutException, NoSuchElementException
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
        wait = WebDriverWait(self.driver, 30)

        # --- 1. Localizar y hacer clic en el enlace que abre la ventana emergente ---
        # Guardamos el número de ventanas antes de hacer clic
        ventanas_antes = self.driver.window_handles

        # Intentamos múltiples localizadores
        localizadores = [
            (By.XPATH, "//a[contains(@href, \"muestraPagina('33'\")]"),
            (By.XPATH, "//a[contains(@onclick, \"muestraPagina('33'\")]"),
            (By.XPATH, "//a[contains(text(), 'Listado de Ordenes de Pedido')]"),
            (By.LINK_TEXT, "Listado de Ordenes de Pedido"),
            (By.PARTIAL_LINK_TEXT, "Listado de Ordenes"),
        ]

        link = None
        for by, selector in localizadores:
            try:
                link = wait.until(EC.element_to_be_clickable((by, selector)))
                log.info(f"Enlace encontrado con {by}='{selector}'")
                break
            except TimeoutException:
                continue

        # Si no se encontró, revisar si hay frames
        if not link:
            log.warning("Enlace no encontrado en contexto principal. Buscando en iframes...")
            iframes = self.driver.find_elements(By.TAG_NAME, "iframe")
            log.info(f"Iframes en página de validación: {len(iframes)}")
            for i, iframe in enumerate(iframes):
                try:
                    self.driver.switch_to.frame(iframe)
                    for by, selector in localizadores:
                        try:
                            link = WebDriverWait(self.driver, 5).until(
                                EC.element_to_be_clickable((by, selector))
                            )
                            log.info(f"Enlace encontrado en iframe {i} con {by}='{selector}'")
                            break
                        except TimeoutException:
                            continue
                    if link:
                        break
                finally:
                    self.driver.switch_to.default_content()
            if not link:
                # Último recurso: ejecutar JavaScript directamente
                log.warning("Intentando ejecutar JavaScript muestraPagina('33','NO','NO') directamente...")
                try:
                    self.driver.execute_script("muestraPagina('33','NO','NO');")
                    log.info("JavaScript ejecutado.")
                except Exception as e:
                    log.error(f"No se pudo ejecutar JavaScript: {e}")
                    with open("debug_validaSegUsuario.html", "w", encoding="utf-8") as f:
                        f.write(self.driver.page_source)
                    raise RuntimeError("No se pudo abrir la ventana de listado de órdenes.")

        if link:
            log.info("Haciendo clic en el enlace...")
            link.click()

        # --- 2. Esperar a que se abra la nueva ventana y cambiar a ella ---
        time.sleep(2)
        ventanas_despues = self.driver.window_handles
        nuevas_ventanas = [v for v in ventanas_despues if v not in ventanas_antes]
        if nuevas_ventanas:
            self.driver.switch_to.window(nuevas_ventanas[0])
            log.info(f"Cambiado a nueva ventana: {self.driver.current_url}")
        else:
            log.warning("No se detectó nueva ventana. Continuando en la actual.")
            # Posiblemente la ventana emergente fue bloqueada o se abrió como pestaña
            # Si es el caso, igual intentamos buscar el iframe en la pestaña actual
            # Podríamos también probar a cambiar a la última ventana abierta
            if len(ventanas_despues) > 1:
                self.driver.switch_to.window(ventanas_despues[-1])
                log.info(f"Cambiado a la última ventana: {self.driver.current_url}")

        wait.until(lambda d: d.execute_script("return document.readyState") == "complete")

        # --- 3. Cambiar al iframe 'ifrmOrdenListado' ---
        try:
            iframe = wait.until(EC.presence_of_element_located((By.NAME, "ifrmOrdenListado")))
            self.driver.switch_to.frame(iframe)
            log.info("Dentro del iframe 'ifrmOrdenListado'")
        except TimeoutException:
            log.error("No se encontró el iframe 'ifrmOrdenListado'.")
            with open("debug_ventana_emergente.html", "w", encoding="utf-8") as f:
                f.write(self.driver.page_source)
            raise

        # --- 4. Rellenar formulario y enviar ---
        try:
            wait.until(EC.presence_of_element_located((By.NAME, "txt_fecini")))
        except TimeoutException:
            log.error("Formulario no encontrado dentro del iframe.")
            raise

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
        log.info("Formulario enviado.")
        time.sleep(4)

        # --- 5. Obtener HTML del resultado dentro del iframe ---
        html = self.driver.execute_script("return document.documentElement.outerHTML;")
        log.info(f"HTML obtenido: {len(html)} caracteres")
        with open("debug_response.html", "w", encoding="utf-8") as f:
            f.write(html)

        if "sesión expirada" in html.lower():
            raise SessionExpiredError("Sesión expirada")

        # Volver al contexto principal
        self.driver.switch_to.default_content()

        return self._parse_ordenes(html)

    def get_ordenes_all(self, inicio: datetime, fin: datetime) -> list[dict]:
        all_ordenes = []
        pagina = 1
        while True:
            ordenes = self.get_ordenes(inicio, fin, pagina)
            if not ordenes:
                break
            all_ordenes.extend(ordenes)
            log.info(f"Página {pagina}: {len(ordenes)} órdenes obtenidas")
            pagina += 1
        log.info(f"Total órdenes: {len(all_ordenes)}")
        return all_ordenes

    def _parse_ordenes(self, html: str) -> list[dict]:
        soup = BeautifulSoup(html, "html.parser")
        ordenes = []
        tabla = soup.find("table", {"class": lambda c: c and "listado" in c.lower()})
        if not tabla:
            tabla = soup.find("table")
        if not tabla:
            log.warning("No se encontró tabla en la respuesta")
            return []
        filas = tabla.find_all("tr")
        if len(filas) <= 1:
            return []
        headers = [th.get_text(strip=True) for th in filas[0].find_all(["th", "td"])]
        for fila in filas[1:]:
            celdas = fila.find_all("td")
            if not celdas:
                continue
            valores = [c.get_text(strip=True) for c in celdas]
            if len(headers) == len(valores):
                orden = dict(zip(headers, valores))
            else:
                orden = {f"col_{i}": v for i, v in enumerate(valores)}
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
    client = OsinergminClient(headless=False)  # headless=False para ver qué sucede
    try:
        client.login(user="16481000", password="Fidela321")
        ordenes = client.get_ordenes_all(
            inicio=datetime(2026, 2, 24),
            fin=datetime(2026, 3, 26)
        )
        for o in ordenes:
            print(o)
    finally:
        client.close()