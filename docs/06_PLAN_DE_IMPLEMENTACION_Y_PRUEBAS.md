# 06 --- Plan de implementación, validación y criterios de entrega

## 1. Forma de trabajo para Claude Code

Trabajar en fases pequeñas. No intentar generar toda la aplicación en
una sola respuesta.

Antes de cada fase: 1. Leer `01_VISION_Y_REGLAS.md` a
`06_PLAN_DE_IMPLEMENTACION_Y_PRUEBAS.md`. 2. Inspeccionar el repositorio
y las pruebas actuales. 3. Informar del plan y los archivos que se
modificarán. 4. Identificar decisiones pendientes. 5. No asumir que una
API existe o que permite el uso deseado.

Después de cada fase: 1. Ejecutar pruebas. 2. Ejecutar Ruff. 3. Revisar
cambios y secretos. 4. Actualizar README y documentación. 5. Informar de
lo completado, lo que falla y lo que queda pendiente.

No avanzar si las pruebas críticas fallan.

## 2. Fases y entregables

### Fase 0 --- Preparación

-   Verificar Python.
-   Crear entorno virtual.
-   Crear `pyproject.toml`.
-   Configurar Ruff y Pytest.
-   Crear `.gitignore` y `.env.example`.
-   Documentar instalación.

Aceptación: proyecto instalable desde cero.

### Fase 1 --- Dominio y persistencia

-   Implementar entidades y modelos.
-   Configurar SQLite y SQLAlchemy.
-   Crear inicialización de base de datos.
-   Implementar productos, variantes y drops.
-   Añadir pruebas de persistencia.

Aceptación: se pueden crear, consultar y actualizar productos sin
interfaz web.

### Fase 2 --- Motor financiero

-   Implementar dinero en céntimos.
-   Implementar costes e ingresos netos.
-   Implementar beneficio y ROI.
-   Implementar escenarios conservador/base/optimista.
-   Implementar scoring explicable.
-   Añadir pruebas de límites y errores.

Aceptación: cálculos reproducibles y sin uso de `float` para dinero.

### Fase 3 --- Importación y conectores

-   Implementar plantilla CSV.
-   Validar filas.
-   Crear interfaz base de conectores.
-   Crear conector demo con datos ficticios.
-   Documentar el proceso de verificación de permisos de fuentes reales.

Aceptación: importar datos y rastrear su procedencia. No se habilita un
conector real sin revisión de sus condiciones.

### Fase 4 --- Aplicación y API

-   Crear casos de uso.
-   Crear endpoints básicos.
-   Validar esquemas.
-   Añadir manejo de errores.
-   Añadir pruebas de integración.

Aceptación: los casos de uso se pueden ejecutar sin Streamlit.

### Fase 5 --- Scheduler y Telegram

-   Añadir tareas programadas.
-   Añadir deduplicación.
-   Añadir control de chat autorizado.
-   Añadir alertas.
-   Añadir pausa/reanudación.

Aceptación: alertas repetibles sin spam y errores visibles.

### Fase 6 --- Dashboard

-   Resumen.
-   Oportunidades.
-   Ficha de producto.
-   Inventario.
-   Operaciones.
-   Fuentes y estado del sistema.

Aceptación: todas las cifras proceden de servicios de aplicación, no de
fórmulas duplicadas en la interfaz.

### Fase 7 --- Simulación y validación

-   Activar simulación por defecto.
-   Crear datos de prueba etiquetados.
-   Ejecutar backtesting sin fuga de información futura.
-   Medir precisión de estimaciones.
-   Probar backup y restauración.

Aceptación: el usuario puede evaluar el sistema sin gastar dinero.

### Fase 8 --- Primera operación controlada

Solo tras validar fuentes, cálculos y procesos: - revisar manualmente
una oportunidad; - confirmar precio, talla, costes y condiciones; -
registrar una compra pequeña por el canal normal de la tienda; -
registrar recepción y posterior venta; - comparar beneficio estimado con
realizado.

No habilitar compras automáticas en esta fase.

## 3. Pruebas de aceptación globales

-   Instalación desde un entorno limpio.
-   Arranque sin credenciales opcionales.
-   Base de datos inicializable.
-   Importación CSV con informe de errores.
-   Cálculo financiero correcto.
-   No mezclar divisas.
-   Diferenciar anuncio y venta completada.
-   No mostrar datos ficticios como reales.
-   Alertas deduplicadas.
-   Control de acceso de Telegram.
-   Presupuesto y reserva aplicados.
-   Modo simulación visible y seguro.
-   Backup y restauración comprobados.
-   Logs sin secretos.

## 4. Gestión de errores

Clasificar errores: - configuración; - conexión; -
permiso/autorización; - límite de frecuencia; - datos inválidos; -
incompatibilidad de producto; - persistencia; - notificación.

No reintentar indefinidamente errores de permiso o autenticación.
Desactivar temporalmente una fuente que falla repetidamente y mostrar el
motivo.

## 5. Seguridad y privacidad

-   `.env` nunca se sube a Git.
-   No almacenar tarjetas ni credenciales de tiendas.
-   No guardar datos personales que no sean necesarios.
-   Restringir dashboard a localhost por defecto.
-   Si se despliega en VPS, añadir autenticación, HTTPS, firewall y
    copias de seguridad.
-   Mantener dependencias actualizadas.
-   No ejecutar comandos destructivos ni borrar datos sin confirmación.

## 6. Gestión de presupuesto

Límite inicial del proyecto: 500 EUR.

Objetivo orientativo: - hasta 80 EUR para desarrollo, datos e
infraestructura durante validación; - 300 EUR como capital potencial de
operaciones, no gastarlo hasta validar el sistema; - 70 EUR de
reserva; - 50 EUR sin comprometer.

Los importes son límites de planificación, no precios garantizados. No
contratar servicios de pago sin presentar coste, motivo y alternativa
gratuita al usuario.

## 7. Plantilla de informe al terminar cada fase

Claude Code debe responder con:

-   Fase completada:
-   Archivos creados/modificados:
-   Decisiones técnicas:
-   Comandos ejecutados:
-   Resultado de pruebas:
-   Problemas conocidos:
-   Riesgos o permisos pendientes:
-   Siguiente paso recomendado:

## 8. Prompt de inicio para Claude Code

Lee los seis documentos de especificación del proyecto antes de escribir
código.

Primero inspecciona el repositorio. No implementes todo de golpe.
Empieza por la Fase 0 y la Fase 1 únicamente, siguiendo los criterios de
aceptación.

Antes de editar, presenta un plan breve y enumera los archivos que vas a
crear o modificar. Si encuentras contradicciones, APIs no verificadas o
requisitos que dependan de permisos externos, detente y pregunta.

Al terminar, ejecuta las pruebas y Ruff, informa de los resultados
reales y actualiza la documentación. No afirmes que una prueba ha pasado
si no la has ejecutado.

Mantén el modo simulación como predeterminado. No implementes checkout
automatizado, evasión de controles ni compras reales.
