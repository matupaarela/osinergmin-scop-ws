import logging
from bs4 import BeautifulSoup

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

def parse_ordenes(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    ordenes = []
    # Buscar tabla con clase 'cabeceratabla'
    tabla = soup.find("table", {"class": "cabeceratabla"})
    if not tabla:
        # Alternativa: buscar por fila con esa clase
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
    # La primera fila es el encabezado, las siguientes son datos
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

if __name__ == "__main__":
    # Lee el archivo guardado
    with open("debug_iframe_content.html", "r", encoding="utf-8") as f:
        html = f.read()
    ordenes = parse_ordenes(html)
    print(f"Total de órdenes extraídas: {len(ordenes)}")
    for i, o in enumerate(ordenes, 1):
        print(f"{i}: {o}")