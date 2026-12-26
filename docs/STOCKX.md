# Conectar StockX

ResellBot lee precios de StockX con su **API oficial**. No compra, no publica anuncios ni toca tus
pedidos: solo consulta el catálogo.

## Qué trae y qué no

- Por cada talla registrada con SKU: el precio pedido más bajo y la puja más alta, en EUR.
- **No trae ventas completadas**: la API no las ofrece. Un precio pedido no es una venta, así que
  una oportunidad basada solo en StockX tendrá poca confianza. Añade ventas reales con el
  formulario o el CSV para que el análisis pueda recomendar.
- No crea productos. Registra antes el producto, su SKU y su talla.

## Pasos

1. Pide acceso en [developer.stockx.com](https://developer.stockx.com). StockX decide si lo aprueba.
2. Lee sus [condiciones](https://developer.stockx.com/portal/license-agreement) y resuelve la duda
   de abajo antes de poner `STOCKX_TERMS_ACCEPTED=true`.
3. Crea una aplicación con una dirección de retorno y copia sus datos en «Ajustes > StockX».
   O a mano, en `.env`:

   ```
   STOCKX_API_KEY=
   STOCKX_CLIENT_ID=
   STOCKX_CLIENT_SECRET=
   STOCKX_REDIRECT_URI=la misma dirección de retorno
   STOCKX_TERMS_ACCEPTED=true
   ```

4. En «Ajustes > StockX» pulsa «Entrar en StockX» y sigue los tres pasos. O, a mano, ejecuta
   `python scripts/connect_stockx.py`, inicia sesión en el enlace y pega la dirección a la
   que te lleva.
5. Si has editado `.env` a mano, reinicia el panel. El programador lo nota solo.

Desde entonces se consulta sola como mucho cada 6 horas, 20 SKU por carga; a mano, cuando quieras. Con más SKU, las cargas se
turnan. En «Producto» hay un botón para cargar a mano.

## Condiciones de StockX

Leídas el 24/12/2026. Permiten integrar los datos en tus aplicaciones o bases de datos, solo para uso
interno. Lo que importa aquí:

- **Uso comercial**: «Any attempt by you to use the Licensed Materials for commercial use shall be
  considered a material breach». Usar los precios para decidir qué revender puede contar como
  comercial. **Pregúntalo por escrito** a developersupport@stockx.com.
- **No archivar ni revender** los datos (§1.6), ni agregarlos o indexarlos (§1.5). Por eso
  ResellBot solo guarda el último precio de StockX y lo borra a los 7 días si no llega otro. Los
  cálculos ya hechos conservan los precios con los que se hicieron.
- **Son confidenciales** (§5.1): no los muestres en un panel público.
- Si dejas de usar la API, debes borrar todos sus datos (§3).

## Si algo falla

- **StockX rechaza la autorización**: el permiso caducó o se retiró. Repite el paso 4.
- **Talla ambigua**: una talla US puede ser de hombre o de mujer. Usa `US 9 M`, `US 9 W` o la EU.
- **No tiene ese SKU**: se exige el mismo SKU que publica StockX; nunca se usa el más parecido.

El permiso de renovación se guarda en `data/stockx_token.json`, fuera del repositorio. No lo
compartas. En Streamlit Community Cloud ese archivo se borra al reiniciar: conecta StockX en tu
equipo.

## Pendiente de comprobar

El acceso, los límites y los importes siguen la documentación oficial, pero las pruebas usan respuestas
simuladas. Falta contrastarlo con una cuenta aprobada, sobre todo el formato de las tallas.
