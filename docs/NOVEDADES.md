# Novedades

La versión instalada se ve al final de «Fuentes y sistema».

## 0.23.1 (30/12/2026)

- «Fichas» avisa de que Nike y adidas prohíben comprar en sus tiendas online para revender, con enlace a sus
  condiciones.
- Las fichas cuentan 8 € de envío, la tarifa base que StockX estima desde España, en vez de 6 €. Lo máximo que
  pagar baja 2 € en todas las tallas, y dos pasan de «Muy justo» a «No compensa». Las fichas que ya guardaste
  no cambian.

## 0.23.0 (27/12/2026)

- Calculadora para tus seguidores: si la activas en «Ajustes > Avisos», cualquiera puede escribir `120 180` a tu
  bot de Telegram y saber cuánto queda en StockX, GOAT y Vinted. No ve nada tuyo ni se guarda lo que escribe.
  Está apagada hasta que la actives.
- Tú también puedes escribirle dos precios a tu bot.

## 0.22.0 (27/12/2026)

- «Vender»: página nueva. Escribe lo que te costó y lo que quieres ganar, y te dice cuánto pedir y de cuánto no
  bajar en cada sitio, también en mano. Si te hacen una oferta, te dice cuánto te quedaría.
- El anuncio, listo para copiar: título y descripción con la talla en EU, US y UK, el estado y el código. No se
  publica solo.
- Desde «Inventario», «Preparar el anuncio» lo abre con los datos de lo que tienes.

## 0.21.0 (27/12/2026)

- «Calculadora» responde sin configurar nada: ya trae las comisiones de StockX, GOAT y Vinted para quien vende
  desde España. En Sencillo eliges dónde la venderías. Tus tarifas mandan sobre estas.
- «Compartir esta cuenta»: un enlace que abre la calculadora con los números puestos. Sale en la app publicada,
  o en tu equipo si has puesto `DASHBOARD_URL`.
- En cada ficha de ejemplo, «Hacer la cuenta con mi precio» la lleva a la calculadora.
- Avisa si vendes tan barato que StockX cobraría su comisión mínima.

## 0.20.0 (26/12/2026)

- «Tarifas» trae las comisiones de StockX, GOAT y Vinted para quien vende desde España, leídas en su página
  oficial. Se añaden con un botón y desde ese momento la «Calculadora» compara dónde te quedaría más.
- En «Fichas > Ejemplos» eliges tu talla y cuánto quieres gastar, y ves solo la cuenta de esa talla.

## 0.19.0 (26/12/2026)

- Publica una ficha, y su resultado a los 30 días, en tu canal de Telegram con un botón. Pide confirmación y no
  publica dos veces lo mismo. El canal se pone en «Ajustes > Avisos»; tus avisos siguen llegando a tu chat.
- Si el precio se miró hace más de un día, no deja publicar la ficha: hay que volver a comprobarlo.

## 0.18.0 (26/12/2026)

- «Tus fichas» lleva el historial: a los 30 días te pide a cuánto se vende de verdad el par y dice si fue un
  acierto o un fallo. También sale en «Pendiente de ti» y en el resumen diario de Telegram.
- El resultado de cada ficha y el historial entero se copian listos para publicar, con los fallos y las que
  faltan por revisar.

## 0.17.0 (26/12/2026)

- «Fichas > Tus fichas»: escribe un par que hayas visto en una tienda y te dice cuánto quedaría, cuánto si se
  vende barato y lo máximo que pagar. Al guardarla sale el mensaje listo para copiar en tu canal de Telegram.
- Solo se guardan fichas en las que no pierdes dinero ni vendiendo barato. Pasadas 24 horas no se pueden
  borrar, para que tu historial enseñe también los fallos.

## 0.16.0 (26/12/2026)

- «Fichas»: página nueva con siete pares conocidos y la cuenta hecha por talla: cuánto quedaría, cuánto si se
  vende barato y lo máximo que pagar. Hay ejemplos que compensan y otros que no. Los precios son reales y
  enlazan su origen, pero no se actualizan ni avisan de ofertas de hoy.

## 0.15.0 (26/12/2026)

- «Comparar > Consultar» ya no tiene límite diario: puedes repetir un producto cuando quieras.
- «Precio en directo», al lado: el precio que hay ahora mismo en StockX, a través de Packet. Gasta 1 crédito, o
  2 la primera vez de cada SKU. «Ajustes > Packet» lo suma en la estimación del mes.

## 0.14.1 (26/12/2026)

