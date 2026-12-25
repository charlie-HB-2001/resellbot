# Seguridad y privacidad

## Qué no se guarda

Ni tarjetas, ni contraseñas de tiendas, ni datos de compradores. ResellBot no los pide. No los
escribas en notas ni referencias. `.env`, la base de datos y `backups/` están en `.gitignore`.

## Panel

Por defecto solo se abre desde tu equipo (`.streamlit/config.toml`). Si lo abres desde otro sitio:

- Define `DASHBOARD_PASSWORD` con 12 caracteres o más. El panel la pide antes de mostrar nada.
- Sin contraseña, en simulación muestra un aviso; en modo real no muestra ningún dato.

En **Streamlit Community Cloud** añade esta línea en «App settings > Secrets» y reinicia la
aplicación. Además puedes limitar quién la ve en «App settings > Sharing».

```toml
DASHBOARD_PASSWORD = "una frase larga que no uses en otro sitio"
```

No guardes allí compras, ventas ni inventario reales, aunque tenga contraseña: la base de datos se
borra cuando la aplicación se reinicia. El panel avisa de ello en cada página.

Es una sola contraseña para todo el panel, sin usuarios ni límite estricto de intentos. No
sustituye a los pasos de un servidor propio.

## Claves y «Ajustes»

- «Ajustes» solo guarda en el equipo donde está instalado, o con `DASHBOARD_PASSWORD` si lo abres desde
  fuera. En la app publicada está bloqueado.
- Las claves se escriben en `.env`. El panel no las vuelve a enseñar y los registros las ocultan.
- Un cambio se comprueba entero antes de guardarlo: si algo no vale, `.env` queda como estaba.
- La base de datos y la contraseña del panel solo se cambian a mano.

## Versión nueva

El panel de tu equipo pregunta a GitHub, cada 6 horas como mucho, qué versión es la última. No envía datos
tuyos. Con `UPDATE_CHECK=false` en `.env` no pregunta. «Actualizar» abre el instalador que ya tienes en el
equipo; Windows pide permiso antes de cambiar nada. La app publicada no pregunta ni actualiza.

## API

No tiene autenticación. No la expongas: úsala solo en `127.0.0.1`.

## Antes de usar un servidor propio (VPS)

1. HTTPS con un proxy inverso (Caddy o nginx) delante del panel, que sigue en `127.0.0.1`.
2. Autenticación en el proxy, además de `DASHBOARD_PASSWORD`.
3. Cortafuegos: solo los puertos 443 y SSH. Los puertos 8000 y 8501, cerrados.
4. Copia diaria con `python scripts/backup_db.py backup`, guardada fuera del servidor, y una
   restauración de prueba.
5. Actualizaciones de seguridad del sistema.

Un VPS cuesta dinero. La alternativa gratuita es usar ResellBot en tu equipo.

## Dependencias

Tienen versión fija en `pyproject.toml`. Para actualizarlas, cambia la versión, reinstala y pasa
las pruebas antes de usarla.
