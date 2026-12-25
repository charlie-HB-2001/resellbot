# Conectar KicksDB (respaldo)

[KicksDB](https://kicks.dev) reúne precios de StockX y GOAT. **No es oficial**: ninguna de las dos lo
autoriza, y es KicksDB quien recoge los datos. Se añadió como respaldo por decisión del usuario.

## Cuándo se usa

- Solo pregunta por las tallas sin un precio pedido de StockX o GOAT en los últimos 7 días.
- La «Referencia» de «Comparar» y las oportunidades lo dejan de lado en cuanto hay un dato propio de StockX o GOAT.
- Aparece como «StockX (KicksDB)» y «GOAT (KicksDB)», nunca mezclado con las fuentes oficiales.

## Qué trae

- El **precio pedido más bajo** por talla en **EE. UU.**, pasado de USD a EUR con el cambio del BCE. Es una
  estimación, y en Europa el precio será otro. Al fijar una región distinta en una oportunidad no cuenta.
- No trae ventas completadas ni Flight Club: quedan fuera del plan gratuito.
- En GOAT no dice si el par es nuevo. Se guarda con condición «Desconocida»: en «Comparar» se ve al elegir
  esa condición, y las oportunidades no lo usan.
- En GOAT tampoco dice si la talla es de hombre o de mujer. Se deduce del nombre, y las infantiles se
  rechazan.

## Pasos

1. Crea una cuenta gratuita en [kicks.dev](https://kicks.dev) y copia tu clave de API.
2. Añade a `.env`:

   ```
   KICKSDB_API_KEY=
   ```

3. Reinicia el programador y el panel.

El plan gratuito da 1.000 consultas al mes. Por eso se carga una vez al día, con 8 SKU por plataforma; con
más, las cargas se turnan. Si el cupo se acaba, espera al mes siguiente. No compartas la clave ni la pegues
en un chat.

## Pendiente de comprobar

Sigue la documentación pública leída el 25/12/2026, pero las pruebas usan respuestas simuladas. Falta
probarlo con una clave real.
