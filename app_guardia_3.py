from flask import Flask, render_template_string, jsonify, send_from_directory
import json
import undetected_chromedriver as uc
from selenium.webdriver.common.by import By
from bs4 import BeautifulSoup
import os
import re
import time
from datetime import datetime, timedelta
import shutil
import threading
import platform
app = Flask(__name__)

URL_SISTEMA_TURNOS = "https://www.santafe.gov.ar/sicap/ambulatorio/turnos_guardia"

# Variables globales para mantener el navegador vivo y seguro entre peticiones
driver = None
driver_lock = threading.Lock()

# Índices de columnas
COL_HORA      = 1
COL_APELLIDO  = 3
COL_NOMBRE    = 4
COL_ESTADO    = 6
COL_URGENCIA  = 7
COL_T_ESPERA  = 8


# ──────────────────────────────────────────────
# HELPERS
# ──────────────────────────────────────────────
def parsear_tiempo_espera_hhmm(texto):
    if not texto:
        return None
    m = re.search(r'(\d{1,3}):(\d{2})', texto.strip())
    if m:
        return int(m.group(1)) + int(m.group(2)) / 60.0
    return None

def obtener_prioridad_triage(color):
    c = str(color).lower().strip().replace(' ', '').replace('#', '')
    if not c or c in ['-', 'transparent', 'none', 'inherit']:
        return 99
    if c in ['ff0000', 'f00', 'red'] or 'red' in c or 'rojo' in c: return 1
    if c in ['ffa500', 'ff8c00', 'orange'] or 'orange' in c or 'naranja' in c: return 2
    if c in ['ffff00', 'ffd700', 'ffc', 'yellow'] or 'yellow' in c or 'amarillo' in c or 'ffd700' in c: return 3
    if c in ['008000', '00ff00', '3cb371', '4caf50', 'green'] or 'green' in c or 'verde' in c: return 4
    if c in ['0000ff', '0000cd', 'blue'] or 'blue' in c or 'azul' in c: return 5
    return 98


# ──────────────────────────────────────────────
# SCRAPING PRINCIPAL (LEE EL NAVEGADOR ABIERTO)
# ──────────────────────────────────────────────
def scrapear_sicap_abierto():
    global driver
    pacientes = []
    
    # Usamos un Lock para que si recargas la página rápido, no choque el navegador
    with driver_lock:
        try:
            # 1. Intentamos hacer click en el botón actualizar del SICAP
            try:
                btn = driver.find_element(By.ID, "actualizar")
                btn.click()
                time.sleep(2) # Pausa para que el DOM se actualice en la pantalla
            except Exception:
                pass # Si falla, igual intentamos leer el código fuente actual
                
            contenido_html = driver.page_source
        except Exception as e:
            print(f"Error interactuando con el navegador: {e}")
            return []

    if not contenido_html:
        return []

    soup = BeautifulSoup(contenido_html, "html.parser")
    tabla = soup.find("table", {"id": "tabla_turnos"})
    if not tabla:
        tabla = soup.find("table")
    if not tabla:
        return []

    filas = tabla.find("tbody").find_all("tr") if tabla.find("tbody") else tabla.find_all("tr")

    for fila in filas:
        tds = fila.find_all("td")
        if len(tds) < 9:
            continue

        td_espera = tds[COL_T_ESPERA]
        strong_espera = td_espera.find("strong")
        texto_espera = strong_espera.get_text(strip=True) if strong_espera else td_espera.get_text(strip=True)
        horas_espera = parsear_tiempo_espera_hhmm(texto_espera)

        if horas_espera is not None and horas_espera > 6:
            continue

        td_hora = tds[COL_HORA]
        hidden_hora = td_hora.find("input", {"type": "hidden"})
        hora_ingreso = hidden_hora["value"].strip() if hidden_hora else td_hora.get_text(strip=True)
        hora_ingreso = hora_ingreso.split('\n')[0].strip()

        if not re.search(r'\d{1,2}:\d{2}', hora_ingreso):
            continue

        apellido = tds[COL_APELLIDO].get_text(strip=True)
        texto_nombre = tds[COL_NOMBRE].get_text("\n", strip=True)
        nombre = texto_nombre.split('\n')[0].strip()

        nombre_visible = f"{apellido}, {nombre}"
        if "Nombre Elegido:" in texto_nombre:
            nombre_visible = texto_nombre.split("Nombre Elegido:")[-1].strip()

        td_estado = tds[COL_ESTADO]
        span_estado = td_estado.find("span", class_="estado-turno")
        estado_turno = span_estado.get_text(strip=True) if span_estado else td_estado.get_text(strip=True)
        es_tomado = "otro profesional" in estado_turno.lower()

        td_urgencia = tds[COL_URGENCIA]
        color_urgencia = "-"
        style_td = td_urgencia.get("style", "")
        if "background-color:" in style_td:
            color_urgencia = style_td.split("background-color:")[1].split(";")[0].strip()
        elif td_urgencia.has_attr("bgcolor"):
            color_urgencia = td_urgencia["bgcolor"]

        m = re.search(r'(\d{1,2}):(\d{2})', hora_ingreso)
        if m:
            ahora = datetime.now()
            ingreso_dt = ahora.replace(
                hour=int(m.group(1)),
                minute=int(m.group(2)),
                second=0, microsecond=0
            )
            if ingreso_dt > ahora:
                diff = (ingreso_dt - ahora).total_seconds() / 3600.0
                ingreso_dt = ingreso_dt - timedelta(days=1) if diff > 4 else ahora
            timestamp = ingreso_dt.timestamp()
        else:
            timestamp = float('inf')

        pacientes.append({
            "nombre_visible":  nombre_visible,
            "hora_ingreso":    hora_ingreso,
            "tiempo_espera":   texto_espera,
            "estado_turno":    estado_turno,
            "color_urgencia":  color_urgencia,
            "es_tomado":       es_tomado,
            "_prio":           obtener_prioridad_triage(color_urgencia),
            "_ts":             timestamp,
        })

    pacientes.sort(key=lambda x: (x['es_tomado'], x['_prio'], x['_ts']))

    for p in pacientes:
        del p['_prio']
        del p['_ts']

    return pacientes



