$ErrorActionPreference = 'Stop'
$venv = Join-Path $PSScriptRoot '.venv'
$venvPython = Join-Path $venv 'Scripts\python.exe'
$venvPythonw = Join-Path $venv 'Scripts\pythonw.exe'
$requirements = Join-Path $PSScriptRoot 'requirements.txt'
$installers = Join-Path $PSScriptRoot 'installers'
$wheels = Join-Path $installers 'wheels'
$runtimeDirectory = Join-Path $env:LOCALAPPDATA 'AxosNodeControl\Python314'
$runtimePython = Join-Path $runtimeDirectory 'python.exe'
$installerName = 'python-3.14.11-amd64.exe'
$installerUrl = "https://www.python.org/ftp/python/3.14.11/$installerName"
$installerHash = '6151191bc5710e215e92edd214056313415330105e563c8028b78054539dabae'

function Test-Python([string]$Executable, [string[]]$Arguments) {
    if (-not (Test-Path -LiteralPath $Executable -PathType Leaf)) {
        return $false
    }
    $ErrorActionPreference = 'SilentlyContinue'
    & $Executable @Arguments *> $null
    return ($LASTEXITCODE -eq 0)
}

function Get-BasePython {
    $candidates = @($runtimePython)
    foreach ($version in @('3.14', '3.13')) {
        foreach ($hive in @('HKCU:', 'HKLM:')) {
            $key = Get-Item -LiteralPath "$hive\Software\Python\PythonCore\$version\InstallPath" -ErrorAction SilentlyContinue
            if ($key -and $key.GetValue('')) {
                $candidates += Join-Path $key.GetValue('') 'python.exe'
            }
        }
    }
    $pathPython = Get-Command python.exe -CommandType Application -ErrorAction SilentlyContinue
    if ($pathPython -and $pathPython.Source -notlike '*\Microsoft\WindowsApps\*') {
        $candidates += $pathPython.Source
    }
    $probe = "import sys, sysconfig, tkinter, venv; assert sys.version_info[:2] in ((3, 13), (3, 14)) and sysconfig.get_platform() == 'win-amd64'; tkinter.Tcl()"
    foreach ($candidate in $candidates) {
        if (Test-Python $candidate @('-c', $probe)) {
            return $candidate
        }
    }
    return $null
}

function Install-PythonRuntime {
    $installer = Join-Path $installers $installerName
    if (-not (Test-Path -LiteralPath $installer -PathType Leaf)) {
        Write-Host 'Python-Installer wird heruntergeladen ...'
        New-Item -ItemType Directory -Force -Path $installers | Out-Null
        $download = "$installer.$([Guid]::NewGuid().ToString('N')).download"
        try {
            Invoke-WebRequest -UseBasicParsing -Uri $installerUrl -OutFile $download
            if ((Get-FileHash -LiteralPath $download -Algorithm SHA256).Hash -ne $installerHash) {
                throw 'Die SHA-256-Pruefsumme des Downloads stimmt nicht.'
            }
            Move-Item -LiteralPath $download -Destination $installer -Force
        }
        finally {
            if (Test-Path -LiteralPath $download) {
                Remove-Item -LiteralPath $download
            }
        }
    }
    if ((Get-FileHash -LiteralPath $installer -Algorithm SHA256).Hash -ne $installerHash) {
        throw "Die SHA-256-Pruefsumme von $installerName stimmt nicht."
    }
    Write-Host 'Python mit Tkinter und pip wird installiert ...'
    $installerArgs = @(
        '/quiet', '/norestart', 'InstallAllUsers=0', ('TargetDir="{0}"' -f $runtimeDirectory),
        'Include_launcher=0', 'Include_tcltk=1', 'Include_pip=1', 'Include_doc=0',
        'Include_test=0', 'PrependPath=0', 'Shortcuts=0'
    )
    $process = Start-Process -FilePath $installer -ArgumentList $installerArgs -WindowStyle Hidden -Wait -PassThru
    if ($process.ExitCode -notin @(0, 3010) -or -not (Test-Path -LiteralPath $runtimePython -PathType Leaf)) {
        throw "Python-Installation fehlgeschlagen (Exit-Code $($process.ExitCode))."
    }
    return $runtimePython
}

$setupLock = [System.Threading.Mutex]::new($false, 'Local\AxosNodeControl.DependencySetup')
$ownsLock = $false
try {
    try {
        $ownsLock = $setupLock.WaitOne([TimeSpan]::FromMinutes(3))
    }
    catch [System.Threading.AbandonedMutexException] {
        $ownsLock = $true
    }
    if (-not $ownsLock) {
        throw 'Eine andere Axos-Installation laeuft noch.'
    }

    $runtimeProbe = 'import tkinter; tkinter.Tcl()'
    $packageProbe = 'import paramiko, dotenv, paho.mqtt.client'
    if (-not (Test-Python $venvPython @('-c', $runtimeProbe)) -or
        -not (Test-Path -LiteralPath $venvPythonw -PathType Leaf)) {
        $basePython = Get-BasePython
        if (-not $basePython) {
            $basePython = Install-PythonRuntime
        }
        Write-Host 'Python-Umgebung fuer Axos Node Control wird eingerichtet ...'
        & $basePython -m venv $venv
        if ($LASTEXITCODE -ne 0 -or -not (Test-Python $venvPython @('-c', $runtimeProbe)) -or
            -not (Test-Path -LiteralPath $venvPythonw -PathType Leaf)) {
            throw 'Die Python-Umgebung konnte nicht eingerichtet werden.'
        }
    }

    if ((Test-Python $venvPython @('-c', $packageProbe)) -and
        (Test-Python $venvPython @('-m', 'pip', '--disable-pip-version-check', 'check'))) {
        exit 0
    }
    if (-not (Test-Python $venvPython @('-m', 'pip', '--version'))) {
        & $venvPython -m ensurepip --upgrade
        if ($LASTEXITCODE -ne 0) { throw 'pip konnte nicht eingerichtet werden.' }
    }
    $pipArgs = @('-m', 'pip', '--disable-pip-version-check', 'install', '--no-input', '-r', $requirements)
    $installed = $false
    if (Test-Path -LiteralPath $wheels -PathType Container) {
        Write-Host 'Python-Pakete werden aus .app\installers\wheels installiert ...'
        & $venvPython @pipArgs --no-index --find-links $wheels
        $installed = $LASTEXITCODE -eq 0
    }
    if (-not $installed) {
        Write-Host 'Python-Pakete werden von PyPI installiert ...'
        & $venvPython @pipArgs
        if ($LASTEXITCODE -ne 0) { throw 'Python-Pakete konnten nicht installiert werden.' }
    }
    & $venvPython -c $packageProbe
    if ($LASTEXITCODE -ne 0 -or -not (Test-Python $venvPython @('-m', 'pip', '--disable-pip-version-check', 'check'))) {
        throw 'Die Python-Pakete sind unvollstaendig oder inkompatibel.'
    }
    exit 0
}
catch {
    Write-Host $_.Exception.Message -ForegroundColor Red
    exit 1
}
finally {
    if ($ownsLock) { $setupLock.ReleaseMutex() }
    $setupLock.Dispose()
}
