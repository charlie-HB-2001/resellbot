# Conectar Packet (respaldo)

[Packet](https://pckt.sh) reúne precios de StockX y de otras plataformas. Es del equipo de KicksDB, que ya
no admite cuentas nuevas. **No es oficial**: StockX no lo autoriza, y es Packet quien recoge los datos. Se
añadió como respaldo por decisión del usuario.

## Cuándo se usa

- Solo pregunta por las tallas sin un precio pedido de StockX o GOAT en los últimos 7 días.
- La «Referencia» de «Comparar» y las oportunidades lo dejan de lado en cuanto hay un dato propio de StockX o GOAT.
- Aparece como «StockX (Packet)», nunca mezclado con la fuente oficial.

## Qué trae

- El **precio pedido más bajo** por talla en **EE. UU.**, pasado de USD a EUR con el cambio del BCE. Es una
  estimación, y en Europa el precio será otro. Al fijar una región distinta en una oportunidad no cuenta.
- No trae ventas completadas.
- Tampoco trae GOAT: Packet tiene sus precios, pero su documentación técnica no dice si van en dólares o en
  centavos, y no se supone.

## Pasos

1. Crea una cuenta gratuita en [pckt.sh](https://pckt.sh) y copia tu clave de API.
2. Lee sus condiciones y comprueba que te permiten guardar sus datos.
3. Pon la clave en «Ajustes > Packet» y pulsa «Probar» (gasta una consulta). O a mano, en `.env`:

   ```
   PACKET_API_KEY=
   PACKET_TERMS_ACCEPTED=true
   ```

4. Si has editado `.env` a mano, reinicia el panel. El programador lo nota solo.

Se carga sola una vez al día, con 8 SKU como máximo; con más, las cargas se turnan. Sin productos con SKU no
llama a Packet ni gasta el turno del día. Aparte, «Producto > Comparar > Consultar» pregunta solo por ese
producto, las veces que quieras y sin esperar a la carga. Hay dos botones:

| Botón               | Qué trae                                            | Gasta                                   |
| ------------------- | --------------------------------------------------- | --------------------------------------- |
| «Consultar»         | El precio que Packet tiene guardado, de hasta 24 h  | 0,6 créditos                            |
| «Precio en directo» | El que hay ahora en StockX                          | 1 crédito; 2 la primera vez de cada SKU |

La primera vez en directo hay que buscar el producto; después se recuerda cuál es.

Si Packet pide ir más despacio (HTTP 429), se espera lo que diga o, si no lo dice, un minuto. Sin créditos
(HTTP 402) avisa y espera un día; si recargas antes, reactívala en «Fuentes y sistema».

La carga automática son hasta 248 consultas al mes. Su plan gratuito da 500 créditos al mes y cada consulta gasta 0,6: como mucho, unos 149, más
lo que consultes a mano. «Ajustes >
Packet» enseña la última carga, las consultas del mes y los créditos que serán. Es una estimación con lo
que se consulta desde este equipo; el dato exacto está en tu cuenta. No compartas la clave ni la pegues en
un chat.

## Pendiente de comprobar

Sigue la [especificación pública de su API](https://api.pckt.sh/openapi.json), leída el 25/12/2026, pero las
pruebas usan respuestas simuladas. Falta probarlo con una clave real, y con ella ver cómo responde Packet
cuando se acaban los créditos.
