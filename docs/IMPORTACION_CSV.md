# Importación manual de observaciones (CSV)

Plantilla vacía: [`plantilla_observaciones.csv`](plantilla_observaciones.csv).
Copia el archivo, rellena una fila por precio observado y ejecuta:

```bash
python scripts/import_csv.py mis_observaciones.csv
```

El archivo va separado por comas o por punto y coma. Vale tanto el «CSV UTF-8» de Excel como su «CSV»
normal. Debe tener esta cabecera exacta
(el orden de las columnas da igual; solo pueden faltar `region` y `sample_size`):

```text
brand,product_name,sku,size,source,observed_at,price,currency,observation_type,condition,source_reference,region,sample_size
```

## Columnas

| Columna            | Obligatoria | Formato y reglas                                                                                       |
|--------------------|-------------|--------------------------------------------------------------------------------------------------------|
| `brand`            | sí          | Marca. Se compara sin distinguir mayúsculas.                                                          |
| `product_name`     | sí          | Nombre del modelo. Marca + nombre identifican el producto.                                            |
| `sku`              | no          | Código del fabricante. Un SKU no puede pertenecer a dos productos distintos.                          |
| `size`             | sí          | Talla **con su sistema**: `EU 42`, `US 9.5`, `UK 8`, o `XS`–`XXXL`, `ONE SIZE`. `42` a secas se rechaza. |
| `source`           | sí          | Nombre de la fuente. Si no existe se crea con tipo `manual_import`.                                   |
| `observed_at`      | sí          | Día o día y hora, en la hora de `APP_TIMEZONE`: `31/12/2026` (el **día** primero), `31/12/2026 18:30` o `2026-12-31`. También ISO 8601 con zona: `2026-12-01T10:00:00Z`. Se guarda en UTC. |
| `price`            | sí          | Importe positivo con punto o coma decimal (`189.99`). `1.200` se rechaza: puede ser mil o uno. Con `EUR` vale el símbolo `€`. |
| `currency`         | sí          | Código ISO 4217 (`EUR`, `USD`, `GBP`…). Se conserva la moneda original; no se convierte.              |
| `observation_type` | sí          | `active_listing`, `completed_sale`, `bid`, `ask` u `official_retail`.                                 |
| `condition`        | no          | `new`, `used` o `unknown`. Vacío = `unknown`.                                                         |
| `source_reference` | no          | Identificador o URL permitida de la observación. No pongas datos personales.                          |
| `region`           | no          | Región del precio (`ES`, `EU`…). Vacío = desconocida.                                                 |
| `sample_size`      | no          | Entero positivo si el precio resume varias operaciones. Vacío = desconocido.                          |

**Importante:** un anuncio activo (`active_listing`) es un precio pedido, no
una venta. Usa `completed_sale` solo para ventas que se han producido de verdad.

Las observaciones importadas a mano se guardan como **no verificadas**.

## Validación e informe

- Si la cabecera no es la esperada, **no se importa nada** (código de salida 1).
- Cada fila se valida por separado: fecha, zona horaria, fecha no futura,
  moneda, precio positivo y con decimales válidos, talla con sistema, tipo de
  observación y condición.
- Una fila es **duplicada** si ya existe una observación con la misma variante,
  fuente, fecha, tipo, condición, precio, moneda, región y referencia. Reimportar el
  mismo archivo no crea duplicados. Tampoco recupera un precio que hayas descartado en el panel.
- Unas comillas sin cerrar harían que varias filas se leyeran como una sola: esa fila se rechaza y
  el motivo lo explica.
- Al terminar se imprime un informe con las filas importadas y cada fila
  rechazada con su número de línea y motivo. Si hay rechazos, el código de
  salida es 2. Ningún error se descarta en silencio.

Ejemplo de informe:

```text
Filas procesadas: 3
Importadas: 2
Rechazadas: 1
  Fila 3 (Datos inválidos): el precio debe ser positivo: '-5.00'
```
