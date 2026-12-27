# Automatización, Telegram y capital

Cómo funciona y se configura lo descrito en
[05_AUTOMATIZACION_TELEGRAM_Y_DASHBOARD.md](05_AUTOMATIZACION_TELEGRAM_Y_DASHBOARD.md).
Ninguna tarea ni comando compra, vende o hace pedidos.

## 1. Programador

```bash
python scripts/run_worker.py     # Ctrl+C para detenerlo
```

Es un único proceso: ejecuta las tareas y atiende los comandos de Telegram. Un segundo
programador sobre la misma base de datos se niega a arrancar. El panel y la API funcionan
sin él; desde «Fuentes y sistema» puedes ejecutar cada tarea a mano.

| Clave                  | Qué hace                                             | Cada    | Crítica |
|------------------------|------------------------------------------------------|---------|---------|
| `check_drops`          | Avisa de lanzamientos esperados o confirmados próximos | 60 min | No    |
| `refresh_observations` | Consulta los conectores reales                       | 60 min  | No      |
| `recalculate`          | Repite las oportunidades con datos de hoy            | 360 min | No      |
| `price_watches`        | Avisa cuando una talla llega al precio que vigilas   | 30 min  | No      |
| `send_alerts`          | Envía las alertas de oportunidades pendientes        | 10 min  | No      |
| `stale_orders`         | Avisa de pedidos sin novedades                       | 720 min | Sí      |
| `backup`               | Copia la base de datos en este equipo                | 24 h    | Sí      |
| `daily_summary`        | Resumen diario                                       | 09:00   | No      |

- `refresh_observations` solo consulta las fuentes que hayas activado ([StockX](STOCKX.md) y
  [GOAT](GOAT.md)). Los datos de demostración nunca se cargan solos.
- **Tiempo máximo:** 2 minutos, o 10 al consultar las fuentes de precios. Al agotarse
  se pide a la tarea que pare y no se permite otra ejecución hasta que lo haga.
- **Reintentos:** si falla, a los 1, 5 y 15 minutos; después, a su hora normal. Un error de
  permiso no se reintenta antes de su hora.
- **Pausa:** la general detiene las tareas no críticas. `stale_orders` sigue porque afecta a
  dinero ya gastado, y `backup` porque protege tus datos; se pueden pausar aparte en el panel.
- **Copias:** `backup` guarda una copia verificada al día en `backups/diarias`, junto a la base de
  datos (por defecto, `data/backups/diarias`), y conserva las últimas `BACKUP_KEEP`. Si el equipo
  estaba apagado, la hace al arrancar. No incluye los precios de fuentes que prohíben archivarlos.
  Con `BACKUP_FOLDER` (o en «Ajustes > Copias de seguridad») deja cada copia también en otra carpeta.
  En Windows el programador no puede escribir en las carpetas de tu usuario: la lleva el panel al abrirlo.
  Si no la eliges, descarga una de vez en cuando y guárdala en otro sitio.
- **Recalcular** solo guarda un cálculo nuevo si cambia el resultado. También repite el último
  cálculo de una variante si lo descartó el motor, y la oportunidad vuelve a abrirse si ya no sale
  «Descartar». Las que descartaste tú se quedan como están.
- Se conserva el registro de ejecuciones de los últimos 30 días.

### Frecuencia de las fuentes

`CONNECTOR_INTERVALS_MINUTES` puede alargar el intervalo de un conector, nunca acortarlo por
debajo del que declara su ficha. Una consulta fallida también cuenta.

## 2. Repeticiones

| Acción          | Qué impide duplicarla                                                        |
|-----------------|------------------------------------------------------------------------------|
| Observación     | Huella de fuente, referencia, variante, fecha, tipo, condición, región y precio |
| Compra y venta  | Clave de la acción (`idempotency_key`) y referencia del pedido o de la venta |
| Aviso           | Clave única, reservada en la base antes de enviarlo                          |

