# 03 --- Modelo de datos, calidad y trazabilidad

## 1. Objetivo

Diseñar un esquema pequeño pero suficiente para seguir productos,
variantes, lanzamientos, precios, oportunidades, compras, inventario y
ventas.

Usar SQLAlchemy y SQLite al principio. Guardar dinero en céntimos
enteros y fechas en UTC.

## 2. Entidades principales

### Product

Campos sugeridos: - `id`: UUID o entero interno. - `brand`: marca. -
`name`: nombre del modelo. - `category`: sneakers, apparel, collectible
u otra. - `description`: opcional. - `created_at`, `updated_at`.

### Variant

-   `id`
-   `product_id`
-   `sku`: nullable, índice si existe.
-   `size`: texto normalizado, por ejemplo `EU 42`.
-   `colorway`: nullable.
-   `region`: nullable.
-   `external_id`: nullable.

No asumir que una talla EU equivale directamente a US o UK. Conservar
sistema de tallaje y región.

### Drop

-   `id`
-   `product_id`
-   `source_id`
-   `release_at`: UTC, nullable si desconocido.
-   `release_status`: rumor, expected, confirmed, released, cancelled.
-   `retail_price_minor`: céntimos, nullable.
-   `currency`: ISO 4217.
-   `official_url`: nullable.
-   `last_verified_at`
-   `notes`

Un rumor no debe aparecer como lanzamiento confirmado.

### Source

-   `id`
-   `name`
-   `source_type`: official, marketplace, manual_import, demo.
-   `access_method`
-   `terms_url`
-   `enabled`
-   `last_success_at`
-   `last_error_at`
-   `last_error_message`

### MarketObservation

-   `id`
-   `variant_id`
-   `source_id`
-   `observed_at`
-   `price_minor`
-   `currency`
-   `observation_type`: active_listing, completed_sale, bid, ask,
    official_retail.
-   `condition`: new, used, unknown.
-   `region`
-   `quantity_or_sample_size`: nullable.
-   `source_reference`: identificador o URL permitida.
-   `is_verified`
-   `raw_payload_hash`: opcional; evitar guardar datos personales
    innecesarios.

Es esencial distinguir `active_listing` de `completed_sale`.

### Opportunity

-   `id`
-   `variant_id`
-   `calculated_at`
-   `estimated_sale_price_minor`
-   `estimated_fees_minor`
-   `estimated_shipping_minor`
-   `estimated_other_costs_minor`
-   `estimated_profit_minor`
-   `estimated_roi_basis_points`
-   `score`
-   `confidence`
-   `status`: watch, review, dismissed, purchased, expired.
-   `calculation_version`
-   `explanation`

Guardar versión de fórmula para poder reproducir resultados antiguos.

### Purchase

-   `id`
-   `variant_id`
-   `quantity`
-   `unit_purchase_price_minor`
-   `currency`
-   `purchase_at`
-   `retailer`
-   `order_reference`: opcional y no sensible.
-   `inbound_shipping_minor`
-   `taxes_minor`
-   `other_costs_minor`
-   `status`: planned, ordered, shipped, received, cancelled, returned.

No guardar números de tarjeta, contraseñas ni datos de pago.

### InventoryLot

-   `id`
-   `purchase_id`
-   `variant_id`
-   `quantity_acquired`
-   `quantity_available`
-   `unit_cost_basis_minor`
-   `condition`
-   `location_note`
-   `created_at`

### Sale

-   `id`
-   `inventory_lot_id`
-   `quantity`
-   `gross_sale_minor`
-   `platform_fee_minor`
-   `outbound_shipping_minor`
-   `refund_minor`
-   `other_costs_minor`
-   `currency`
-   `sold_at`
-   `settled_at`
-   `status`: listed, sold_pending, completed, refunded, cancelled.
-   `marketplace`
-   `sale_reference`

Solo una venta `completed` y liquidada debe contar como ingreso
realizado, según las reglas contables definidas.

## 3. Relaciones e integridad

-   Product 1:N Variant.
-   Product 1:N Drop.
-   Variant 1:N MarketObservation.
-   Variant 1:N Opportunity.
-   Variant 1:N Purchase.
-   Purchase 1:N InventoryLot si se admiten lotes parciales.
-   InventoryLot 1:N Sale.

Añadir claves foráneas, índices en SKU, fecha, fuente, variante y
estado. Evitar borrados en cascada que destruyan historial financiero.

## 4. Monedas

No sumar monedas diferentes. En la primera versión, permitir EUR como
moneda base. Si una fuente devuelve otra moneda: - conservar moneda
original; - registrar tipo de cambio, fuente y fecha si se convierte; -
no convertir sin dato verificable; - mostrar claramente el valor
convertido como estimación.

## 5. Calidad y procedencia

Cada observación debe incluir: - Fuente. - Momento de captura. - Tipo de
precio. - Moneda. - Estado de verificación. - Región y condición cuando
estén disponibles.

Si falta una información importante, marcarla como desconocida. No
inventar volumen de ventas, tallas, comisiones o disponibilidad.

## 6. Importación CSV

Crear una plantilla documentada con columnas:
`brand, product_name, sku, size, source, observed_at, price, currency, observation_type, condition, source_reference`

Validar: - encabezados; - fechas; - moneda; - precio positivo; - tipo de
observación permitido; - duplicados razonables.

Generar un informe de filas importadas, rechazadas y motivo. No
descartar silenciosamente errores.

## 7. Migraciones y copias

Usar Alembic cuando haya cambios de esquema persistentes. Añadir un
comando de backup de SQLite y documentar restauración. Probar restaurar
una copia en una base temporal.

## 8. Pruebas obligatorias

-   Crear producto y variante.
-   Rechazar precio negativo.
-   Distinguir anuncio activo de venta completada.
-   Mantener historial al cambiar el precio actual.
-   Evitar duplicados de importación.
-   No sumar monedas incompatibles.
-   No borrar compras/ventas accidentalmente.