# ──────────────────────────────────────────────
# RUTAS FLASK
# ──────────────────────────────────────────────
@app.route('/')
def index():
    # Servir el index.html estático (modularizado)
    return send_from_directory(os.path.dirname(__file__), 'index.html')


@app.route('/data.js')
def data_js():
    # Exportar los datos como un módulo JS que pueda importarse desde index.html
    lista = scrapear_sicap_abierto()
    hora_sync = datetime.now().strftime("%H:%M:%S")
    # Asegurarnos de serializar en UTF-8 correctamente
    pacientes_json = json.dumps(lista, ensure_ascii=False)
    js = f"export const pacientes = {pacientes_json};\nexport const hora_sync = '{hora_sync}';\n"
    return app.response_class(js, mimetype='application/javascript')

@app.route('/api/actualizar')
def api_actualizar():
    return jsonify(scrapear_sicap_abierto())

if __name__ == '__main__':
    print("Iniciando navegador...")
    options = uc.ChromeOptions()
    
    # IMPORTANTE: NO usamos headless aquí para mantener el navegador vivo.
    
    # --- INICIO LÓGICA MULTIPLATAFORMA ---
    sistema = platform.system()
    browser_path = None

    if sistema == "Windows":
        rutas_windows = [
            r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"
        ]
        for ruta in rutas_windows:
            if os.path.exists(ruta):
                browser_path = ruta
                break
    else: # Lógica para Linux
        browser_path = (shutil.which("brave-browser") or 
                        shutil.which("brave") or 
                        shutil.which("google-chrome") or 
                        shutil.which("chromium-browser") or 
                        shutil.which("chromium"))
    # --- FIN LÓGICA MULTIPLATAFORMA ---
    
    # Inicializamos el driver con la ruta detectada según el SO
    driver = uc.Chrome(options=options, browser_executable_path=browser_path, version_main=148)
    driver.get(URL_SISTEMA_TURNOS)
    
    print("\n" + "="*60)
    print(" 1. Iniciá sesión en el SICAP en la ventana de Brave/Chrome.")
    print(" 2. Resolvé cualquier redirección del SSO.")
    print(" 3. Cuando estés viendo la tabla de la guardia,")
    print("    volvé a esta terminal y presioná ENTER.")
    print("="*60 + "\n")
    
    input("Presioná ENTER para arrancar el monitor...")
    
    print("\nLevantando servidor web en http://127.0.0.1:5000")
    print("Podes minimizar el navegador (pero NO LO CIERRES).")
    
    # use_reloader=False es CRÍTICO para que Flask no intente abrir 2 navegadores al mismo tiempo
    app.run(debug=True, port=5000, use_reloader=False)