# 02 --- Arquitectura técnica y estructura del repositorio

## 1. Arquitectura recomendada

Aplicación monolítica modular para uso personal. Evitar microservicios:
añaden complejidad operativa sin aportar valor a esta escala.

Componentes:

-   **Dominio:** entidades y reglas puras de negocio.
-   **Aplicación:** casos de uso y coordinación de procesos.
-   **Infraestructura:** base de datos, conectores externos, reloj y
    mensajería.
-   **API:** endpoints internos con FastAPI.
-   **Dashboard:** interfaz Streamlit que consume servicios de
    aplicación o API.
-   **Scheduler:** tareas periódicas con APScheduler.
-   **Notificaciones:** Telegram Bot API.

La lógica de beneficio y puntuación no debe vivir en Streamlit, FastAPI
ni en los conectores.

## 2. Stack inicial

-   Python 3.12 o versión estable compatible.
-   FastAPI para API local.
-   SQLAlchemy 2.x para persistencia.
-   SQLite en la primera versión.
-   Alembic para migraciones cuando el esquema empiece a evolucionar.
-   Pydantic para validación y configuración.
-   APScheduler para tareas locales.
-   Streamlit para dashboard.
-   httpx para llamadas HTTP permitidas.
-   pytest para pruebas.
-   Ruff para formato y lint.
-   python-dotenv o configuración equivalente para variables locales.

Fijar versiones compatibles en `pyproject.toml` o archivo de
dependencias. No instalar paquetes innecesarios.

## 3. Estructura de carpetas

``` text
resellbot/
├── README.md
├── pyproject.toml
├── .env.example
├── .gitignore
├── alembic.ini
├── app/
│   ├── main.py
│   ├── config.py
│   ├── domain/
│   │   ├── models.py
│   │   ├── money.py
│   │   ├── profitability.py
│   │   └── scoring.py
│   ├── application/
│   │   ├── products.py
│   │   ├── drops.py
│   │   ├── market_data.py
│   │   ├── opportunities.py
│   │   └── inventory.py
│   ├── infrastructure/
│   │   ├── database/
│   │   │   ├── base.py
│   │   │   ├── models.py
│   │   │   └── session.py
│   │   ├── connectors/
│   │   │   ├── base.py
│   │   │   ├── manual_csv.py
│   │   │   └── example_source.py
│   │   ├── scheduler/
│   │   │   └── jobs.py
│   │   └── telegram/
│   │       └── client.py
│   ├── api/
│   │   └── routes/
│   └── dashboard/
│       └── streamlit_app.py
├── tests/
│   ├── unit/
│   ├── integration/
│   └── fixtures/
├── data/
│   └── .gitkeep
└── scripts/
    ├── init_db.py
    └── import_csv.py
```

La estructura puede ajustarse si el repositorio ya tiene una
organización coherente. No crear archivos vacíos sin propósito.

## 4. Límites entre capas

### Dominio

Contiene reglas puras: dinero, cálculo de márgenes, scoring y entidades.
No importa FastAPI, Streamlit, SQLAlchemy ni clientes HTTP.

### Aplicación

Implementa casos de uso: crear producto, registrar drop, importar
observaciones, calcular oportunidades, registrar compra y venta. Recibe
repositorios y servicios mediante dependencias.

### Infraestructura

Implementa persistencia, conectores, scheduler y Telegram. No decide si
una oportunidad es buena: entrega datos al dominio.

### API y dashboard

Presentan datos y reciben acciones del usuario. No duplican reglas de
negocio.

## 5. Interfaces de conectores

Definir una interfaz común para fuentes de mercado. Como mínimo, un
conector debe declarar:

-   Identificador y nombre de fuente.
-   Estado de disponibilidad.
-   Permisos y método de acceso documentados.
-   Método para obtener observaciones dentro de un alcance definido.
-   Tratamiento de errores y límites de frecuencia.

Los conectores deben devolver un modelo normalizado, no objetos
específicos de cada proveedor.

Implementar primero: 1. Importación CSV manual. 2. Conector de
demostración con fixtures locales. 3. Solo después, conectores reales
autorizados.

Nunca simular una API real ni presentar datos ficticios como actuales.

## 6. Configuración y ejecución

Toda configuración se centraliza en `app/config.py` y se valida al
arrancar.

Variables previstas: - `DATABASE_URL` - `TELEGRAM_BOT_TOKEN` -
`TELEGRAM_CHAT_ID` - `APP_TIMEZONE` - `LOG_LEVEL` - `SIMULATION_MODE`

`.env.example` contiene nombres y valores de ejemplo no secretos. `.env`
se ignora en Git.

## 7. Decisiones de despliegue

Primera versión: - Ejecución local. - SQLite en un directorio
persistente. - Scheduler en un único proceso. - Dashboard accesible solo
desde el equipo local.

No ejecutar varios procesos de scheduler sobre la misma base de datos.
Antes de pasar a VPS, documentar copias de seguridad, reinicio, logs,
actualizaciones y seguridad de red.

## 8. Criterios de aceptación

-   La aplicación arranca con instrucciones reproducibles.
-   Las capas no se importan en dirección inversa.
-   El dominio puede probarse sin red ni base de datos.
-   Un conector fallido no impide usar datos ya almacenados.
-   El dashboard no contiene fórmulas financieras duplicadas.
