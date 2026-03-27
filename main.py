import asyncio
import requests
from http.cookiejar import CookieJar
from playwright.async_api import async_playwright
from datetime import datetime


class OsinergminService:
    def __init__(self):
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
            "Accept": "*/*",
            "Accept-Language": "es-ES,es;q=0.9",
        })

    async def login(self, user: str, password: str):
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            context = await browser.new_context()
            page = await context.new_page()

            await page.goto("https://pvo.osinergmin.gob.pe/seguridad/login")
            await page.fill("#j_username", user)
            await page.fill("#j_password", password)
            await page.click("button[type=submit]")
            await page.wait_for_load_state("networkidle")

            # Verificar que el login fue exitoso
            if "login" in page.url:
                raise Exception("Login fallido — credenciales incorrectas o captcha no resuelto")

            # Pasar cookies de Playwright → requests.Session
            cookies = await context.cookies()
            for cookie in cookies:
                self.session.cookies.set(
                    cookie["name"],
                    cookie["value"],
                    domain=cookie["domain"],
                    path=cookie["path"],
                )

            await browser.close()

        # Cargar menú y pantalla previa (igual que en C#)
        self.session.get(
            "https://pvo.osinergmin.gob.pe/scop6/servlet/com.osinerg.scop.servlets.MenuServlet"
        )
        self.session.get(
            "https://pvo.osinergmin.gob.pe/scop6/jsp/ordenes/opsimple_listado.jsp"
        )

        print(f"✅ Login OK — cookies: {dict(self.session.cookies)}")

    def get_ordenes(self, inicio: datetime, fin: datetime) -> str:
        servlet_url = (
            "https://pvo.osinergmin.gob.pe/scop6/servlet/"
            "com.osinerg.scop.servlets.OrdenPedidoListarServlet"
        )

        data = {
            "hid_mayorista": "-1",
            "hid_default": "1",
            "hid_pagina": "1",
            "hid_busqueda": "1",
            "txt_autorizacion": "",
            "numeroOrdenPedido": "",
            "cmb_estado": "",
            "cmb_mayorista": "-1",
            "txt_fecini": inicio.strftime("%d/%m/%Y"),
            "txt_fecfin": fin.strftime("%d/%m/%Y"),
        }

        headers = {
            "Referer": "https://pvo.osinergmin.gob.pe/scop6/jsp/ordenes/opsimple_listado.jsp",
            "Origin": "https://pvo.osinergmin.gob.pe",
        }

        response = self.session.post(servlet_url, data=data, headers=headers)
        response.raise_for_status()
        return response.text


# --- Uso ---
async def main():
    svc = OsinergminService()

    await svc.login("16481000", "Fidela321")

    html = svc.get_ordenes(
        inicio=datetime(2024, 1, 1),
        fin=datetime(2024, 1, 31),
    )

    print(html[:5000])  # primeros 500 chars para verificar


if __name__ == "__main__":
    asyncio.run(main())