- «Comparar > Consultar» pregunta solo por el producto que tienes abierto y ya no espera a la carga diaria.
  Antes, si Packet se conectaba sin productos guardados, quedaba bloqueado 24 horas sin haber preguntado nada.
- Si una plataforma no trae algún precio, «Comparar» dice por qué.
- Si Packet pide ir más despacio se espera un minuto, no un día, y se guarda lo que ya había respondido.

## 0.14.0 (25/12/2026)

- «Ajustes»: página nueva para poner las claves de Packet, GOAT, StockX y Telegram, elegir entre práctica y
  real, y cambiar los avisos y el presupuesto. Ya no hace falta abrir el archivo `.env` ni reiniciar.
  Cada conexión se puede probar, y Telegram busca tu chat solo.
- El permiso de StockX se da también desde «Ajustes», sin usar la consola.
- El panel avisa cuando hay una versión nueva. En Windows, «Ajustes > Versión > Actualizar» la instala sin
  preguntas, cierra el panel y lo vuelve a abrir. Para tener ese botón, ejecuta el instalador una última vez.
- El instalador de Windows está ahora en el repositorio, en `instalador/windows`.
- En modo Sencillo, Oportunidades, Inventario, Operaciones y Resumen enseñan tarjetas en lugar de tablas:
  en el móvil se leen enteros el nombre y la talla, y el detalle se abre justo debajo.
- «Añadir varios productos de una lista»: pega marca, nombre, SKU y tallas, uno por línea o copiado de una
  hoja de cálculo. Enseña qué se va a guardar antes de hacerlo y se salta lo que ya estaba.
- «Apuntar varias compras de una lista», en Operaciones: pega lo que ya tienes en casa, con lo que pagaste
  por cada cosa, y pasa entero a tu inventario. Pegar la misma lista otra vez no duplica nada.
- Al apuntar una compra puedes poner hasta cuándo la admite la tienda de vuelta. Una semana antes, si sigue sin
  vender, sale en «Pendiente de ti» y en el resumen diario de Telegram.
- «¿Qué talla compro?», en «Producto > Resumen»: escribe el precio de la tienda y te dice qué tallas dejan
  dinero, cuánto, y lo máximo que pagar por cada una. Si la compras, la apuntas desde ahí mismo.
- «Avísame de esta talla», en «Producto > Resumen»: pon a qué precio quieres comprarla o venderla y te
  avisa por Telegram y en «Resumen» cuando un precio guardado llega ahí. No vuelve a avisar si no mejora.
  Para lo que ya tienes en stock, también se pone desde «Inventario».
- Al registrar una venta «Completada» puedes marcar «Ya la he cobrado»: si vendes en mano, un paso menos.
- «Inventario» dice a cuánto se vende ahora cada cosa que tienes y cuánto suma todo, con las ventas guardadas.
- En las listas largas del modo Sencillo hay un buscador por nombre, talla o SKU.
- «Ajustes > Copias de seguridad»: haz una copia, descárgala o restaura otra sin parar nada. Antes de
  restaurar se guarda lo que hay, y si la copia no vale no cambia nada.
- En «Ajustes > Copias de seguridad» puedes elegir otra carpeta, como una de OneDrive, donde dejar también
  cada copia: si se estropea el disco, no pierdes tus datos.
- «Ajustes > Packet» dice cuándo fue la última carga, cuántas consultas llevas este mes y cuántos créditos
  son, más o menos.
- Escríbele a tu bot un SKU o un nombre, por ejemplo `DD1391-100 42`: te dice a cuánto se vende, a cuánto la
  piden y cuánto pagar como mucho. Con el precio de la tienda al final, `DD1391-100 120€`, te dice
  cuánto dejaría cada talla. `/watches` enseña los precios que vigilas.
- Quitar StockX en «Ajustes» borra también su permiso, y al poner una clave nueva la fuente se reactiva sola.
- En la app publicada, «Ajustes» no deja guardar nada: la puede abrir cualquiera.

## 0.13.0 (25/12/2026)

- Tus dibujos en el panel: una zapatilla junto al nombre ResellBot y otra de fondo en la cabecera de cada
  página, ampliada y con transparencia.

## 0.12.0 (25/12/2026)

- Añadir un producto y su talla en un solo formulario. Basta con escribir `42`: se entiende como EU, y al
  lado puedes elegir US o UK.
- En modo Sencillo, cada página te recuerda el paso que toca, con un botón que abre su formulario. Hay dos
  pasos nuevos: marcar la compra como recibida y anotar el cobro.
