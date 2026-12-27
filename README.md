# ResellBot

Herramienta personal para investigar oportunidades de reventa de zapatillas,
streetwear y coleccionables. Recopila datos de fuentes **autorizadas**, estima
márgenes y ayuda a priorizar oportunidades y gestionar inventario.

> Estado: funciones de la versión 1.0 implementadas. Los datos se
> escriben a mano, entran por CSV o son de demostración. Los conectores de
> [StockX](docs/STOCKX.md), [GOAT](docs/GOAT.md) y su respaldo, [Packet](docs/PACKET.md), están apagados hasta que pongas tus credenciales. [Novedades](docs/NOVEDADES.md).

La versión 1 **no realiza compras automáticas**, no elude CAPTCHA, colas ni
límites, y Telegram solo envía información. Ver
[docs/01_VISION_Y_REGLAS.md](docs/01_VISION_Y_REGLAS.md) y
[docs/02_ARQUITECTURA_Y_ESTRUCTURA.md](docs/02_ARQUITECTURA_Y_ESTRUCTURA.md). Qué está comprobado
y qué falta: [docs/VALIDACION.md](docs/VALIDACION.md). Antes de usar dinero:
[docs/PRIMERA_OPERACION.md](docs/PRIMERA_OPERACION.md).

## Requisitos

- Python 3.12 (también funciona con 3.13 y 3.14)
- Git

## Instalación

```bash
git clone https://github.com/charlie-HB-2001/resellbot.git
cd resellbot
python3.12 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
cp .env.example .env               # Windows: copy .env.example .env
```

