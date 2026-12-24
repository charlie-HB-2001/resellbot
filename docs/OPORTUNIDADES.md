# Motor de análisis (fórmula `v2`)

Implementa [04_FUENTES_Y_MOTOR_DE_ANALISIS.md](04_FUENTES_Y_MOTOR_DE_ANALISIS.md) en
`app/domain/` (`pricing`, `profitability`, `scoring`, `analysis` y `backtesting`). Todo
se calcula en céntimos enteros. El resultado es una **estimación por unidad**, nunca un
beneficio realizado ni garantizado.

El documento 04 fija los máximos de cada subpuntuación. Los umbrales de esta página son
una propuesta inicial y se pueden cambiar (ver [Configuración](#8-configuración)).

## 1. Qué datos son comparables

Solo cuentan precios de la misma variante, en EUR y de la misma condición (nuevo o usado).
Si indicas una región, se descartan los datos de otra región conocida. Los datos con región
desconocida se usan, pero restan calidad y generan un aviso. Pujas y precios oficiales no
intervienen. Los datos de demostración nunca se mezclan con los reales.

Cada observación cuenta como **un** comparable aunque declare un tamaño de muestra.

## 2. Precio de venta estimado

1. **Mediana de las ventas completadas de los últimos 30 días**, si hay al menos 3.
2. Si no, **mediana de todas las ventas de los últimos 60 días**.
3. Sin ventas, el **anuncio más barato** de los últimos 30 días, solo como referencia: el
   resultado es siempre `insufficient_data`.
4. Sin nada, no hay precio.

Se muestran el número de comparables, la antigüedad del último y, con 4 ventas o más, el
rango intercuartílico.

## 3. Costes, beneficio y ROI

```text
coste    = precio de compra + envío de entrada + impuestos + otros
ingreso  = venta − comisión − envío de salida − otros − reserva por devoluciones
beneficio = ingreso − coste
ROI      = beneficio / coste
```

- Un coste desconocido **no se supone 0**: el resultado es `insufficient_data`.
- Con coste 0 no se calcula el ROI.
- La comisión sale de una tarifa guardada (marketplace y región) o se escribe a mano.
  ResellBot no incluye ninguna. Se muestra la fecha de verificación de la tarifa; sin fecha,
  o con más de 180 días, cuenta como no verificada.
- La reserva por devoluciones es el 3 % del precio de venta.

### Precio máximo de compra

`máximo = ingreso / (1 + ROI deseado) − envío de entrada − impuestos − otros`

El detalle de cada oportunidad lo calcula para no perder dinero (ROI 0) y para el ROI que elijas, en
los escenarios conservador y base. Se redondea hacia abajo y no depende del precio de compra: puedes
dejarlo vacío para saber hasta cuánto pagar. Solo aparece si hay ventas completadas. La alerta de
Telegram incluye el máximo para no perder en el escenario conservador.

### Precio mínimo de venta

En el detalle de un lote, es el importe más bajo que cubre su coste real, el ROI deseado, el envío, la
comisión de cada tarifa y la reserva por devoluciones. Las tarifas salen ordenadas por ese importe.

## 4. Escenarios

| Escenario   | Precio de venta                        | Costes de venta            |
|-------------|----------------------------------------|----------------------------|
| Conservador | Primer cuartil (mínimo si hay menos de 4 ventas) | Un 10 % más altos |
| Base        | Mediana                                | Los indicados              |
| Optimista   | Tercer cuartil (máximo si hay menos de 4) | Los indicados           |

Las cifras principales son las del escenario base. El optimista solo aparece como nota.

## 5. Puntuación (0-100)

| Subpuntuación      | Máximo | Cómo se obtiene                                                       |
|--------------------|-------:|-----------------------------------------------------------------------|
| Margen neto        |     30 | Proporcional; máximo con un beneficio del 25 % del precio de venta    |
| Demanda            |     25 | Proporcional; máximo con 10 ventas en 60 días                         |
| Liquidez           |     20 | Proporcional; máximo con 8 ventas en 30 días                          |
| Calidad y frescura |     15 | 10 por frescura (máximo hasta 7 días, 0 a los 60) y 5 por región conocida, que se pierden si las fuentes se contradicen |
| Riesgo             |     10 | 6 por precios estables (rango intercuartílico del 10 % al 40 % de la mediana) y 4 por comisión verificada |

La falta de datos da 0 puntos, nunca una puntuación intermedia. Sin beneficio estimado, la
puntuación total es 0. Si no se puede calcular el beneficio, no hay puntuación.

## 6. Confianza y resultado

| Confianza | Condiciones                                                                  |
|-----------|------------------------------------------------------------------------------|
| Alta      | ≥ 10 ventas, la última de ≤ 14 días y rango intercuartílico ≤ 20 %           |
| Media     | ≥ 3 ventas y la última de ≤ 30 días                                          |
| Baja      | El resto, y siempre que dos fuentes difieran más de un 25 %                  |

| Resultado (`recommendation`) | Cuándo                                                   | Estado inicial |
|------------------------------|----------------------------------------------------------|----------------|
| `insufficient_data`          | Menos de 3 ventas, solo anuncios o algún coste desconocido | `watch`      |
| `discard`                    | El escenario base no deja beneficio, o menos de 35 puntos | `dismissed`   |
| `watch`                      | El conservador no deja beneficio, confianza baja o menos de 60 puntos | `watch` |
| `review`                     | Todo lo demás                                            | `review`       |

Con dos o más tarifas guardadas, el detalle compara en «Costes» lo que quedaría en cada marketplace.
Solo cambia la comisión: supone el mismo precio de venta y el mismo envío en todos.

Son filtros para ordenar el trabajo, no probabilidades de éxito. Cada resultado guarda los
motivos por los que no se recomienda y la lista de riesgos.

## 7. Reproducibilidad

Cada oportunidad guarda la versión de la fórmula, la configuración y todas las
observaciones del último año (`calculation_inputs`). `evaluate_inputs` repite el cálculo
solo con eso. Los cálculos `v1` se conservan tal como se guardaron, pero no se recalculan.

Si cambias una regla del código, cambia también `CALCULATION_VERSION`.

## 8. Configuración

Todos los parámetros están en `app/domain/analysis_config.py` y se cambian en `.env` con el
prefijo `ANALYSIS__`. Un nombre desconocido o un valor incoherente detiene el arranque.

```bash
ANALYSIS__SALES_WINDOW_DAYS=30
ANALYSIS__RECENT_WINDOW_DAYS=15
ANALYSIS__RETURN_RESERVE_BASIS_POINTS=500   # 5 %
```

Las cinco subpuntuaciones (`*_POINTS`) deben sumar 100.

## 9. Backtesting

En la pestaña «Backtesting» o con `POST /opportunities/backtest`. Para cada fecha elegida:

1. Se repite el análisis solo con observaciones anteriores a esa fecha.
2. Se compara la estimación con la mediana de las ventas de los días siguientes (30 por
   defecto). Si ese plazo aún no ha terminado, queda pendiente y no se mide.

Se obtiene el error absoluto medio, el porcentaje de estimaciones optimistas (por encima del
precio posterior) y el beneficio estimado frente al que habría dejado el precio posterior.
Las decisiones con datos insuficientes se cuentan aparte.

Las observaciones solo se añaden y guardan dos fechas: `observed_at` (cuándo existía el
precio) y `recorded_at` (cuándo entró en tu base). Juntas hacen de snapshot de cada día. Por
defecto se usa la primera, para poder probar con un histórico importado. La opción «solo
datos que ya estaban guardados» usa también la segunda y es la prueba más estricta; las
filas anteriores a este campo no la tienen y quedan fuera.

**Límites:** las fechas cercanas comparten datos, los costes y tarifas actuales se aplican a
todas las fechas y con menos de 30 decisiones comparadas se avisa de que la muestra es
insuficiente. Un buen resultado no demuestra que el sistema sea rentable.
