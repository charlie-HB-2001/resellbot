# Instalador de Windows

`windows/Instalar-ResellBot.cmd` instala ResellBot en `C:\ResellBot` y lo actualiza. Es un único archivo: un
`.cmd` corto que ejecuta el PowerShell que lleva dentro.

- **Instalar**: necesita al lado la carpeta `archivos` (código, Python y dependencias) del zip que se entrega
  aparte, porque pesa demasiado para el repositorio.
- **Actualizar**: descarga `main` de GitHub, copia la base de datos y sustituye el código. No toca `.env`,
  `data` ni `backups`.
- **`Instalar-ResellBot.cmd "" actualizar`**: lo que lanza el botón del panel. Sin preguntas; cierra el
  panel y lo vuelve a abrir.

Guárdalo en UTF-8 sin BOM y con saltos de línea de Windows (CRLF). El panel usa el que está instalado, así
que un cambio aquí se aplica a partir de la actualización siguiente.

`windows/probar.ps1` instala, usa y actualiza ResellBot de verdad en un Windows de GitHub en cada propuesta que
toca el instalador. No lo ejecutes en tu equipo.
