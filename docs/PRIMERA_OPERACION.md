# Primera operación real

La fase 8 del [plan](06_PLAN_DE_IMPLEMENTACION_Y_PRUEBAS.md). La haces tú: ResellBot no compra ni
vende. Usa el panel en tu equipo, no en Streamlit Community Cloud, que pierde los datos.

## Antes de gastar dinero

- [ ] Has leído que la tienda permite la reventa. Nike y adidas la prohíben en sus tiendas online.
- [ ] Tienes al menos 3 ventas completadas recientes del producto y la talla exactos, de una
      fuente que te permite usar esos datos. No cuentan los anuncios ni los datos DEMO.
- [ ] La tarifa del marketplace está guardada en «Tarifas» con la fecha en que la comprobaste.
- [ ] Has probado el producto en «Backtesting» y conoces el error medio de precio.
- [ ] Has anotado compras simuladas y revisado «Operaciones > Estimado y real».
- [ ] Has hecho una copia y la has restaurado en una base de prueba (ver README).

## La operación

1. Haz una copia: `python scripts/backup_db.py backup`.
2. En «Ajustes», pasa a modo real. Lo simulado queda aparte.
3. Calcula la oportunidad. Sigue solo si el resultado es «Revisar» y el escenario
   **conservador** deja beneficio. «Cuánto pagar como máximo por unidad» te da el tope: no lo
   superes en la tienda.
4. Comprueba en la tienda el precio final, la talla, el envío, los impuestos y las condiciones de
   devolución. Si algo cambia, vuelve a calcular.
5. Compra **una unidad** por el canal normal de la tienda.
6. Regístrala en «Operaciones > Compras». Si supera el capital disponible, se rechaza.
7. Al recibirla, cambia su estado a «Recibida».
8. Mira en «Inventario» el precio mínimo de venta antes de publicar el anuncio.
9. Al vender, anota el importe y los costes finales. Márcala como cobrada cuando tengas el dinero.
10. Mira «Operaciones > Estimado y real» y «Por meses». Una sola venta no demuestra nada: sirve para encontrar
   costes que faltaban.

## Cuándo parar

- El beneficio realizado queda por debajo del escenario conservador.
- Aparece un coste que no estaba en el cálculo.
- La tienda o el marketplace no permiten la reventa del producto.
