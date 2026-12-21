# ResellBot

Herramienta personal para investigar oportunidades de reventa de zapatillas,
streetwear y coleccionables. Recopila datos de fuentes **autorizadas**, estima
márgenes y ayuda a priorizar oportunidades y gestionar inventario.

> Estado: **esqueleto base**. Todavía no hay lógica de negocio; cada fase se
> implementará según los documentos de `docs/`.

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
├── domain/            # reglas puras: dinero, márgenes, scoring
├── application/       # casos de uso
├── infrastructure/    # base de datos, conectores, scheduler, Telegram
├── api/               # rutas de la API
└── dashboard/         # panel Streamlit
tests/
├── unit/
└── integration/
data/                  # base de datos local (no se versiona)
docs/                  # visión, reglas y arquitectura
```

Las carpetas se irán llenando fase a fase; no se crean archivos vacíos sin
propósito.