Las claves, los avisos y el presupuesto se cambian en «Ajustes», que edita `.env` por ti. El resto, a mano.
Nunca subas `.env` al repositorio.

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
| `TELEGRAM_BOT_TOKEN` | vacío                         | Token del bot. Sin él, funciona sin Telegram.            |
| `TELEGRAM_CHANNEL_ID`| vacío                         | Canal para publicar fichas con un botón.                 |
| `TELEGRAM_PUBLIC_CALCULATOR` | `false`               | [Calculadora del bot](docs/AUTOMATIZACION.md#calculadora-para-tus-seguidores) abierta a cualquiera. |
| `TELEGRAM_CHAT_ID`   | vacío                         | Chat al que se envían las alertas.                       |
| `APP_TIMEZONE`       | `Europe/Madrid`               | Zona horaria para mostrar fechas (se guardan en UTC).    |
| `LOG_LEVEL`          | `INFO`                        | `DEBUG`, `INFO`, `WARNING`, `ERROR` o `CRITICAL`.        |
| `ALERT_MIN_SCORE`    | `60`                          | Puntuación mínima (0-100) para enviar una alerta.        |
| `ANALYSIS__*`        | ver enlace                    | [Parámetros del motor de análisis](docs/OPORTUNIDADES.md#8-configuración). |
| `DASHBOARD_PASSWORD` | vacío                         | [Contraseña del panel](docs/SEGURIDAD.md), de 12 caracteres o más. |
| `CAPITAL__*`         | 500 €, 200 € de reserva       | [Presupuesto y límites de compra](docs/AUTOMATIZACION.md#4-capital-y-límites). |
| Automatización       | ver enlace                    | [Avisos, tareas y frecuencias](docs/AUTOMATIZACION.md#8-variables). |
| `SIMULATION_MODE`    | `true`                        | Ver [Modo simulación](#modo-simulación).                 |

## Ejecutar

Ejecuta los comandos desde la raíz del proyecto, tras `python scripts/init_db.py`.

**Panel** (<http://127.0.0.1:8501>, solo accesible desde este equipo):

```bash
streamlit run app/dashboard/streamlit_app.py
```

Para probarlo sin datos propios, abre «Producto», ve a «Añadir datos» si ya tienes
alguno y pulsa «Cargar datos de esta fuente»: añade productos **ficticios** marcados como DEMO.

Páginas: Inicio (Resumen), Mercado (Fichas, Calculadora, Oportunidades, Producto, Lanzamientos), Cartera (Inventario,
Operaciones, Vender), Análisis (Backtesting), Configuración (Tarifas, Ajustes, Fuentes y sistema) y Ayuda (Cómo funciona). La cabecera
de cada una indica el modo, el origen de los precios y cuándo se guardó el último.

La estética está en `.streamlit/config.toml` (colores y tipografía) y `app/dashboard/panel.css` (el resto).
Las tipografías y los dibujos se sirven desde `app/dashboard/static`: el panel no pide nada a internet.
La tipografía es Geist, con licencia OFL, incluida en esa carpeta.

El botón «Sencillo | Pro» cambia cuánto se enseña, no los cálculos ni los datos. Sencillo es el que sale la
primera vez: quita del menú Lanzamientos, Backtesting y Fuentes y sistema (sus enlaces siguen abriendo) y
deja lo esencial en las demás. Lo que sigue describe el modo Pro. «Cómo funciona» es la guía para quien
empieza, y «Ayuda» explica la página abierta. Los textos están en `app/dashboard/guide_content.py`: al
cambiar una página, revisa también el suyo.

«Resumen» avisa en «Pendiente de ti» de plazos de devolución que acaban en una semana, pedidos sin novedades, ventas sin cobrar tras 14 días y stock de
más de 90. Separa el beneficio cobrado del estimado (`NO REALIZADO`) y de lo vendido sin cobrar, no
suma monedas distintas y dice cuántos precios son recientes, antiguos o DEMO.

«Fichas» enseña siete pares conocidos con la cuenta hecha por talla. Son ejemplos fijos, con precios
publicados y enlazados: están en `app/application/deal_sheets.py` y no se guardan en la base de datos.
En «Tus fichas» se crea la de un par visto en una tienda y sale el mensaje listo para copiar en Telegram. Solo
se guarda si no se pierde dinero ni vendiendo barato, y a las 24 horas ya no se puede borrar.
A los 30 días sale en «Pendiente de ti» para apuntar a cuánto se vende de verdad: es un acierto si habría
quedado dinero. El historial, con fallos y pendientes incluidos, también se puede copiar para publicarlo.
Con un canal puesto en «Ajustes > Avisos» (`TELEGRAM_CHANNEL_ID`) y el bot como administrador, la ficha y su
resultado se publican con un botón que pide confirmación. Nunca se publica nada solo.

«Calculadora» dice si una compra saldría a cuenta y cuánto pagar como máximo en cada marketplace, sin dar
de alta el producto ni guardar nada. Trae las comisiones de StockX, GOAT y Vinted (`KNOWN_FEES`, en
`app/application/fees.py`), que se usan mientras no guardes las tuyas, y un enlace para compartir la cuenta. Debajo está el convertidor de tallas (EU, US de hombre y mujer, UK).

«Vender» dice cuánto pedir para ganar lo que quieras, cuánto quedaría con una oferta y escribe el título y la
descripción del anuncio con sus tallas equivalentes. Solo afirma lo que marcas, y no guarda ni publica nada.

«Oportunidades» filtra y ordena los cálculos guardados. Al marcar una fila se abre su detalle: costes,
escenarios, precio máximo de compra, puntuación, riesgos y los precios que se usaron. Las decisiones hipotéticas no registran
compras.

**Programador** (tareas automáticas y comandos de Telegram; opcional):

```bash
python scripts/run_worker.py
```

Déjalo abierto en otra terminal. Tareas, frecuencias y límites en
[docs/AUTOMATIZACION.md](docs/AUTOMATIZACION.md).

### Streamlit Community Cloud

Se puede desplegar con `app/dashboard/streamlit_app.py` como archivo principal, solo
para probar con datos de demostración:

- **Los datos se pierden** cada vez que la aplicación se reinicia: la base es un archivo
  local. Las tablas se crean solas al arrancar.
- **La aplicación es pública** si el repositorio lo es. Ponle contraseña con
  `DASHBOARD_PASSWORD` ([cómo](docs/SEGURIDAD.md#panel)) o restríngela en «App settings > Sharing».
- **No hay programador** ni comandos de Telegram: las tareas solo se ejecutan a mano desde
  «Fuentes y sistema».
- Tras una actualización, el panel carga el código nuevo y actualiza la base de datos por su cuenta.
  Si aun así sale un `ImportError`, o cambian las dependencias, entra en «Manage app» y pulsa
  «Reboot app».

El panel lo recuerda en todas las páginas cuando se abre desde `*.streamlit.app`. Para llevar tus
compras y ventas reales, úsalo en tu equipo.

**API** (documentación interactiva en <http://127.0.0.1:8000/docs>):

```bash
uvicorn app.main:app --reload
```

No tiene autenticación: no la expongas fuera de tu equipo (`--host 0.0.0.0`).
El panel no necesita que la API esté en marcha.

| Ruta                                       | Uso                                             |
|--------------------------------------------|-------------------------------------------------|
| `/products`, `/products/{id}/variants`     | Productos y variantes                           |
| `/sources`, `/drops`                       | Fuentes y lanzamientos                          |
| `/opportunities/calculate`                 | Calcular y guardar una oportunidad              |
| `/opportunities`, `/opportunities/{id}`    | Consultar y cambiar de estado                   |
| `/opportunities/backtest`                  | Simular decisiones pasadas (no guarda nada)     |
| `/observations`                            | Añadir un precio a mano                         |
| `/fees`                                    | Tarifas por marketplace y región                |
| `/opportunities/alerts`                    | Reintentar alertas pendientes                   |
| `/purchases`, `/sales`                     | Registrar compras y ventas y cambiar su estado  |
| `/sales/results`                           | Beneficio estimado frente al realizado          |
| `/inventory`, `/inventory/summary`         | Existencias y resultado realizado               |
| `.../{id}/corrections`, `.../{id}/history` | Corregir una compra o venta y ver su historial  |
| `/capital`                                 | Capital comprometido y disponible               |
| `/system`, `/system/tasks/{key}/run`       | Tareas: ver, ejecutar y pausar (`.../paused`)   |
| `/connectors`, `/connectors/{key}/run`     | Ver y consultar conectores                      |
| `/sources/{id}/resume`, `/system/telegram/resume` | Reactivar una fuente o Telegram          |

Los importes van en céntimos enteros y las fechas deben llevar zona horaria.

## Modo simulación

ResellBot **nunca compra ni vende**: solo anotas operaciones que haces tú. El
modo decide cómo se guardan:

- `SIMULATION_MODE=true` (por defecto): las compras se marcan como simuladas,
  igual que sus lotes y ventas. Sirve para practicar.
- `SIMULATION_MODE=false`: registras operaciones reales.

Cada modo solo muestra, modifica y suma sus propios registros. Una compra
simulada no se convierte en real y no cierra su oportunidad. Las alertas enviadas
en simulación empiezan por `[SIMULACIÓN]` y el panel muestra esa etiqueta en
la cabecera de cada página y en la barra lateral. También
puedes anotar [decisiones hipotéticas](docs/AUTOMATIZACION.md#6-decisiones-simuladas).

## Producto

Elige el producto (el buscador admite marca, nombre o SKU) y la variante. La ficha se reparte en
«Resumen», «Comparar», «Precios», «Lanzamientos», «Datos» y «Añadir datos». El gráfico muestra una sola moneda
cada vez y no une los puntos. Un precio mal anotado se descarta con su motivo en «Datos»: deja de
contar, no se borra y se puede recuperar. Una errata en el producto o en la variante se corrige en
«Añadir datos» sin perder sus precios ni sus operaciones. Al subir un CSV se ven las filas válidas y
el motivo de cada rechazo, y no se guarda nada hasta pulsar «Importar filas válidas»
([formato](docs/IMPORTACION_CSV.md)).

«Comparar» pone en una tabla cada talla con su precio en cada plataforma, siempre en EUR y de una sola
condición. «Todo» junta los tres tipos, cada uno en su columna; si eliges ventas completadas (mediana de
60 días), precio pedido (el más barato) o pujas (la más alta), dice además qué plataforma gana. Puede restar la comisión de cada una con las [tarifas](#tarifas) guardadas.
Compara lo que ya está en la base: lo que traen las fuentes conectadas y lo que anotes con el nombre de
la plataforma en «Fuente» ([de dónde salen](docs/FUENTES.md#comparar-plataformas)). «Referencia» usa
StockX y GOAT; las demás plataformas son un respaldo que solo cuenta si esas dos no tienen el dato.

Las tallas equivalentes van en la misma fila: «EU 42» y «US 8.5 M» en unas Nike. Se convierten con la
guía de cada marca (Nike, Jordan, adidas, Yeezy y New Balance); en las demás, cada sistema va aparte.

## Lanzamientos

Es una agenda: los confirmados se agrupan en «Esta semana», «Próximos 30 días» y «Más adelante».
Los rumores, las fechas esperadas y los que no tienen fecha van aparte, en «Sin fecha confirmada».
Las horas se muestran en `APP_TIMEZONE`. Si solo conoces el día, deja la hora vacía: se muestra «sin
hora» y el lanzamiento sigue como próximo hasta que acabe ese día. «Editar» cambia el estado (por
ejemplo, de rumor a confirmado), la fecha, el precio o las notas; los pasados se editan marcando su
fila. Todo se añade a mano; no hay ninguna fuente automática de lanzamientos.

## Tarifas

«Añadir estas tarifas» guarda las de StockX, GOAT y Vinted, leídas en su página oficial con su fecha
(`KNOWN_FEES`, en `app/application/fees.py`). No aplica el mínimo de 5 € de StockX.

Distingue las tarifas al día de las antiguas (más de 180 días, `ANALYSIS__FEE_MAX_AGE_DAYS`) y de las
que nadie ha comprobado. «Probar una tarifa» calcula la comisión de una venta de ejemplo y no guarda
nada. Al actualizar una tarifa, la anterior se conserva.

## Oportunidades

1. Añade precios en «Producto» (a mano, pegando una lista de fechas y precios, o con un CSV). Hacen falta al menos 3 ventas
   completadas recientes: los anuncios solo sirven de referencia.
2. Guarda en «Tarifas» la comisión de cada marketplace y región, con la fecha en que la
   comprobaste. ResellBot no incluye ninguna.
3. Calcula en «Oportunidades». Verás los escenarios conservador y base, la puntuación con
   sus motivos y los riesgos. «Datos insuficientes» es un resultado válido.
4. Antes de usar dinero, comprueba en «Backtesting» cuánto se habría equivocado el motor.

Fórmulas, umbrales, configuración y límites en [docs/OPORTUNIDADES.md](docs/OPORTUNIDADES.md).

## Backtesting

«Repetir el pasado» rehace el análisis en fechas pasadas y lo compara con las ventas posteriores. El
informe dice cuándo se ejecutó, qué periodo cubre y qué decisiones no se pueden comparar todavía. En
simulación, «Tus decisiones» cuenta aciertos y errores, con los datos reales y los ficticios por
separado. Con menos de 30 casos avisa de que la muestra es pequeña.

## Descargas CSV

Se pueden descargar las oportunidades y los lotes filtrados, las compras, las ventas y los precios de
una variante. Cada archivo lleva las filas que se ven, con moneda y fecha, e indica si son datos DEMO o
simulados. Se abren directamente en Excel en español: van separados por punto y coma y con coma
decimal. No incluye referencias de pedido ni de venta.

## Fuentes y sistema

Muestra si el worker está en marcha, si Telegram está probado o solo configurado, qué tareas y fuentes
fallan y cuánto capital queda. Con el worker detenido, las tareas solo se ejecutan a mano. Las críticas
piden confirmación. Un conector sin permiso verificado no se puede reactivar desde el panel. «Enviar
mensaje de prueba» manda un mensaje real a tu chat.

## Telegram

Avisa de oportunidades, lanzamientos próximos y pedidos sin novedades, envía un resumen diario
y responde a comandos como `/capital` o `/pause`. Solo contesta a los chats autorizados y no
puede comprar. Cómo crear el bot y configurarlo:
[docs/AUTOMATIZACION.md](docs/AUTOMATIZACION.md#3-telegram).

Una oportunidad genera alerta si alcanza `ALERT_MIN_SCORE`, tiene beneficio estimado, su
confianza es media o alta y el resultado es «Revisar» o «Vigilar». Los datos de demostración
nunca generan alertas.

## Compras, existencias y ventas

- Al marcar una compra como recibida se crean sus lotes. El coste total (precio,
  envío, impuestos y otros) se reparte por unidad sin perder céntimos; si no es
  exacto, se crean dos lotes que difieren en un céntimo.
- «Inventario» muestra el coste del stock por moneda y por antigüedad, con filtros, orden y
  descarga en CSV de lo filtrado. Los tramos de antigüedad no aconsejan rebajar ni vender. El detalle
  de cada lote calcula el precio mínimo de venta en cada marketplace con tarifa guardada, para no
  perder dinero y para el ROI que elijas.
- En «Operaciones», cada compra, venta o corrección se revisa en un resumen antes de guardarla.
  «Apuntar varias compras de una lista» registra de golpe lo que ya se tiene, con lo que costó.
  Cancelar, devolver y reembolsar piden además una confirmación, porque no se pueden deshacer.
- Un anuncio no descuenta existencias; una venta sí. Cancelar una venta pendiente
  las devuelve.
- El beneficio realizado solo cuenta ventas **completadas y liquidadas**. Las
  reembolsadas se muestran aparte.
- Cada moneda se resume por separado.
- Los filtros, el orden y la fila abierta de cada lista se conservan al cambiar de página.
- «Operaciones > Por meses» suma lo vendido y cobrado cada mes (importe, costes, beneficio y ROI) y lo
  descarga en CSV. Cuenta el mes de cobro en tu hora local. «Qué te deja más» compara marcas, productos
  y marketplaces, con los días que tardaste en vender.
- «Operaciones > Estimado y real» compara cada venta cobrada con lo que se estimó al comprarla.
- Una compra que supera tus límites de capital se rechaza, salvo que confirmes que quieres
  registrarla. Los errores se corrigen con historial en «Operaciones > Corregir».

## Conectores

Toda fuente implementa `MarketConnector` (`app/infrastructure/connectors/base.py`):
identidad, permiso y método de acceso, disponibilidad, frecuencia mínima y
obtención de observaciones normalizadas dentro de un alcance. Un fallo se guarda
en la fuente y no afecta al resto; si se repite, [se suspende](docs/FUENTES.md#cuando-una-fuente-falla). Para añadir una fuente real:

1. Revisa sus condiciones de uso y rellena su ficha, como explica
   [docs/FUENTES.md](docs/FUENTES.md). Con `permission_verified=False` no se ejecuta.
2. Implementa la interfaz con pruebas y añádela a `registry.py`.

Las fuentes estudiadas y su situación están en [docs/FUENTES.md](docs/FUENTES.md); cómo conectar
StockX, GOAT y Packet, en [docs/STOCKX.md](docs/STOCKX.md), [docs/GOAT.md](docs/GOAT.md) y
[docs/PACKET.md](docs/PACKET.md).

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
| `fee_schedules`       | Tarifas por marketplace y región, con su fecha de verificación.      |
| `opportunities`       | Cálculos con su versión de fórmula, sus datos de entrada y su detalle. |
| `purchases`           | Compras registradas a mano, reales o simuladas (sin datos de pago).  |
| `inventory_lots`      | Unidades en stock y su coste.                                        |
| `sales`               | Ventas; solo `completed` + liquidada cuenta como ingreso realizado.  |
| `operation_changes`   | Historial de cambios de compras y ventas.                            |
| `simulated_decisions` | Decisiones hipotéticas del modo simulación.                          |
| `task_states`, `task_runs` | Situación y ejecuciones de las tareas.                          |
| `notifications`       | Avisos enviados, para no repetirlos.                                 |
| `system_flags`        | Pausa general y señal de vida del programador.                       |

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

Con el programador en marcha se guarda una copia al día en `data/backups/diarias` y se conservan las
14 últimas. En «Ajustes > Copias de seguridad» puedes descargar la más reciente, o elegir otra
carpeta (OneDrive, un disco externo) donde dejar también cada copia (`BACKUP_FOLDER`). También puedes hacerla a mano:

```bash
python scripts/backup_db.py backup                 # crea backups/resellbot-AAAAMMDDTHHMMSSZ.db
```

La copia se hace con la API de backup de SQLite y se verifica con
`PRAGMA integrity_check`. `backups/` no se sube al repositorio.

Para **restaurar**, lo más fácil es «Ajustes > Copias de seguridad», sin parar nada. A mano:

1. Detén la API y cualquier otro proceso que use la base de datos.
2. Prueba primero la copia en una base temporal:
   `python scripts/backup_db.py restore backups/resellbot-....db --target /tmp/prueba.db`
3. Si está bien, restaura sobre la base real. El comando se niega a sobrescribir sin
   `--overwrite`, y aun así guarda la base anterior en `data/backups/`:
   `python scripts/backup_db.py restore backups/resellbot-....db --overwrite`

## Pruebas y calidad

```bash
pytest
ruff check .
ruff format --check .
```

GitHub ejecuta lo mismo en cada pull request y en `main`, con Python 3.12, 3.13 y 3.14
(`.github/workflows/pruebas.yml`).

## Estructura

```text
app/
├── config.py          # configuración validada
├── main.py            # API FastAPI
├── worker.py          # proceso de tareas y comandos de Telegram
├── domain/            # reglas puras: dinero, estados, rentabilidad y puntuación
├── application/       # casos de uso: productos, lanzamientos, datos de mercado,
│                      # oportunidades, alertas, inventario, capital y tareas
├── infrastructure/
│   ├── database/      # tablas, sesión y copias de seguridad
│   ├── connectors/    # interfaz común, CSV manual, demostración, StockX, GOAT y Packet
│   ├── telegram/      # envío de mensajes y lectura de comandos
│   ├── scheduler.py   # APScheduler
│   └── logging.py     # logs JSON saneados
├── api/               # contratos y rutas de la API
└── dashboard/         # panel Streamlit (una página por archivo en views/)
migrations/            # migraciones Alembic
scripts/               # init_db, import_csv, backup_db, run_worker
tests/
├── unit/
├── integration/
└── fixtures/          # CSV de prueba (datos ficticios, solo para tests)
data/                  # base de datos local (no se versiona)
docs/                  # visión, reglas, arquitectura, modelo de datos y plantilla CSV
```
