# 01 --- Visión del producto, alcance y reglas no negociables

## 1. Propósito

Construir **ResellBot**, una aplicación personal para investigar
oportunidades de reventa de zapatillas, streetwear y coleccionables. El
sistema debe recopilar datos de fuentes permitidas, normalizarlos,
estimar márgenes, priorizar oportunidades y ayudar a gestionar
inventario y ventas.

La prioridad es tomar decisiones con datos fiables, no automatizar
compras a cualquier precio.

## 2. Objetivo de la primera versión

La versión 1.0 debe poder:

1.  Registrar productos, variantes, SKU y tallas.
2.  Registrar lanzamientos confirmados y sus fuentes.
3.  Importar o consultar precios de mercado mediante conectores
    autorizados.
4.  Guardar observaciones históricas de precios.
5.  Calcular beneficio neto estimado y rentabilidad.
6.  Asignar una puntuación explicable a cada oportunidad.
7.  Enviar alertas informativas por Telegram.
8.  Registrar compras, existencias, ventas y costes reales.
9.  Mostrar un panel local con oportunidades e inventario.
10. Funcionar en modo simulación sin realizar compras.

## 3. Fuera del alcance de la versión 1.0

No construir todavía:

-   Un bot de checkout masivo.
-   Automatización de compras en tiendas que no la permitan.
-   Rotación de IP, evasión de CAPTCHA o bypass de colas.
-   Creación masiva de cuentas.
-   Automatización para saltarse límites por cliente.
-   Predicciones presentadas como certezas.
-   Integraciones no documentadas o que incumplan las condiciones de una
    plataforma.
-   Un SaaS multiusuario o un sistema de alquiler de licencias.

Cualquier futura función de compra deberá utilizar una API o mecanismo
oficial permitido, respetar límites y requerir autorización explícita
del usuario.

## 4. Principios de ingeniería

-   **Primero fiabilidad, después funciones.**
-   Código modular y tipado cuando sea razonable.
-   Separar dominio, persistencia, conectores, interfaz y
    notificaciones.
-   No acoplar la lógica de negocio a una tienda concreta.
-   No inventar datos ausentes.
-   Toda observación externa debe guardar fuente, fecha de consulta y
    tipo de dato.
-   Diferenciar precio anunciado de precio de venta completada.
-   Toda cifra calculada debe poder explicarse y reproducirse.
-   Las operaciones monetarias se almacenan en céntimos enteros, nunca
    en `float`.
-   Guardar fechas en UTC y mostrar hora local en la interfaz.
-   Los errores de un conector no deben detener el resto del sistema.
-   No incluir secretos, tokens ni credenciales en el repositorio.

## 5. Definiciones de negocio

-   **Producto:** modelo general, por ejemplo una zapatilla.
-   **Variante:** combinación concreta de producto, talla, color u otra
    opción.
-   **SKU:** identificador comercial cuando exista.
-   **Drop:** lanzamiento o reposición con fecha conocida o estimada.
-   **Observación de mercado:** precio observado en una fuente en un
    instante determinado.
-   **Venta completada:** transacción finalizada y verificable; no
    equivale a un anuncio activo.
-   **Coste total de adquisición:** precio de compra más impuestos,
    envío de entrada y otros costes atribuibles.
-   **Ingreso neto de venta:** importe cobrado menos comisiones, envío
    de salida, devoluciones y otros costes.
-   **Beneficio realizado:** ingreso neto de venta menos coste total de
    adquisición.
-   **Beneficio estimado:** estimación previa; nunca debe etiquetarse
    como beneficio realizado.

## 6. Reglas de seguridad y cumplimiento

1.  Consultar las condiciones de uso y documentación de cada fuente
    antes de integrar.
2.  Respetar límites de frecuencia, autenticación y permisos.
3.  Preferir APIs oficiales, feeds autorizados, exportaciones del
    usuario o entrada manual.
4.  No eludir controles técnicos o comerciales.
5.  No almacenar datos de tarjetas ni credenciales de pago.
6.  No comprar ni vender automáticamente en la versión inicial.
7.  Telegram solo envía información y enlaces; no ejecuta compras.
8.  Las alertas deben indicar que las estimaciones pueden variar.
9.  Añadir límites de presupuesto y controles contra compras duplicadas
    en cualquier módulo futuro.
10. Ante dudas sobre permiso de acceso, desactivar el conector hasta
    verificarlo.

## 7. Definición de terminado

Una función solo se considera terminada si: - Tiene pruebas
automatizadas. - Valida entradas y maneja errores. - No expone
secretos. - Actualiza documentación pertinente. - Puede ejecutarse
localmente siguiendo el README. - Incluye datos de ejemplo claramente
marcados como ficticios cuando corresponda.

## 8. Instrucción para la IA de desarrollo

Antes de editar código: 1. Lee este documento y los otros documentos del
proyecto. 2. Inspecciona la estructura existente. 3. Resume qué vas a
cambiar y por qué. 4. Identifica riesgos y dependencias. 5. Implementa
únicamente la fase solicitada. 6. Ejecuta las pruebas. 7. Resume
archivos modificados, resultados y tareas pendientes.

No reescribas módulos funcionales sin una razón demostrable. Si hay
ambigüedad, pregunta antes de asumir.
