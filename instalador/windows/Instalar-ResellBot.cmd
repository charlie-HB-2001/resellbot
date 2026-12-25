@echo off
rem ResellBot: instalador y actualizador para Windows 10/11 de 64 bits.
rem Haz doble clic. Pide permiso de administrador para crear la tarea programada.
rem Se puede ejecutar otra vez para actualizar: conserva los datos y el .env.
setlocal
title ResellBot - Instalador
set "RB_SELF=%~f0"
set "RB_SID=%~1"
set "RB_MODE=%~2"
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "if ([Environment]::OSVersion.Version.Major -lt 10) { Write-Host 'Hace falta Windows 10 u 11.'; exit 1 }; $t = [IO.File]::ReadAllText($env:RB_SELF, [Text.Encoding]::UTF8); $m = '#--- INICIO ' + 'POWERSHELL ---'; & ([scriptblock]::Create($t.Substring($t.IndexOf($m))))"
if "%errorlevel%"=="99" exit /b 0
echo.
pause
exit /b

#--- INICIO POWERSHELL ---
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$Base = 'C:\ResellBot'
$Project = Join-Path $Base 'resellbot'
$PythonDir = Join-Path $Base 'python'
$Python = Join-Path $PythonDir 'python.exe'
$Logs = Join-Path $Base 'registros'
$Temp = Join-Path $Base 'temporal'
$Marker = Join-Path $Base 'instalador.txt'
$EnvFile = Join-Path $Project '.env'
$TaskName = 'ResellBot Worker'
# Copias incluidas en el zip: la primera instalación no descarga nada.
$Bundle = Join-Path (Split-Path $env:RB_SELF) 'archivos'
$BundledCode = Join-Path $Bundle 'codigo.zip'
$BundledPython = Join-Path $Bundle 'python.nupkg'
$BundledPackages = Join-Path $Bundle 'paquetes'
# El botón «Actualizar» del panel: sin preguntas, y cierra y vuelve a abrir el panel.
$FromPanel = $env:RB_MODE -eq 'actualizar'
$CodeUrl = 'https://codeload.github.com/charlie-HB-2001/resellbot/zip/refs/heads/main'

# Python oficial de la Python Software Foundation. ResellBot no admite Python 3.15.
$PythonVersion = '3.13.17'
$PythonUrl = "https://api.nuget.org/v3-flatcontainer/python/$PythonVersion/python.$PythonVersion.nupkg"
$PythonSha256 = 'dce409744b088f94c6e37ba41f8100c384c27e029e843237364c602d30d475e5'

$ServiceCode = @'
"""Arranca el worker de ResellBot desde el Programador de tareas y guarda sus registros."""

import logging
import os
import runpy
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

BASE = Path(__file__).resolve().parent
PROJECT = BASE / "resellbot"
LOGS = BASE / "registros"

# Los errores de arranque se escriben aquí; se vacía en cada arranque.
sys.stdout = sys.stderr = open(LOGS / "arranque.log", "w", encoding="utf-8", buffering=1)
os.chdir(PROJECT)
sys.path.insert(0, str(PROJECT))

from app.infrastructure.logging import JsonFormatter  # noqa: E402

# configure_logging() reutiliza este destino y le añade el filtro que oculta el token.
handler = RotatingFileHandler(
    LOGS / "worker.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8"
)
handler.setFormatter(JsonFormatter())
logging.getLogger().addHandler(handler)

runpy.run_path(str(PROJECT / "scripts" / "run_worker.py"), run_name="__main__")
'@

$PanelCode = @'
@echo off
title ResellBot - Panel (cierra esta ventana para cerrarlo)
cd /d "%~dp0resellbot"
"%~dp0python\python.exe" -E -s -m streamlit run app/dashboard/streamlit_app.py --server.showEmailPrompt false
rem Si lo cierra una actualización, el código es negativo y la ventana se cierra sola.
if errorlevel 0 pause
'@

