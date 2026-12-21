# Cálculo de oportunidades (fórmula `v1`)

Implementado en `app/domain/profitability.py` y `app/domain/scoring.py`. Todo se
calcula en céntimos enteros. El resultado es una **estimación por unidad**, nunca
un beneficio realizado.

Los documentos del proyecto no fijan pesos ni umbrales: los de esta página son
una propuesta inicial. Si cambias alguno, cambia también `CALCULATION_VERSION`.

## 1. Precio de venta estimado

Solo se usan observaciones en EUR y de la misma condición (nuevo o usado) que la
oportunidad. Las de otra moneda o condición desconocida se excluyen y se cuentan
en la explicación.

1. **Mediana de las ventas completadas** de los últimos 90 días.
2. Si no hay ninguna, el **anuncio más barato** de los últimos 30 días. Es un
   precio pedido, no una venta: la confianza es baja y la puntuación se limita a 40.
3. Si tampoco hay, no se calcula nada.

Los datos ficticios de demostración nunca se mezclan con datos reales.

## 2. Beneficio y ROI

```text
coste       = precio de compra + envío de entrada + impuestos + otros
comisiones  = venta × comisión % (redondeo al céntimo) + comisión fija
beneficio   = venta − comisiones − envío de salida − otros − coste
ROI         = beneficio / coste
```

La comisión y el envío de salida son obligatorios: la aplicación no los supone.

## 3. Puntuación (0-100)

| Componente   | Máximo | Se alcanza con                                          |
|--------------|-------:|---------------------------------------------------------|
| Rentabilidad |     40 | ROI del 50 % o más (proporcional por debajo)            |
| Beneficio    |     25 | 50 EUR o más por unidad (proporcional por debajo)       |
| Liquidez     |     20 | 10 ventas completadas o más en 90 días                  |
| Actualidad   |     15 | Último dato de hace 7 días o menos; llega a 0 a los 90  |

Sin beneficio estimado, la puntuación es 0.

## 4. Confianza y estado

| Confianza | Condiciones                                                                    |
|-----------|--------------------------------------------------------------------------------|
| Alta      | ≥ 10 ventas, la última de ≤ 14 días y (máximo − mínimo) ≤ 30 % de la mediana   |
| Media     | ≥ 3 ventas y la última de ≤ 30 días                                            |
| Baja      | El resto                                                                       |

Una oportunidad nace como `review` con 60 puntos o más y confianza media o alta;
si no, como `watch`. Al recalcular una variante, su oportunidad abierta anterior
pasa a `expired` y se conserva.

## 5. Reproducibilidad

Cada oportunidad guarda la versión de la fórmula y, en `calculation_inputs`, todos
los datos de entrada, incluidas las observaciones usadas. `evaluate_inputs`
repite el cálculo solo con esos datos.
