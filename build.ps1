$ErrorActionPreference='Stop'
Set-Location -LiteralPath $PSScriptRoot
$py=Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if(-not(Test-Path -LiteralPath $py)){throw 'Create .venv with Python 3.12 and install requirements.txt first.'}
& $py -m PyInstaller --noconfirm --clean --onedir --windowed --name SpeakFix --icon speakfix.ico --collect-all vosk --collect-all _sounddevice_data --hidden-import _sounddevice main.py
if($LASTEXITCODE -ne 0){throw 'PyInstaller build failed'}
& $py -B package.py
if($LASTEXITCODE -ne 0){throw 'Package assembly failed'}