$TaskXml = @'
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Mantiene en marcha el worker de ResellBot: arranca con Windows y, si se cae, vuelve a arrancar en un minuto o dos.</Description>
  </RegistrationInfo>
  <Triggers>
    <BootTrigger>
      <Enabled>true</Enabled>
    </BootTrigger>
    <TimeTrigger>
      <Repetition>
        <Interval>PT1M</Interval>
        <StopAtDurationEnd>false</StopAtDurationEnd>
      </Repetition>
      <StartBoundary>2026-01-01T00:00:00</StartBoundary>
      <Enabled>true</Enabled>
    </TimeTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>S-1-5-19</UserId>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>@PYTHON@</Command>
      <Arguments>-E -s "@BASE@\servicio.py"</Arguments>
      <WorkingDirectory>@BASE@</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
'@

function Write-Step([string]$Text) { Write-Host ''; Write-Host "== $Text" -ForegroundColor Cyan }

function Write-TextFile([string]$Path, [string]$Text) {
    [IO.File]::WriteAllText($Path, $Text, (New-Object Text.UTF8Encoding($false)))
}

function Confirm-Yes([string]$Question, [bool]$Default) {
    $hint = '(s/N)'
    if ($Default) { $hint = '(S/n)' }
    $answer = "$(Read-Host "$Question $hint")".Trim()
    if ($answer -eq '') { return $Default }
    return $answer -match '^[sSyY]'
}

function Invoke-Native([string]$Failure, [string]$File, [string[]]$Arguments) {
    & $File @Arguments | Out-Host
    if ($LASTEXITCODE -ne 0) { throw $Failure }
}

function Get-Download([string]$Url, [string]$Path, [string]$Failure) {
    for ($try = 1; $true; $try++) {
        try {
            Invoke-WebRequest -Uri $Url -OutFile $Path -UseBasicParsing
            return
        } catch {
            if ($try -ge 3) { throw "$Failure Comprueba la conexión y vuelve a ejecutar este archivo. ($($_.Exception.Message))" }
            Start-Sleep -Seconds 5
        }
    }
}

# --- Telegram ---------------------------------------------------------------

# Devuelve la respuesta, o $null y deja el código HTTP en $script:TelegramStatus.
# Nunca muestra la dirección, porque contiene el token.
function Invoke-Telegram([string]$Token, [string]$Method, [hashtable]$Body) {
    $script:TelegramStatus = 0
    try {
        return (Invoke-RestMethod -Uri "https://api.telegram.org/bot$Token/$Method" -Method Post -Body $Body -TimeoutSec 30).result
    } catch {
        if ($_.Exception.Response) { $script:TelegramStatus = [int]$_.Exception.Response.StatusCode }
        return $null
    }
}

function Read-ChatId([string]$Token, [string]$BotName) {
    while ($true) {
        Write-Host ''
        Write-Host "Abre Telegram, escribe cualquier mensaje a @$BotName y después pulsa Intro aquí."
        $typed = "$(Read-Host 'Intro para buscar tu chat, o escribe tu chat ID si ya lo sabes')".Trim()
        if ($typed -match '^-?\d+$') { return $typed }
        $updates = @(Invoke-Telegram $Token 'getUpdates' @{ timeout = 0 })
        if ($script:TelegramStatus -eq 409) {
            Write-Host 'Otro programa está usando este bot (¿el worker en otro ordenador?). Ciérralo antes de seguir.' -ForegroundColor Yellow
            continue
        }
        $messages = @($updates | Where-Object { $_.message -and $_.message.chat.type -eq 'private' })
        if ($messages.Count -eq 0) {
            Write-Host 'Todavía no veo ningún mensaje.' -ForegroundColor Yellow
            continue
        }
        $chat = $messages[-1].message.chat
        if (Confirm-Yes "He encontrado a «$($chat.first_name)» (@$($chat.username), chat ID $($chat.id)). ¿Eres tú?" $true) {
            return "$($chat.id)"
        }
    }
}

