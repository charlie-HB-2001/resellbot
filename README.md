# ResellBot

Herramienta personal para investigar oportunidades de reventa de zapatillas,
streetwear y coleccionables. Recopila datos de fuentes **autorizadas**, estima
márgenes y ayuda a priorizar oportunidades y gestionar inventario.

> Estado: **modelo de datos** (fase 03). Hay esquema de base de datos,
> migraciones, importación CSV y copias de seguridad; todavía no hay cálculo de
> oportunidades, conectores reales, dashboard ni alertas.

La versión 1 **no realiza compras automáticas**, no elude CAPTCHA, colas ni
límites, y Telegram solo envía información. Ver
[docs/01_VISION_Y_REGLAS.md](docs/01_VISION_Y_REGLAS.md) y
[docs/02_ARQUITECTURA_Y_ESTRUCTURA.md](docs/02_ARQUITECTURA_Y_ESTRUCTURA.md).

## Requisitos

- Python 3.12 (también funciona con 3.13)
- Git

## Instalación

```bash
git clone https://github.com/mono10Carmona/resellbot.git
cd resellbot
python3.12 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
cp .env.example .env               # Windows: copy .env.example .env
```

Edita `.env` si lo necesitas. Nunca subas `.env` al repositorio.

Crea la base de datos (o actualízala tras descargar cambios):

```bash
python scripts/init_db.py
```

## Configuración

Toda la configuración está en `app/config.py` y se valida al arrancar: un valor
inválido detiene la aplicación con un mensaje claro.

| Variable             | Por defecto                   | Descripción                                              |
|----------------------|-------------------------------|----------------------------------------------------------|
| `DATABASE_URL`       | `sqlite:///data/resellbot.db` | Base de datos (solo SQLite en la v1).                    |
| `TELEGRAM_BOT_TOKEN` | vacío                         | Token del bot. Si se define, `TELEGRAM_CHAT_ID` también. |
| `TELEGRAM_CHAT_ID`   | vacío                         | Chat al que se envían las alertas.                       |
| `APP_TIMEZONE`       | `Europe/Madrid`               | Zona horaria para mostrar fechas (se guardan en UTC).    |
| `LOG_LEVEL`          | `INFO`                        | `DEBUG`, `INFO`, `WARNING`, `ERROR` o `CRITICAL`.        |
| `SIMULATION_MODE`    | `true`                        | Modo simulación, sin compras reales.                     |

## Ejecutar

```bash
uvicorn app.main:app --reload
```

Comprueba que responde en <http://127.0.0.1:8000/health>.

## Modelo de datos

Definido en [docs/03_DATOS_Y_MODELOS.md](docs/03_DATOS_Y_MODELOS.md) e
implementado en `app/infrastructure/database/models.py`:

| Tabla                 | Contenido                                                            |
|-----------------------|----------------------------------------------------------------------|
| `products`            | Marca, modelo y categoría (vacía si se desconoce).                   |
| `variants`            | Talla con su sistema (`EU 42`), SKU, color y región.                 |
| `sources`             | Fuentes de datos, tipo, método de acceso y último éxito/error.       |
| `drops`               | Lanzamientos: `rumor`, `expected`, `confirmed`, `released`, `cancelled`. |
| `market_observations` | Precios observados. Solo se añaden: el historial nunca se pisa.      |
| `opportunities`       | Cálculos de rentabilidad con la versión de fórmula usada.            |
| `purchases`           | Compras registradas a mano (sin datos de pago).                      |
| `inventory_lots`      | Unidades en stock y su coste.                                        |
| `sales`               | Ventas; solo `completed` + liquidada cuenta como ingreso realizado.  |

Reglas que aplica la base de datos:

- **Dinero** en céntimos enteros (`*_minor`) siempre junto a su moneda ISO 4217.
  `app/domain/money.py` impide sumar o comparar monedas distintas; una
  conversión exige un tipo de cambio con fuente y fecha y queda marcada como
  estimación.
- **Fechas** en UTC; una fecha sin zona horaria se rechaza.
- Precios negativos, estados desconocidos y monedas mal escritas se rechazan
  con restricciones `CHECK`.
- **Sin borrados destructivos:** las claves foráneas son `RESTRICT` y las
  compras, lotes y ventas no se pueden borrar desde la aplicación; se cancelan
  cambiando su estado.

### Migraciones

El esquema se gestiona con Alembic (`migrations/`). Tras cambiar un modelo:

```bash
alembic revision --autogenerate -m "describe el cambio"
alembic upgrade head
```

Revisa siempre la migración generada antes de subirla. Los tests fallan si un
modelo cambia sin su migración.

### Importar observaciones desde CSV

```bash
python scripts/import_csv.py mis_observaciones.csv
```

Formato, validaciones e informe de errores en
[docs/IMPORTACION_CSV.md](docs/IMPORTACION_CSV.md).

### Copias de seguridad

```bash
python scripts/backup_db.py backup                 # crea backups/resellbot-AAAAMMDDTHHMMSSZ.db
```

La copia se hace con la API de backup de SQLite y se verifica con
`PRAGMA integrity_check`. `backups/` no se sube al repositorio.

Para **restaurar**:

1. Detén la API y cualquier otro proceso que use la base de datos.
2. Prueba primero la copia en una base temporal:
   `python scripts/backup_db.py restore backups/resellbot-....db --target /tmp/prueba.db`
3. Si está bien, restaura sobre la base real (el comando se niega a
   sobrescribir sin `--overwrite`):
   `python scripts/backup_db.py restore backups/resellbot-....db --overwrite`

## Pruebas y calidad

```bash
pytest
ruff check .
ruff format --check .
```

## Estructura

```text
app/
├── config.py          # configuración validada
├── main.py            # API FastAPI (de momento solo /health)
├── domain/            # reglas puras: dinero (money.py), estados y tallas (models.py)
├── application/       # casos de uso: importar y consultar observaciones (market_data.py)
├── infrastructure/
│   ├── database/      # tablas, sesión y copias de seguridad
│   └── connectors/    # lectura de la plantilla CSV (manual_csv.py)
├── api/               # rutas de la API
└── dashboard/         # panel Streamlit
migrations/            # migraciones Alembic
scripts/               # init_db, import_csv, backup_db
tests/
├── unit/
├── integration/
└── fixtures/          # CSV de prueba (datos ficticios, solo para tests)
data/                  # base de datos local (no se versiona)
docs/                  # visión, reglas, arquitectura, modelo de datos y plantilla CSV
```

Las carpetas se irán llenando fase a fase; no se crean archivos vacíos sin
propósito.
