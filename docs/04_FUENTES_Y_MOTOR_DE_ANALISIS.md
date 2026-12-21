# 04 --- Fuentes de datos, rentabilidad y scoring

## 1. Objetivo

Crear un motor de análisis conservador. La aplicación debe detectar
posibles oportunidades sin confundir precios anunciados con ventas
reales ni presentar estimaciones como beneficios garantizados.

## 2. Orden de implementación de fuentes

1.  Entrada manual desde el dashboard.
2.  Importación CSV del usuario.
3.  Datos de demostración locales, claramente etiquetados.
4.  APIs oficiales o feeds cuya documentación y condiciones permitan el
    uso previsto.
5.  Otras integraciones solo después de verificar permisos, límites,
    costes y estabilidad.

No implementar scraping de una web por defecto. Antes de usar cualquier
fuente, documentar: - URL de documentación y condiciones. -
Autenticación requerida. - Datos permitidos. - Límites de consulta. -
Coste. - Atribución requerida. - Política de retención. - Comportamiento
ante errores.

Si no se puede verificar el permiso, dejar el conector desactivado y
ofrecer importación manual.

## 3. Modelo normalizado de observación

Todos los conectores devuelven un objeto normalizado: - identificador
interno de variante o datos suficientes para emparejarla; - fuente; -
fecha de observación UTC; - precio en unidades menores; - moneda; -
tipo: anuncio, venta completada, puja, oferta o retail; - condición; -
región; - tamaño de muestra si se conoce; - referencia de origen.

No inferir que un anuncio se ha vendido. No mezclar productos usados y
nuevos sin etiquetarlo.

## 4. Estimación del precio de venta

Prioridad: 1. Ventas completadas recientes y comparables. 2. Mediana de
ventas completadas dentro de una ventana temporal configurable. 3. Si no
existen ventas, usar anuncios activos solo como referencia secundaria y
reducir mucho la confianza. 4. Si hay pocos datos, marcar
`insufficient_data` y no recomendar compra.

Usar mediana para reducir sensibilidad a valores extremos. Mostrar
número de comparables, antigüedad y rango intercuartílico si hay datos
suficientes.

La ventana temporal debe configurarse; por ejemplo, 30 o 60 días, no
quedar codificada en varios módulos.

## 5. Fórmulas financieras

Todos los cálculos se realizan en céntimos enteros o Decimal.

**Coste total de adquisición por unidad:**

`coste_adquisicion = precio_compra + envio_entrada + impuestos_atribuidos + otros_costes_atribuidos`

**Ingreso neto estimado:**

`ingreso_neto = precio_venta_estimado - comision_plataforma - envio_salida - otros_costes_venta - reserva_devoluciones`

**Beneficio estimado:**

`beneficio_estimado = ingreso_neto - coste_adquisicion`

**ROI estimado:**

`ROI = beneficio_estimado / coste_adquisicion`

Si el coste de adquisición es cero o desconocido, no calcular ROI.

La comisión debe proceder de una tabla de tarifas configurada por
marketplace y región, o introducirse manualmente. Nunca asumir una
tarifa universal. Mostrar la fecha de verificación de la tarifa.

## 6. Escenarios

Calcular tres escenarios: - Conservador: precio de venta bajo dentro de
comparables, costes altos razonables. - Base: mediana de ventas
comparables. - Optimista: escenario favorable, claramente etiquetado y
no utilizado como caso principal.

El dashboard debe destacar el escenario conservador o base, nunca el
optimista.

## 7. Scoring explicable

Puntuación inicial de 0 a 100, configurable:

-   Margen neto estimado: 0--30.
-   Evidencia de demanda/ventas: 0--25.
-   Liquidez o velocidad de venta: 0--20.
-   Calidad y frescura de datos: 0--15.
-   Riesgo de volatilidad y costes: 0--10.

Cada subpuntuación debe tener una función pura y pruebas. Guardar
explicación legible: por ejemplo, "puntuación reducida porque solo hay
dos ventas comparables y los datos tienen 45 días".

No asignar puntos de demanda si no hay datos. No convertir ausencia de
información en una puntuación neutral favorable.

Las bandas iniciales (por ejemplo, vigilar, revisar, descartar) son
filtros operativos, no probabilidades de éxito.

## 8. Riesgos que deben reflejarse

-   Precio de venta incierto.
-   Comisión no verificada.
-   Pocas ventas comparables.
-   Observaciones antiguas.
-   Diferencias de talla o región.
-   Producto usado frente a nuevo.
-   Riesgo de devolución.
-   Tiempo de inmovilización del capital.
-   Disponibilidad real desconocida.
-   Cancelación del pedido.
-   Costes fiscales o de actividad no incluidos.

## 9. Pruebas del motor

Crear pruebas con casos: - venta por debajo del coste; - margen positivo
pequeño; - comisión superior a lo esperado; - ausencia de ventas
completadas; - una sola venta extrema; - observaciones antiguas; -
moneda distinta; - coste de envío desconocido; - datos contradictorios
entre fuentes.

El motor debe poder explicar por qué no recomienda una compra. "Datos
insuficientes" es un resultado válido.

## 10. Backtesting

Antes de usar dinero: 1. Guardar snapshots de datos en cada fecha. 2.
Simular decisiones con la información que habría existido entonces. 3.
Comparar estimación con ventas posteriores cuando estén disponibles. 4.
Medir error absoluto de precio, porcentaje de estimaciones optimistas y
margen estimado frente a realizado. 5. Evitar usar información futura al
simular una decisión pasada.

No declarar el sistema rentable basándose en unas pocas simulaciones.