function Read-TelegramSettings {
    Write-Host 'Necesitas el token de tu bot, el que da @BotFather.'
    Write-Host 'Si alguna vez lo pegaste en un chat, pide antes uno nuevo con /revoke y usa ese.' -ForegroundColor Yellow
    Write-Host 'No se verá al escribirlo. Para pegarlo, haz clic derecho en esta ventana.'
    while ($true) {
        $secure = Read-Host 'Token (Intro para seguir sin Telegram)' -AsSecureString
        $token = (New-Object Net.NetworkCredential('', $secure)).Password -replace '[\s\x00-\x1f]', ''
        if ($token -eq '') { return $null }
        if ($token -notmatch '^\d+:[A-Za-z0-9_-]+$') {
            Write-Host 'Eso no parece un token: es un número, dos puntos y una clave larga.' -ForegroundColor Yellow
            continue
        }
        $bot = Invoke-Telegram $token 'getMe' @{}
        if ($bot) {
            Write-Host "Token correcto: @$($bot.username)" -ForegroundColor Green
            return @{ Token = $token; ChatId = (Read-ChatId $token $bot.username) }
        }
        if ($script:TelegramStatus -eq 401 -or $script:TelegramStatus -eq 404) {
            Write-Host 'Telegram rechaza ese token. Cópialo otra vez de @BotFather.' -ForegroundColor Yellow
        } else {
            Write-Host 'No se pudo conectar con Telegram. Comprueba la conexión.' -ForegroundColor Yellow
        }
    }
}

function Set-EnvValue([string]$Text, [string]$Name, [string]$Value) {
    $found = $false
    $lines = @(foreach ($line in ($Text -split "`r?`n")) {
        if ($line -match "^\s*$Name\s*=") { $found = $true; "$Name=$Value" } else { $line }
    })
    if (-not $found) { $lines += "$Name=$Value" }
    return $lines -join "`r`n"
}

# --- Tarea programada -------------------------------------------------------

function Get-RunningResellBot {
    return @(Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.ExecutablePath -eq $Python })
}

function Stop-Worker {
    if (-not (Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue)) { return }
    Disable-ScheduledTask -TaskName $TaskName | Out-Null
    $script:WorkerDisabled = $true
    Stop-ScheduledTask -TaskName $TaskName
    for ($i = 0; $i -lt 20; $i++) {
        $running = @(Get-RunningResellBot)
        if ($running.Count -eq 0) { return }
        # El worker ya ha tenido tiempo de parar: lo que queda es el panel.
        if ($FromPanel -and $i -ge 5) {
            $script:PanelClosed = $true
            foreach ($process in $running) { Stop-Process -Id $process.ProcessId -Force -ErrorAction SilentlyContinue }
        }
        Start-Sleep -Seconds 1
    }
    throw 'ResellBot sigue abierto. Cierra la ventana del panel y vuelve a ejecutar este archivo.'
}

