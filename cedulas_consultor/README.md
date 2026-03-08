# Cédulas Consultor

Sistema de consulta masiva de cédulas en la página oficial de la Registraduría Nacional.

**Uso interno exclusivamente. No elude ni evade el reCAPTCHA — requiere resolución humana.**

---

## Requisitos del sistema

- Python 3.11 o superior
- Google Chrome instalado (recomendado) o Chromium
- Windows 10/11 (también funciona en Linux/Mac)
- 4 GB RAM mínimo

---

## Instalación

### 1. Clonar / descomprimir el proyecto

```
cd cedulas_consultor
```

### 2. Crear entorno virtual

```bash
python -m venv venv

# Windows
venv\Scripts\activate

# Linux/Mac
source venv/bin/activate
```

### 3. Instalar dependencias

```bash
pip install -r requirements.txt
```

### 4. Instalar navegadores de Playwright

```bash
playwright install chromium
# Si tienes Chrome instalado, esto es opcional pero recomendado
```

### 5. Configurar variables de entorno

```bash
cp .env.example .env
# Editar .env si necesitas cambiar puertos o timeouts
```

---

## Uso

### Iniciar el servidor

```bash
python run.py
```

Luego abrir en el navegador: **http://localhost:8000**

### Flujo de trabajo

1. **Cargar archivo**: Arrastra un Excel (.xlsx) o CSV con columna `cedula`
2. **Iniciar operador**: Clic en "Iniciar operador" — se abre Chrome automáticamente
3. **Procesar**: El sistema llena la cédula automáticamente y se detiene en el CAPTCHA
4. **Resolver CAPTCHA**: El operador resuelve el CAPTCHA en la ventana de Chrome
5. **Continuar**: Hacer clic en "CAPTCHA resuelto — continuar" en la UI
6. **Exportar**: Cuando termine, descargar Excel o CSV con los resultados

### Múltiples operadores

- Cada operador hace clic en "Iniciar operador" con su ID propio
- Cada uno tiene su ventana de Chrome independiente
- La cola se distribuye automáticamente sin que dos operadores procesen la misma cédula

### Pausar / Reanudar

- Botones Pausar/Detener en cada tarjeta de operador
- Al reanudar, continúa desde donde quedó (no reprocesa lo ya hecho)

### Reprocesar errores

- Botón "Reintentar errores" marca todos los registros con error para reprocesar

---

## Estructura del archivo de entrada

El archivo Excel o CSV debe tener **exactamente** una columna llamada `cedula`:

```
cedula
12345678
87654321
11223344
```

**Válido:**
- Números de 6 a 10 dígitos
- Con o sin espacios (se limpian automáticamente)
- Con puntos (se limpian: "1.234.567" → "1234567")

**Inválido (se marcan, no se eliminan):**
- Vacíos
- Con letras
- Menores de 6 dígitos
- Mayores de 10 dígitos

---

## Estructura del proyecto

```
cedulas_consultor/
├── run.py                          # Punto de entrada
├── requirements.txt
├── .env.example
├── app/
│   ├── main.py                     # FastAPI + WebSockets
│   ├── config.py                   # Configuración centralizada
│   ├── logging_config.py
│   ├── api/
│   │   ├── routes_jobs.py          # Endpoints de trabajos
│   │   ├── routes_files.py         # Carga de archivos
│   │   └── routes_export.py        # Exportación
│   ├── business/
│   │   ├── file_loader.py          # Validación de cédulas
│   │   ├── processor.py            # Orquestador de cola
│   │   └── extractor.py            # Extracción del DOM
│   ├── automation/
│   │   └── browser_engine.py       # Playwright
│   ├── persistence/
│   │   ├── database.py             # SQLite
│   │   ├── models.py               # Modelos de datos
│   │   └── dao.py                  # Acceso a datos
│   ├── export/
│   │   └── exporter.py             # Excel/CSV
│   └── static/                     # UI web
│       ├── index.html
│       ├── app.js
│       └── style.css
├── data/
│   ├── cedulas.db                  # Base de datos (auto-creada)
│   ├── screenshots/                # Evidencias por cédula
│   └── exports/                    # Archivos generados
├── logs/
│   └── cedulas_consultor.log
└── tests/
    ├── test_file_loader.py
    ├── test_database.py
    └── test_extractor.py
```

---

## Ejecutar pruebas

```bash
pytest tests/ -v
```

---

## Columnas del reporte exportado

| Columna | Descripción |
|---------|-------------|
| cedula | Número de cédula |
| estado | Estado final (consultado/error/inválido) |
| nombre | Nombre del ciudadano |
| puesto_votacion | Nombre del puesto |
| direccion | Dirección del puesto |
| municipio | Municipio |
| departamento | Departamento |
| mesa | Número de mesa |
| intentos | Número de intentos realizados |
| fecha_consulta | Fecha y hora de la consulta exitosa |
| mensaje_error | Descripción del error (si aplica) |
| ruta_screenshot | Ruta relativa al screenshot de evidencia |

---

## Consideraciones importantes

### Selectores del DOM (punto frágil)
La página de la Registraduría es una SPA React. Si actualizan su frontend, los selectores
en `browser_engine.py` y `extractor.py` pueden dejar de funcionar. Señales de que esto
ocurrió:
- La cédula no se llena automáticamente
- El resultado no se extrae correctamente (pero el HTML crudo sí se guarda en la DB)

Para actualizar: inspeccionar el DOM con DevTools de Chrome y actualizar las constantes
`SELECTOR_*` en `browser_engine.py` y las listas `SELECTORS_*` en `extractor.py`.

### Rendimiento con 1.000 cédulas
Con 1 operador y CAPTCHAs: depende completamente de la velocidad del operador.
Con 2-3 operadores en paralelo: se puede lograr ~150-200 consultas/hora si los CAPTCHAs
son rápidos de resolver y la página responde bien.

### Para escalar a 10.000 registros
Ver sección "Escalabilidad" más abajo.

---

## Escalabilidad

Para procesar 10.000 registros sin romper restricciones:

1. **Más operadores**: Agregar 5-10 operadores simultáneos. El sistema ya soporta esto.
2. **Procesamiento en lotes**: Dividir el archivo en grupos de 1.000 y cargar por lotes.
3. **Distribución de turnos**: Asignar horarios a cada operador para evitar saturar la página.
4. **Base de datos**: Migrar a PostgreSQL si SQLite presenta contención severa.
5. **Logs de rendimiento**: Medir tiempo promedio por consulta y ajustar `RETRY_DELAY_SECONDS`.

**Lo que NO se debe hacer:**
- Usar servicios de resolución automática de CAPTCHA
- Ejecutar múltiples browsers desde el mismo IP sin tener autorización
- Reducir los delays artificiales para ir más rápido

---

## Seguridad y privacidad

- La API solo escucha en `127.0.0.1` por defecto (no expuesta a internet)
- Para acceso en red local de operadores: cambiar `ALLOW_NETWORK_ACCESS=true` en `.env`
- Las cédulas se almacenan en SQLite local — no salen del equipo
- Los screenshots contienen datos personales: tratarlos con el mismo cuidado que la DB
- El archivo `.env`, la DB y los screenshots están en `.gitignore` — nunca commitear

---

## Soporte

- Revisar `logs/cedulas_consultor.log` para diagnosticar problemas
- El HTML crudo de cada consulta se guarda en la BD (campo `result_raw`) para revisión
- Los screenshots de evidencia están en `data/screenshots/`