- «La he comprado: apuntarla»: desde una oportunidad, abre la compra con el precio y los gastos ya escritos.
- En el móvil y en modo Sencillo, la cabecera ocupa menos y el aviso de simulación completo sale solo en
  «Resumen». Los datos ficticios se ofrecen solo mientras no hayas añadido ningún producto.
- Los precios de StockX y Packet se borran a los 7 días también si la fuente está suspendida, y con muchas
  tallas todas tienen su turno aunque el equipo se encienda una vez al día.
- Al registrar una venta, la comisión se puede escribir en porcentaje: `10 %`.
- La talla que estabas mirando sale elegida en los demás formularios.

## 0.11.0 (25/12/2026)

- Nueva estética: panel oscuro con verde, dibujo de puntos en la cabecera, logotipo propio, iconos en el
  menú y etiquetas en letra de máquina. El panel ya no cambia a claro con el navegador.
- En el modo Sencillo, el detalle de una oportunidad empieza por el precio máximo, en grande.
- «A cuánto se ha vendido»: un gráfico de puntos con las ventas usadas. En verde, los precios a los que no
  perderías dinero; en azul, los que no cubren tus costes.

## 0.10.0 (25/12/2026)

- Dos modos, con el botón «Sencillo | Pro» de arriba. Sencillo enseña lo esencial en lenguaje claro; Pro
  es el panel completo de siempre. Los datos y los cálculos son los mismos. La primera vez se abre en
  Sencillo y después recuerda el último que elegiste.
- «Tu siguiente paso»: en modo Sencillo, «Resumen» dice qué toca hacer hasta tu primera venta cobrada.
- «Cómo funciona»: una guía con los primeros pasos, cada página, un ejemplo con números, las palabras
  raras y las dudas más comunes. El botón «Ayuda» explica la página en la que estás.

## 0.9.1 (25/12/2026)

- El respaldo de precios pasa de KicksDB, que ya no admite cuentas nuevas, a su sucesor,
  [Packet](PACKET.md). De momento trae solo StockX, sin GOAT. Está apagado hasta que pongas tu clave.

## 0.9.0 (25/12/2026)

- Convertidor de tallas EU, US y UK en «Calculadora», con las guías de Nike, adidas y New Balance.
- «Comparar» junta en una fila la misma talla escrita en EU y en US, y GOAT ya admite tallas EU de esas
  marcas.
- KicksDB, respaldo automático de precios pedidos cuando faltan los de StockX y GOAT. Está
  apagado hasta que pongas tu clave.
- «Comparar» da un precio de referencia: mandan StockX y GOAT, y el resto solo cuenta si falta su dato.

## 0.8.0 (25/12/2026)

- «Producto > Comparar»: cada talla con su precio en cada plataforma, en la misma pantalla. Dice dónde se
  vende más caro o dónde está más barato, y puede restar la comisión de cada plataforma.

## 0.7.0 (25/12/2026)

- Conector de GOAT: ventas completadas recientes de tus productos, convertidas a EUR. Está apagado
  hasta que pongas el token que te dé alias ([cómo](GOAT.md)).
- Al consultar una fuente, lo que ya estaba guardado se cuenta aparte y no como rechazado.

## 0.6.0 (24/12/2026)

**Decidir**

- «Calculadora»: si una compra sale a cuenta, sin dar de alta el producto. Pensada para la tienda.
- Cuánto pagar como máximo por cada oportunidad, y a cuánto vender como mínimo lo que tienes en stock.
- Retirar una tarifa que ya no uses o escribiste mal.
- «Dónde te quedaría más»: la misma operación con la comisión de cada marketplace.
- Lo que el motor había descartado se vuelve a mirar cuando cambian los precios.

**Anotar precios**

- Pegar varios precios de una vez, con su fecha.
- CSV compatibles con Excel en español: punto y coma, coma decimal, fechas `31/12/2026` y su
  codificación y el símbolo `€`.
- Descartar un precio mal anotado, sin borrarlo, y corregir productos y variantes.

**Seguir lo comprado y vendido**

- «Pendiente de ti»: pedidos sin novedades, ventas sin cobrar y stock de más de 90 días.
- Resultados por meses y por marca, producto o marketplace.
- Los filtros y el detalle abierto se conservan al cambiar de página.
- Editar lanzamientos.

**Telegram**

- `/inventory` da el precio mínimo para no perder, y `/months`, el beneficio de los últimos meses.
- En modo real, los datos ficticios no cuentan como oportunidades.

**Seguridad de los datos**

- Copia diaria verificada de la base de datos.

**Arreglos**

- El panel fallaba después de una actualización, hasta reiniciarlo.
- No se reconocían al importar los nombres con Ñ o tildes en mayúscula.
