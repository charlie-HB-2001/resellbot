# Conectar GOAT (alias)

alias es la plataforma de GOAT para vendedores. ResellBot lee con su **API oficial** las ventas ya
hechas en GOAT. No publica anuncios ni toca tus pedidos.

## Qué trae

- Por cada talla registrada con SKU: hasta 20 **ventas completadas** recientes por carga, de artículos
  nuevos con la caja en buen estado. Se van acumulando y no se repiten.
- Son ventas de todo el mundo, así que se guardan sin región y el análisis lo avisa.
- alias da los precios en **USD**. Se pasan a EUR con el último cambio que el
  [Banco Central Europeo](https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/html/index.en.html)
  publicó antes del día de la venta. Es una **estimación**: al cobrar, tu cambio será otro. El importe
  en USD y el cambio usado quedan en «Referencia».
- No trae los precios pedidos: la API no dice en qué moneda los da.

## Tallas

alias suele usar tallas US. Una variante en EU o UK se convierte con la guía de su marca (Nike, Jordan,
adidas, Yeezy y New Balance) y el género que da alias. En otras marcas, y en tallas infantiles, no se
inventa la equivalencia: la variante se rechaza con su motivo. Pon entonces la talla US de la etiqueta:
`US 8.5 M` de hombre, `US 10 W` de mujer.

## Pasos

1. Pide el token al equipo de alias con su
   [formulario](https://supportalias.zendesk.com/hc/en-us/requests/new). Pregunta si puedes usar los
   precios para decidir qué revender y si puedes guardarlos: sus
   [condiciones](https://www.alias.org/terms) hablan de uso personal y no comercial.
2. Si te dicen que sí a las dos cosas, ponlo en «Ajustes > GOAT» y pulsa «Probar». O a mano, en `.env`:

   ```
   GOAT_API_TOKEN=
   GOAT_TERMS_ACCEPTED=true
   ```

3. Si has editado `.env` a mano, reinicia el panel. El programador lo nota solo.

Se consulta sola como mucho cada 6 horas, 25 tallas por carga; a mano, cuando quieras. Con más, las cargas se turnan. En «Producto»
hay un botón para cargar a mano. No compartas el token ni lo pegues en un chat.

## Pendiente de comprobar

Sigue el OpenAPI 1.3.11 de alias, pero las pruebas usan respuestas simuladas. Falta probarlo con un
token real, sobre todo la búsqueda por SKU y las tallas de ropa.
