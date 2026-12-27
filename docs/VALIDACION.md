# Validación contra el plan

Comprobación del [documento 06](06_PLAN_DE_IMPLEMENTACION_Y_PRUEBAS.md). Cada criterio indica la
prueba que lo demuestra. Para repetirla: `pytest`, `ruff check .` y `ruff format --check .`.

## Fases

| Fase | Situación | Dónde |
|------|-----------|-------|
| 0. Preparación | Completa | `pyproject.toml`, `.env.example`, README |
| 1. Dominio y persistencia | Completa | `app/domain`, `app/infrastructure/database`, `migrations/` |
| 2. Motor financiero | Completa | [OPORTUNIDADES.md](OPORTUNIDADES.md) |
| 3. Importación y conectores | Completa; StockX y GOAT, apagados y sin probar con una cuenta real | [FUENTES.md](FUENTES.md), [STOCKX.md](STOCKX.md), [GOAT.md](GOAT.md) |
| 4. Aplicación y API | Completa | `app/application`, `app/api` |
| 5. Scheduler y Telegram | Completa, sin probar con un bot real | [AUTOMATIZACION.md](AUTOMATIZACION.md) |
| 6. Dashboard | Completa | `app/dashboard` |
| 7. Simulación y validación | Herramientas completas; falta usarlas con datos reales | «Backtesting» |
| 8. Primera operación | Pendiente: la hace el usuario | [PRIMERA_OPERACION.md](PRIMERA_OPERACION.md) |

## Pruebas de aceptación globales

| Criterio | Prueba |
|----------|--------|
| Instalación desde un entorno limpio | Manual: entorno nuevo e instalación con `pip install -e ".[dev]"` |
| Arranque sin credenciales opcionales | `test_acceptance`, `test_worker_starts_without_token_and_only_once` |
| Base de datos inicializable | `test_from_an_empty_folder_to_a_restored_backup` |
| Importación CSV con informe de errores | `test_import_reports_every_rejected_row` |
| Cálculo financiero correcto | `test_profitability`, `test_pricing`, `test_analysis` |
| No mezclar divisas | `test_currencies_are_never_added_together` |
| Diferenciar anuncio y venta completada | `test_active_listing_and_completed_sale_kept_apart` |
| No mostrar datos ficticios como reales | `test_demo_run_is_marked_and_rate_limited`, `test_results` |
| Alertas deduplicadas | `test_repeated_tasks_do_not_repeat_alerts`, `test_concurrent_senders_alert_once` |
| Control de acceso de Telegram | `test_unknown_users_get_nothing` |
| Presupuesto y reserva aplicados | `test_capital`, `test_project_budget_applies_unless_the_user_sets_one` |
| Modo simulación visible y seguro | `test_every_page_opens_without_data`, `test_simulation_performs_no_external_action` |
| Backup y restauración comprobados | `test_acceptance`, `test_migrations_and_backup` |
| Logs sin secretos | `test_logging`, `test_errors_never_reveal_the_token` |

## Otros apartados

| Apartado | Prueba |
|----------|--------|
| Cifras del panel desde los servicios | `test_dashboard_has_no_money_formulas` |
| Backtesting sin información futura | `tests/unit/test_backtesting.py` |
| Errores clasificados, sin reintentos indefinidos | `test_error_handling` |
| Panel local por defecto | `test_panel_only_listens_on_this_computer_by_default` |

## Rediseño del panel (documento 07)

Ese rediseño solo cambió la presentación: no tocó las fórmulas, la base de datos ni la API.

| Criterio | Prueba |
|----------|--------|
| Todas las páginas abren sin datos | `test_every_page_opens_without_data` |
| Contraseña y enlaces directos | `test_password_protects_every_page`, `test_link_opens_the_product_sheet` |
| La app publicada no invita a guardar datos reales | `test_published_app_never_invites_real_data` |
| Tamaños, modo oscuro y accesibilidad | Manual: en el navegador, con axe (WCAG A y AA) |

## Mejoras posteriores

| Función | Prueba |
|---------|--------|
| Cuánto pagar como máximo y a cuánto vender como mínimo | `test_profitability` |
| Calculadora rápida, sin guardar nada | `test_calculator_compares_fees_and_saves_nothing` |
| Calculadora sin configurar nada y enlace para compartirla | `test_simple_calculator_works_without_setting_anything_up`, `test_shared_link_fills_the_calculator_once` |
| Cuánto pedir y anuncio listo para copiar | `test_sale_ad`, `test_ad_is_prepared_from_the_inventory` |
| Calculadora del bot abierta sin enseñar nada del usuario | `test_public_bot`, `test_open_calculator_answers_strangers_and_shows_nothing_else` |
| Comparar marketplaces con tus tarifas | `test_marketplaces_are_compared_with_the_same_sale_price` |
| Resultados por meses, en hora local | `test_monthly_results_use_the_local_month_and_show_empty_ones` |
| Descartar un precio mal anotado sin borrarlo | `test_a_discarded_price_stays_but_does_not_count` |
| Volver a mirar lo que el motor descartó | `test_what_the_engine_discarded_comes_back_when_prices_rise` |
| Corregir productos y variantes | `test_product_and_variant_are_corrected` |
| CSV guardado por Excel en español | `test_file_saved_by_spanish_excel_is_accepted` |
| Stock y dinero cuadran tras operaciones al azar | `test_random_operations_always_balance` |
| Copia diaria verificada | `test_daily_backup_keeps_the_newest_and_leaves_out_unarchivable_prices` |
| El panel sigue abriendo tras actualizar el código | `test_code_reload` |

GitHub ejecuta todas las pruebas en cada cambio, con Python 3.12, 3.13 y 3.14.

## Riesgos y límites que siguen abiertos

- En móvil el menú no se cierra al elegir página y las tablas anchas se desplazan de lado.
- Algunos textos propios de Streamlit salen en inglés.
- Los filtros se conservan al cambiar de página, pero se borran al recargarla. El último informe de
  Backtesting se borra al reiniciar el panel.
- En las tablas que se pueden ordenar, los importes siguen el idioma del navegador.

## Lo que estas pruebas no demuestran

- Que las estimaciones acierten: hacen falta ventas reales importadas y tiempo.
- Que Telegram funcione con tu bot: se prueba con respuestas simuladas.
- Que StockX y GOAT funcionen con tu cuenta: se prueban con respuestas simuladas y están apagados
  hasta que pongas tus credenciales.
- Que los CSV se vean bien en tu Excel: se comprueba el formato, no el programa.
