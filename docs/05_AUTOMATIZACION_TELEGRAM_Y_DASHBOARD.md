# 05 --- Automatización, Telegram y dashboard

## 1. Objetivo

Automatizar recopilación permitida, cálculos, alertas y seguimiento de
operaciones. La versión inicial no realiza compras automáticas ni
ejecuta acciones de checkout.

## 2. Scheduler

Usar APScheduler en un único proceso. Cada tarea debe: - tener
identificador estable; - registrar inicio, fin y resultado; - tener
timeout; - manejar reintentos limitados; - respetar límites de la
fuente; - evitar ejecuciones simultáneas duplicadas; - poder pausarse; -
guardar última ejecución y próximo intento.

Tareas sugeridas: - comprobar lanzamientos próximos; -
importar/actualizar observaciones; - recalcular oportunidades; - enviar
alertas pendientes; - detectar pedidos sin actualizar; - generar resumen
diario.

No consultar una fuente con más frecuencia de la permitida. La
frecuencia será configurable por conector.

## 3. Idempotencia

Una tarea repetida no debe: - crear la misma observación dos veces si es
el mismo evento; - enviar la misma alerta repetidamente; - registrar dos
compras por una única acción; - duplicar una venta.

Usar claves de idempotencia basadas en fuente, referencia externa,
variante y fecha o identificador de evento.

## 4. Telegram

Configurar un bot creado por el usuario mediante BotFather. Guardar
token y chat ID en variables de entorno. No imprimir el token en logs.

Funciones: - `/start`: instrucciones. - `/help`: comandos. -
`/opportunities`: oportunidades recientes. - `/drops`: lanzamientos
próximos. - `/inventory`: inventario. - `/capital`: capital comprometido
y disponible. - `/profit`: beneficios realizados y estimados
separados. - `/pause`: pausar tareas no críticas. - `/resume`: reanudar.

Proteger comandos sensibles con una lista de chat IDs autorizados. Para
una aplicación personal, no aceptar comandos de usuarios desconocidos.

Los botones o enlaces de Telegram deben abrir la ficha del producto o la
tienda oficial. No deben ejecutar compras.

Formato de alerta: - nombre, variante y talla; - precio retail
conocido; - estimación de venta y tipo de dato; - costes incluidos y
excluidos; - beneficio estimado; - score y confianza; - cantidad de
ventas comparables; - antigüedad de datos; - enlace de origen; - aviso
"estimación, no garantía".

Aplicar deduplicación y límite de alertas para evitar spam.

## 5. Dashboard Streamlit

Páginas mínimas:

### Resumen

-   oportunidades recientes;
-   próximos drops;
-   capital disponible;
-   capital comprometido;
-   inventario;
-   beneficio realizado;
-   beneficio estimado, en bloque separado.

### Oportunidades

Filtros por marca, categoría, talla, score, confianza, ROI y antigüedad
de datos. Mostrar fuentes y explicación del cálculo.

### Producto

Ficha, variantes, drops, histórico de precios, observaciones y enlaces
originales.

### Inventario

Unidades disponibles, coste base, fecha de compra, estado y antigüedad.

### Operaciones

Compras, ventas, devoluciones y costes. Permitir registrar manualmente
una operación y corregirla con historial.

### Fuentes y sistema

Estado de conectores, última ejecución, errores, tareas activas y modo
simulación.

## 6. Capital y límites

Configurar: - presupuesto total; - reserva intocable; - máximo por
operación; - máximo comprometido; - máximo de unidades por producto; -
umbral mínimo de beneficio; - umbral mínimo de confianza.

En versión 1.0 estos límites bloquean o advierten al registrar
operaciones; no activan compras automáticas.

Calcular:
`capital_disponible = presupuesto_total - capital_comprometido - reserva_intocable`

No contar como disponible el dinero de una venta hasta que esté
liquidado.

## 7. Modo simulación

Debe estar activado por defecto.

En modo simulación: - no se ejecutan compras; - no se envían órdenes a
tiendas; - se pueden crear operaciones ficticias claramente marcadas; -
se registran decisiones hipotéticas; - se puede medir rendimiento del
modelo.

Añadir una etiqueta visual persistente `SIMULACIÓN` para impedir
confusión con dinero real.

## 8. Observabilidad

Logs estructurados con: - fecha UTC; - nivel; - módulo; - identificador
de tarea; - fuente; - duración; - resultado; - error saneado.

No registrar tokens, datos de pago, direcciones personales ni
información sensible.

## 9. Pruebas

-   Telegram no autorizado rechaza comandos.
-   Un token ausente no impide iniciar el modo sin Telegram.
-   Una tarea duplicada no duplica alertas.
-   Pausar detiene las tareas configuradas.
-   Errores de fuente aparecen en dashboard.
-   El modo simulación no puede ejecutar acciones externas.
-   El capital disponible nunca resulta negativo sin mostrar un error de
    integridad.