El precio forma parte de la huella porque dos ventas distintas pueden compartir enlace y día.

Una oportunidad vuelve a avisar solo si pasan 24 horas **y** cambia su resultado. Un aviso
fallido se intenta 5 veces como máximo. Si Telegram recibe un mensaje pero se corta la
conexión antes de confirmarlo, ese aviso puede llegar dos veces.

## 3. Telegram

Lo más fácil es «Ajustes > Telegram»: pega el token y pulsa «Buscar mi chat». A mano:

1. Habla con [@BotFather](https://t.me/BotFather), usa `/newbot` y copia el token.
2. Escribe cualquier mensaje a tu bot.
3. Averigua tu chat ID: abre `https://api.telegram.org/bot<TOKEN>/getUpdates` en tu
   navegador y copia el número de `"chat":{"id":...}`. Hazlo con el programador detenido y no
   compartas esa dirección: contiene el token.
4. Pon `TELEGRAM_BOT_TOKEN` y `TELEGRAM_CHAT_ID` en `.env` y arranca el programador.

Escribe un SKU o un nombre, con la talla si quieres (`DD1391-100 42`): responde con lo que se vende y
lo que piden, y cuánto pagar como mucho para no perder. Con el precio de la tienda al final
(`DD1391-100 120€`), dice qué dejaría cada talla, sin contar envíos. Solo mira los precios guardados.

Comandos: `/start`, `/help`, `/watches` (precios que vigilas), `/opportunities`, `/drops`, `/inventory`, `/capital`, `/profit`,
`/months`, `/pause` y `/resume`.

`/inventory` añade los días desde la compra y el precio mínimo para no perder en el marketplace más
barato de tus tarifas, sin contar el envío. `/months` da el beneficio de los últimos seis meses. En modo
real, `/opportunities` y el resumen diario no cuentan las oportunidades con datos ficticios.

Solo responden a los chats de `TELEGRAM_ALLOWED_CHAT_IDS` (si está vacío, el de
`TELEGRAM_CHAT_ID`). En un grupo, la persona que escribe también debe estar en la lista. A los
desconocidos no se les contesta, salvo con la calculadora abierta.

Con dos precios (`120 180`), o tres si pagas el envío (`120 180 6`), dice cuánto quedaría en StockX, GOAT y Vinted.

### Calculadora para tus seguidores

Con `TELEGRAM_PUBLIC_CALCULATOR=true`, o en «Ajustes > Avisos», cualquiera que escriba al bot en privado puede
hacer esa cuenta. Está apagada por defecto.

- El código que la atiende no recibe la base de datos: no puede enseñar compras, precios ni tarifas tuyas. Los
  demás comandos siguen siendo solo para los chats autorizados.
- No se guarda ni se registra lo que escriben ni quiénes son. `/privacidad` lo explica.
- Contesta hasta 6 mensajes por minuto a cada persona y 40 en total. Los que se pasan se ignoran. El límite no
  afecta a tus comandos.
- Funciona mientras el programador esté en marcha.

Los botones solo abren páginas: la ficha del producto, si defines `DASHBOARD_URL` con una
dirección pública, y la tienda oficial. Telegram no admite direcciones locales como
`127.0.0.1`, así que en ese caso se omite el botón.

Si Telegram rechaza el token o el chat (o has bloqueado al bot), ResellBot deja de llamarlo y lo
muestra en «Fuentes y sistema». Los avisos pendientes no se pierden. Corrige la causa y pulsa
«Volver a usar Telegram», o reinicia el programador.

## 4. Capital y límites

`capital disponible = presupuesto total - capital comprometido - reserva`

**Comprometido**, a precio de coste: pedidos en camino, unidades en stock y unidades vendidas
pero no cobradas. Una compra planeada no cuenta.

| Variable                          | Si se supera |
|-----------------------------------|--------------|
| `CAPITAL__TOTAL_BUDGET_MINOR`     | Bloquea      |
| `CAPITAL__RESERVE_MINOR`          | Bloquea      |
| `CAPITAL__MAX_PER_OPERATION_MINOR`| Bloquea      |
| `CAPITAL__MAX_COMMITTED_MINOR`    | Bloquea      |
| `CAPITAL__MAX_UNITS_PER_PRODUCT`  | Bloquea      |
| `CAPITAL__MIN_PROFIT_MINOR`       | Avisa        |
| `CAPITAL__MIN_CONFIDENCE`         | Avisa (`low`, `medium` o `high`) |

Los importes van en céntimos: `100000` son 1000 €.

**Por defecto** se aplica el reparto del [plan](06_PLAN_DE_IMPLEMENTACION_Y_PRUEBAS.md): presupuesto
de 500 € y reserva de 200 € (80 de desarrollo, 70 de reserva y 50 sin comprometer). Quedan 300 €
para compras. Si defines el presupuesto o la reserva, se usan solo tus valores. Con
`CAPITAL__TOTAL_BUDGET_MINOR=` vacío no hay límite. Los demás límites no se aplican si no los
defines.

- **Bloquea** significa que la compra no se registra salvo que marques «Registrar aunque
  supere un límite de capital»; queda anotado en su historial. Así puedes registrar una compra
  que ya has hecho.
- El máximo de unidades suma todas las tallas del producto, en stock y en camino.
- El presupuesto no cambia con tus ganancias o pérdidas: ajústalo tú.
- Las compras en otra moneda no cuentan, porque no hay tipos de cambio; el panel lo indica.
- Si el disponible sale negativo se muestra como error de integridad.
- Lo simulado y lo real se calculan por separado con los mismos límites.

## 5. Correcciones

En «Operaciones > Corregir» puedes cambiar importes, fechas y referencias, incluso de una venta
ya cobrada. Se guarda el valor anterior, el nuevo y el motivo. Corregir el coste de una compra
recibida cambia el coste de sus unidades y el beneficio de sus ventas. La cantidad solo se
corrige antes de recibirla.

## 6. Decisiones simuladas

En modo simulación, «Compraría» y «No compraría» anotan qué habrías hecho con una oportunidad.
Pasados 30 días se comparan con la mediana de las ventas completadas de ese periodo, con los
mismos costes. El resultado está en «Backtesting».

## 7. Logs

Una línea JSON por evento: `time` (UTC), `level`, `module`, `message` y, cuando procede,
`task_id`, `source`, `duration_ms`, `result`, `error` y `error_kind`. Antes de escribirse se ocultan tokens,
claves, correos, parámetros de URL y números largos. Es una red de seguridad: no escribas datos
personales en notas ni referencias.

## 8. Variables

| Variable                      | Por defecto | Descripción                                        |
|-------------------------------|-------------|----------------------------------------------------|
| `TELEGRAM_ALLOWED_CHAT_IDS`   | vacío       | Chats autorizados, separados por comas             |
| `ALERT_MAX_PER_HOUR`          | `10`        | Máximo de avisos por hora                          |
| `DASHBOARD_URL`               | vacío       | Dirección pública del panel                        |
| `DROP_NOTICE_HOURS`           | `24`        | Antelación del aviso de lanzamientos               |
| `STALE_ORDER_DAYS`            | `10`        | Días sin cambios para avisar de un pedido          |
| `DASHBOARD_PASSWORD`          | vacío       | Contraseña del panel: [SEGURIDAD.md](SEGURIDAD.md) |
| `DAILY_SUMMARY_TIME`          | `09:00`     | Hora local del resumen                             |
| `BACKUP_KEEP`                 | `14`        | Copias diarias que se conservan                    |
| `TASK_INTERVALS_MINUTES`      | `{}`        | JSON, p. ej. `{"send_alerts": 5}`                  |
| `CONNECTOR_INTERVALS_MINUTES` | `{}`        | JSON, p. ej. `{"stockx": 720}`                     |
