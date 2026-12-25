# Prueba el instalador de principio a fin. SOLO para un Windows de usar y tirar, como el de GitHub:
# instala ResellBot en C:\ResellBot, crea su tarea programada y cambia la energía.
param([Parameter(Mandatory)][string]$Commit)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
if ($env:GITHUB_ACTIONS -ne 'true') { throw 'Solo se ejecuta en GitHub Actions.' }

$repo = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$work = Join-Path $env:RUNNER_TEMP 'ResellBot-Windows'
$installer = Join-Path $work 'Instalar-ResellBot.cmd'
$base = 'C:\ResellBot'
$project = Join-Path $base 'resellbot'
$python = Join-Path $base 'python\python.exe'

function Assert([bool]$Condition, [string]$Text) {
    if (-not $Condition) { throw "FALLA: $Text" }
    Write-Host "bien: $Text" -ForegroundColor Green
}

function Invoke-Installer([string]$Mode, [string]$Answers) {
    $file = Join-Path $env:RUNNER_TEMP 'respuestas.txt'
    [IO.File]::WriteAllText($file, $Answers)
    cmd.exe /c "`"$installer`" `"`" $Mode < `"$file`"" | Out-Host
    return $LASTEXITCODE
}

# --- El zip que se entrega ---------------------------------------------------
$files = New-Item -ItemType Directory -Force (Join-Path $work 'archivos')
# El código es el de esta propuesta, no el de main.
$text = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'Instalar-ResellBot.cmd'))
$main = 'codeload.github.com/charlie-HB-2001/resellbot/zip/refs/heads/main'
Assert $text.Contains($main) 'el instalador descarga main'
$url = [regex]::Match($text, "\`$PythonVersion = '([\d.]+)'").Groups[1].Value
$text = $text.Replace($main, "codeload.github.com/charlie-HB-2001/resellbot/zip/$Commit")
# El token se teclea a ciegas y no se puede dar desde un archivo: aquí se deja vacío.
$prompt = "Read-Host 'Token (Intro para seguir sin Telegram)' -AsSecureString"
Assert $text.Contains($prompt) 'el instalador pide el token sin enseñarlo'
[IO.File]::WriteAllText($installer, $text.Replace($prompt, '(New-Object Security.SecureString)'))
git -C $repo archive --format=zip --prefix=resellbot/ -o (Join-Path $files 'codigo.zip') HEAD
Invoke-WebRequest "https://api.nuget.org/v3-flatcontainer/python/$url/python.$url.nupkg" -OutFile (Join-Path $files 'python.nupkg') -UseBasicParsing
python -m pip download --quiet --only-binary :all: --dest (Join-Path $files 'paquetes') $repo
if ($LASTEXITCODE -ne 0) { throw 'No se pudieron descargar las dependencias' }

# --- Instalación nueva -------------------------------------------------------
$code = Invoke-Installer '' "n`r`n`r`n"
Assert ($code -eq 0) 'instala sin errores'
Assert ((Get-ScheduledTask -TaskName 'ResellBot Worker').State -eq 'Running') 'el programador está en marcha'
Assert (Test-Path "$project\data\resellbot.db") 'ha creado la base de datos'

# --- Uso: el panel, y un cambio en «Ajustes» que nota el programador ----------
function Wait-Until([scriptblock]$Condition, [string]$Text, [int]$Seconds = 90) {
    for ($i = 0; $i -lt $Seconds; $i++) {
        if (& $Condition) { return Assert $true $Text }
        Start-Sleep -Seconds 1
    }
    Assert $false $Text
}

function Test-Panel {
    try { return (Invoke-WebRequest 'http://127.0.0.1:8501/_stcore/health' -UseBasicParsing -TimeoutSec 5).StatusCode -eq 200 }
    catch { return $false }
}

function Get-WorkerLog { return Get-Content "$base\registros\worker.log" -Raw -Encoding UTF8 }

function Invoke-Project([string]$Python) {
    # Como el panel: con el Python de ResellBot y desde su carpeta.
    $file = Join-Path $env:RUNNER_TEMP 'paso.py'
    [IO.File]::WriteAllText($file, "import sys`nsys.path.insert(0, '.')`n$Python")
    Push-Location $project
    try {
        & $script:python -E -s $file | Out-Host
        if ($LASTEXITCODE -ne 0) { throw 'FALLA: un paso de Python' }
    } finally { Pop-Location }
}

Start-Process -FilePath "$base\Panel.cmd"
Wait-Until { Test-Panel } 'el panel se abre'

$copies = Join-Path $env:USERPROFILE 'Copias de ResellBot'
New-Item -ItemType Directory -Force $copies | Out-Null
Invoke-Project @"
from app.application.settings_editor import save_settings
assert save_settings({'BACKUP_FOLDER': r'$copies', 'ALERT_MIN_SCORE': '77'}).alert_min_score == 77
"@
Wait-Until { (Get-WorkerLog) -match 'se vuelve a cargar' } 'el programador nota el cambio'
Wait-Until { @([regex]::Matches((Get-WorkerLog), 'Programador en marcha')).Count -ge 2 } 'y vuelve a arrancar'

Invoke-Project @"
from pathlib import Path
from app.application.backups import make_backup
from app.config import get_settings
from app.infrastructure.database.migrate import restore_live
settings = get_settings()
made = make_backup(settings, ())
assert made.folder_error is None, made.folder_error
print('copia anterior:', restore_live(made.path, settings.database_url).name)
"@
Get-ChildItem $copies, "$project\data\backups\diarias" | Out-Host
Get-WorkerLog | Select-String 'Copia verificada[^"]*' -AllMatches | ForEach-Object { $_.Matches.Value } | Out-Host
$last = Get-ChildItem "$project\data\backups\diarias" | Sort-Object Name | Select-Object -Last 1
Assert (Test-Path (Join-Path $copies $last.Name)) 'la copia llega también a la otra carpeta'

# --- Actualización con el botón del panel --------------------------------------
$before = [IO.File]::ReadAllText("$project\.env")
$code = Invoke-Installer 'actualizar' "`r`n"
Assert ($code -eq 0) 'actualiza sin errores y sin preguntas'
Assert ([IO.File]::ReadAllText("$project\.env") -eq $before) 'conserva el archivo .env'
Assert ((Get-ScheduledTask -TaskName 'ResellBot Worker').State -eq 'Running') 'el programador vuelve a estar en marcha'
Assert (@(Get-ChildItem "$project\backups" -Filter '*.db').Count -eq 1) 'ha guardado una copia antes'
Wait-Until { Test-Panel } 'el panel se vuelve a abrir solo'
Invoke-Project "from app.config import get_settings`nassert get_settings().alert_min_score == 77"
Write-Host 'Todo bien.' -ForegroundColor Green
