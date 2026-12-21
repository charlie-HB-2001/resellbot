# Fuentes de datos

Orden de uso: entrada manual, CSV del usuario, datos de demostración y, solo tras verificar
sus condiciones, APIs oficiales o feeds. No hay scraping. Hoy **no hay ninguna fuente externa
conectada**.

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
