# Fuentes de datos

Orden de uso: entrada manual, CSV del usuario, datos de demostración y, solo tras verificar
sus condiciones, APIs oficiales o feeds. ResellBot no hace scraping. Las fuentes externas son
[StockX](STOCKX.md) y [GOAT](GOAT.md), con sus API oficiales, y [Packet](PACKET.md) como respaldo:
están apagadas hasta que pongas tus credenciales. Packet no es oficial: es una excepción aprobada
por el usuario el 25/12/2026 para KicksDB, su antecesor.

## Fichas

| Ficha           | Entrada manual y CSV                                   | Demostración                         |
|-----------------|--------------------------------------------------------|--------------------------------------|
| Documentación   | [IMPORTACION_CSV.md](IMPORTACION_CSV.md)               | Esta página                          |
| Autenticación   | Ninguna                                                | Ninguna                              |
| Datos permitidos | Los que puedas usar según las condiciones de su origen | Precios inventados                   |
| Límites         | Sin consultas externas                                 | Una carga cada 30 días               |
| Coste           | Gratis                                                 | Gratis                               |
| Atribución      | Cada dato conserva el nombre de su fuente              | Siempre marcada como DEMO            |
| Retención       | La que permita el origen; la decides tú                | Sin límite                           |
| Errores         | Informe con cada fila rechazada y su motivo            | Se anotan en la fuente               |

## Fuentes externas estudiadas

Comprobado el 24/12/2026 en la documentación pública de cada una; SneakerPulse, el 29/12/2026.

| Fuente | Qué ofrece su API oficial | Situación |
|--------|---------------------------|-----------|
| StockX | Precio pedido más bajo y puja más alta por talla. Sin ventas completadas | Conector hecho; exige que StockX apruebe tu acceso y [aclarar sus condiciones](STOCKX.md#condiciones-de-stockx) |
| GOAT (alias) | Precios y [ventas recientes](https://docs.alias.org/) por producto | [Conector hecho](GOAT.md); el token lo concede el equipo de alias |
| Vinted | Solo gestiona [tus propios anuncios](https://pro-docs.svc.vinted.com), con precio sugerido, para empresas Vinted Pro admitidas | Sin conector: usa el CSV |
| eBay | Anuncios activos; las ventas, solo para socios aprobados | Sin conector: su [licencia](https://developer.ebay.com/join/api-license-agreement) prohíbe usar sus datos «to suggest or model prices» |
| SneakerPulse | [Archivos](https://sneakers-pulse.com/free-data) con licencia CC BY 4.0, sin tallas. Las ventas por talla de cada página no muestran licencia y [salen de GOAT y StockX](https://sneakers-pulse.com/methodology) a través de kicks.dev | Sin conector: no añadir ni actualizar fichas con ella hasta aclarar el permiso |

## Comparar plataformas

«Producto > Comparar» reúne los precios guardados por talla. Lo que aporta cada plataforma:

| Plataforma  | Ventas completadas | Precio pedido y pujas | Cómo entra |
|-------------|--------------------|-----------------------|------------|
| StockX      | A mano o CSV       | Conector              | [STOCKX.md](STOCKX.md) |
| GOAT        | Conector           | A mano o CSV          | [GOAT.md](GOAT.md) |
| Packet     | No                 | Solo precio pedido    | [PACKET.md](PACKET.md), de respaldo |
| Flight Club | A mano o CSV       | A mano o CSV          | Sin conector |
| Otras       | A mano o CSV       | A mano o CSV          | Escribe su nombre en «Fuente» |

**Prioridad.** La columna «Referencia» sale de StockX y GOAT. Las demás plataformas solo se usan si esas
dos no tienen el dato. Entre varias, las ventas dan la mediana; el precio pedido, el más barato; las
pujas, la más alta. El motor de oportunidades usa todas las ventas guardadas, pero deja fuera Packet si hay un dato propio de
StockX o GOAT.

La idea viene de [Sneaks-API](https://github.com/druv5319/Sneaks-API), pero no se usa su código: consulta
webs y servicios internos sin permiso, se hace pasar por un navegador y reutiliza cookies de protección
contra bots. Además no se actualiza desde diciembre de 2021 y sus usuarios avisan de que ya no funciona:
GOAT responde 403. Hacerlo funcionar sería saltarse esas protecciones, y eso va contra las [reglas del proyecto](01_VISION_Y_REGLAS.md).

## Añadir una fuente externa

1. Lee su documentación y sus condiciones, y comprueba que permiten este uso.
2. Rellena todos los campos de `SourcePolicy` (`app/infrastructure/connectors/base.py`); sin
   ellos el conector no se puede crear. Pon la URL de las condiciones en `terms_url`.
3. Deja `permission_verified=False` hasta tener el permiso confirmado: el conector no se
   ejecuta y la aplicación propone la entrada manual o el CSV.
4. Implementa `MarketConnector` con pruebas y añádelo a `registry.py`.

## Cuando una fuente falla

El conector lanza un `ConnectorError` con su categoría (`app/domain/errors.py`):

| Error                               | Qué hace la aplicación                                          |
|-------------------------------------|-----------------------------------------------------------------|
| `PermissionDeniedError`             | Suspende la fuente hasta que la reactives. No reintenta.        |
| `RateLimitError` con `retry_after`  | Espera lo que pide la fuente                                    |
| Cualquier otro, 3 veces seguidas    | La suspende 24 horas; después prueba una vez                    |
| Fallo de nuestra base de datos      | Lo anota, pero no culpa a la fuente                             |

El motivo y el botón «Reactivar» están en «Fuentes y sistema» (en la API,
`POST /sources/{id}/resume`).

## Observación normalizada

Todo conector devuelve `ObservationInput`: variante (id interno, o marca, nombre, SKU y
talla), fuente, fecha en UTC, precio en céntimos, moneda, tipo, condición, región, tamaño de
muestra y referencia. Región, tamaño y referencia van vacíos si no se conocen.