# explorer.exe lo abre con tu cuenta, sin permisos de administrador.
function Open-Panel {
    $panel = Join-Path $Base 'Panel.cmd'
    if (Test-Path $panel) { Start-Process -FilePath 'explorer.exe' -ArgumentList "`"$panel`"" }
}

function Wait-Worker([datetime]$Since) {
    $from = $Since.ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ss')
    $log = Join-Path $Logs 'worker.log'
    for ($i = 0; $i -lt 60; $i++) {
        if (Test-Path $log) {
            foreach ($line in @(Get-Content $log -Tail 50 -Encoding UTF8)) {
                if ($line -match '"time": "([^"]{19})' -and $Matches[1] -ge $from -and $line -match 'Programador en marcha') { return $true }
            }
        }
        Start-Sleep -Seconds 3
    }
    return $false
}

# --- Instalación ------------------------------------------------------------

function Install-Python {
    $stamp = Join-Path $PythonDir 'version-resellbot.txt'
    if ((Test-Path $stamp) -and ([IO.File]::ReadAllText($stamp) -eq $PythonVersion)) {
        Write-Host "Python $PythonVersion ya está instalado."
        return
    }
    $package = Join-Path $Temp 'python.zip'
    if (Test-Path $BundledPython) { Copy-Item $BundledPython $package }
    else { Get-Download $PythonUrl $package 'No se pudo descargar Python.' }
    if ((Get-FileHash $package -Algorithm SHA256).Hash -ne $PythonSha256) {
        throw 'El archivo de Python no coincide con el esperado. No se ha instalado.'
    }
    $unpacked = Join-Path $Temp 'python'
    [IO.Compression.ZipFile]::ExtractToDirectory($package, $unpacked)
    if (Test-Path $PythonDir) { Remove-Item $PythonDir -Recurse -Force }
    Move-Item (Join-Path $unpacked 'tools') $PythonDir
    Write-TextFile $stamp $PythonVersion
}

# Sustituye el código y no toca .env, data ni backups.
function Install-Code([string]$Source) {
    New-Item -ItemType Directory -Force $Project | Out-Null
    foreach ($item in Get-ChildItem $Source -Force) {
        if (@('.env', 'data', 'backups') -contains $item.Name) { continue }
        $target = Join-Path $Project $item.Name
        if (Test-Path $target) { Remove-Item $target -Recurse -Force }
        Move-Item $item.FullName $target
    }
    New-Item -ItemType Directory -Force (Join-Path $Project 'data') | Out-Null
}

function Install-ResellBot {
    $installed = Test-Path $EnvFile
    if ($FromPanel -and -not $installed) { throw "No encuentro ResellBot en $Base." }
    if (-not $installed) {
        foreach ($file in $BundledCode, $BundledPython, $BundledPackages) {
            if (-not (Test-Path $file)) {
                throw 'Falta la carpeta "archivos". Extrae el zip entero (clic derecho > Extraer todo) y abre este archivo desde la carpeta extraída.'
            }
        }
    }
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $isAdmin = (New-Object Security.Principal.WindowsPrincipal($identity)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    if (-not $isAdmin) {
        Write-Host 'Windows va a pedir permiso de administrador. La instalación sigue en otra ventana.'
        try {
            $arguments = @($identity.User.Value)
            if ($FromPanel) { $arguments += 'actualizar' }
            Start-Process -FilePath $env:RB_SELF -ArgumentList $arguments -Verb RunAs
        } catch { throw 'Sin permiso de administrador no se puede crear la tarea programada.' }
        $script:ExitCode = 99
        return
    }
    if ($env:PROCESSOR_ARCHITECTURE -ne 'AMD64') { throw 'Hace falta un Windows de 64 bits.' }
    # Quien hizo doble clic puede no ser la cuenta de administrador.
    $userSid = $env:RB_SID
    if ($userSid -notmatch '^S-1-[\d-]+$') { $userSid = $identity.User.Value }

    foreach ($name in 'PYTHONHOME', 'PYTHONPATH') { [Environment]::SetEnvironmentVariable($name, $null) }
    $env:PYTHONUTF8 = '1'
    Add-Type -AssemblyName System.IO.Compression.FileSystem

    Write-Host 'Instalador de ResellBot' -ForegroundColor Cyan
    Write-Host "Se instala en $Base. Tarda unos minutos."

    if ((Test-Path $Base) -and -not (Test-Path $Marker) -and @(Get-ChildItem $Base -Force).Count -gt 0) {
        throw "La carpeta $Base ya existe y no la creó este instalador. Cámbiale el nombre y vuelve a ejecutarlo."
    }
    New-Item -ItemType Directory -Force $Base | Out-Null
    # Permisos: administradores y sistema, todo; tu usuario, modificar; el worker, solo leer.
    # Se usan identificadores porque los nombres de las cuentas cambian con el idioma.
    Invoke-Native 'No se pudieron ajustar los permisos de la carpeta.' 'icacls.exe' @($Base, '/inheritance:r', '/grant:r',
        '*S-1-5-32-544:(OI)(CI)F', '*S-1-5-18:(OI)(CI)F', "*${userSid}:(OI)(CI)M", '*S-1-5-19:(OI)(CI)RX', '/Q')
    Write-TextFile $Marker 'Carpeta creada por el instalador de ResellBot.'

    $telegram = $null
    $ask = -not $FromPanel
    if ($ask) { Write-Step 'Telegram' }
    if ($ask -and (Test-Path $EnvFile) -and ([IO.File]::ReadAllText($EnvFile) -match '(?m)^\s*TELEGRAM_BOT_TOKEN\s*=[ \t]*\S')) {
        $ask = Confirm-Yes 'Ya hay un token guardado. ¿Quieres cambiarlo?' $false
    }
    if ($ask) { $telegram = Read-TelegramSettings }

    if (-not $FromPanel) { Write-Step 'Energía' }
    if (-not $FromPanel -and (Confirm-Yes 'Para funcionar 24/7, el portátil no debe suspenderse mientras esté enchufado, ni al cerrar la tapa. ¿Lo configuro?' $true)) {
        powercfg.exe /change standby-timeout-ac 0
        powercfg.exe /change hibernate-timeout-ac 0
        powercfg.exe /setacvalueindex SCHEME_CURRENT SUB_BUTTONS LIDACTION 0
        powercfg.exe /setactive SCHEME_CURRENT
    }

    if ($installed) { Write-Step 'Descargando la última versión de ResellBot' } else { Write-Step 'Copiando ResellBot' }
    if (Test-Path $Temp) { Remove-Item $Temp -Recurse -Force }
    New-Item -ItemType Directory $Temp | Out-Null
    $codeZip = Join-Path $Temp 'codigo.zip'
    # Al actualizar se descarga: la copia del zip puede ser más antigua que la instalada.
    if ($installed) { Get-Download $CodeUrl $codeZip 'No se pudo descargar ResellBot de GitHub.' }
    else { Copy-Item $BundledCode $codeZip }
    $codeDir = Join-Path $Temp 'codigo'
    [IO.Compression.ZipFile]::ExtractToDirectory($codeZip, $codeDir)
    $source = @(Get-ChildItem $codeDir -Directory)[0].FullName

    Stop-Worker

    Write-Step "Instalando Python $PythonVersion (solo para ResellBot)"
    Install-Python

    Write-Step 'Instalando dependencias'
    $requirements = Join-Path $Temp 'dependencias.txt'
    Invoke-Native 'No se pudo leer la lista de dependencias.' $Python @('-E', '-s', '-c',
        "import sys, tomllib; d = tomllib.load(open(sys.argv[1], 'rb')); open(sys.argv[2], 'w').write('\n'.join(d['project']['dependencies']))",
        (Join-Path $source 'pyproject.toml'), $requirements)
    $origin = @()
    if (-not $installed) { $origin = @('--no-index', '--find-links', $BundledPackages) }
    Invoke-Native 'No se pudieron instalar las dependencias. El motivo está más arriba.' $Python (@(
        '-E', '-s', '-m', 'pip', 'install', '--only-binary', ':all:', '--disable-pip-version-check', '--no-input',
        '--no-warn-script-location', '--progress-bar', 'off', '--quiet', '-r', $requirements) + $origin)

    Write-Step 'Preparando ResellBot'
    Push-Location $Base
    try {
        $hasData = Test-Path (Join-Path $Project 'data\resellbot.db')
        if ($hasData) {
            Set-Location $Project
            Invoke-Native 'No se pudo copiar la base de datos. No se ha cambiado el código.' $Python @('-E', '-s', 'scripts\backup_db.py', 'backup')
            Set-Location $Base
        }
        Install-Code $source
        if (-not (Test-Path $EnvFile)) { Copy-Item (Join-Path $Project '.env.example') $EnvFile }
        if ($telegram) {
            $text = [IO.File]::ReadAllText($EnvFile)
            $text = Set-EnvValue $text 'TELEGRAM_BOT_TOKEN' $telegram.Token
            $text = Set-EnvValue $text 'TELEGRAM_CHAT_ID' $telegram.ChatId
            Write-TextFile $EnvFile $text
        }
        Write-TextFile (Join-Path $Base 'servicio.py') $ServiceCode
        Write-TextFile (Join-Path $Base 'Panel.cmd') (($PanelCode -replace "`r?`n", "`r`n") + "`r`n")
        New-Item -ItemType Directory -Force $Logs | Out-Null
        Set-Location $Project
        Invoke-Native 'No se pudo crear la base de datos. El motivo está más arriba.' $Python @('-E', '-s', 'scripts\init_db.py')
    } finally { Pop-Location }
    # El worker solo puede escribir en los datos y en los registros.
    foreach ($folder in (Join-Path $Project 'data'), $Logs) {
        Invoke-Native "No se pudieron ajustar los permisos de $folder." 'icacls.exe' @($folder, '/grant:r', '*S-1-5-19:(OI)(CI)M', '/Q')
    }
    $shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut(
        (Join-Path ([Environment]::GetFolderPath('CommonDesktopDirectory')) 'ResellBot - Panel.lnk'))
    $shortcut.TargetPath = Join-Path $Base 'Panel.cmd'
    $shortcut.WorkingDirectory = $Base
    $shortcut.Save()

    Write-Step 'Creando la tarea programada'
    $xml = $TaskXml.Replace('@PYTHON@', $Python).Replace('@BASE@', $Base)
    Register-ScheduledTask -TaskName $TaskName -Xml $xml -Force | Out-Null
    $script:WorkerDisabled = $false
    $started = Get-Date
    Start-ScheduledTask -TaskName $TaskName
    Write-Host 'Comprobando que el worker arranca (puede tardar hasta 3 minutos)...'
    $running = Wait-Worker $started
    Remove-Item $Temp -Recurse -Force -ErrorAction SilentlyContinue
    if (-not $running) {
        throw "Está instalado, pero el worker no ha arrancado. El motivo debería estar en $Logs\arranque.log o en $Logs\worker.log."
    }

    if ($telegram) {
        $sent = Invoke-Telegram $telegram.Token 'sendMessage' @{ chat_id = $telegram.ChatId; text = 'ResellBot está instalado y en marcha en el portátil.' }
        if ($sent) { Write-Host 'Te he enviado un mensaje de prueba por Telegram.' }
        else { Write-Host 'El worker funciona, pero no se pudo enviar el mensaje de prueba de Telegram.' -ForegroundColor Yellow }
    }
    Write-Host ''
    Write-Host 'LISTO. ResellBot está en marcha y arrancará solo con Windows.' -ForegroundColor Green
    Write-Host "Panel: acceso directo 'ResellBot - Panel' del escritorio."
    Write-Host "Registros: $Logs"
    Write-Host 'Para actualizar: en el panel, «Ajustes > Versión». O vuelve a ejecutar este archivo.'
    if ($script:PanelClosed) { Open-Panel }
}

$script:ExitCode = 0
$script:WorkerDisabled = $false
$script:PanelClosed = $false
try {
    Install-ResellBot
} catch {
    $script:ExitCode = 1
    Write-Host ''
    Write-Host "ERROR: $($_.Exception.Message)" -ForegroundColor Red
    if ($script:WorkerDisabled) {
        Enable-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue | Out-Null
        Write-Host 'He vuelto a activar el worker que ya tenías.'
    }
    if ($script:PanelClosed) { Open-Panel }
}
exit $script:ExitCode
