# Build AIKB 2.0.0-rc.8 for Windows x64. 
# Usage, from the top folder of this repository on Windows:
#   powershell -ExecutionPolicy Bypass -File packaging\windows\build.ps1 -Python <path to python.exe with pyinstaller + pywebview> [-Iscc <path to ISCC.exe>]
param(
  [Parameter(Mandatory = $true)][string]$Python,
  [string]$Iscc = "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
  [switch]$SetupX64
)
$ErrorActionPreference = "Stop"
$GitTag = "v2.56.1.windows.2"
$GitVersion = "2.56.1.2"
$GitHash = "e9a9cad9be796c049d2bf709aadb728d85615011675b8e0c67548bda66f30d28"
$Rc = (Resolve-Path "$PSScriptRoot\..\..").Path
$env:AIKB_RC_ROOT = $Rc
Push-Location $PSScriptRoot
try {
  & $Python -c "import numpy, onnxruntime, tokenizers, truststore"; if ($LASTEXITCODE) { throw "Install packaging/requirements-semantic.txt in the build venv" }
  & $Python -m PyInstaller --noconfirm --clean --distpath dist --workpath build AIKB-windows.spec; if ($LASTEXITCODE) { throw "pyinstaller failed" }
  & $Python -B ..\licenses.py build\AIKB-windows dist\AIKB\_internal\LICENSES.txt; if ($LASTEXITCODE) { throw "license texts are incomplete" }
  foreach ($exe in "dist\AIKB\AIKB.exe", "dist\AIKB\aikb-cli.exe") { if (-not (Test-Path $exe)) { throw "missing $exe" } }
  # Git for people who have none: the official MinGit, with Git Credential Manager inside. Pinned by checksum.
  $GitZip = Join-Path $PSScriptRoot "MinGit-$GitVersion-64-bit.zip"
  if (-not (Test-Path $GitZip)) {
    [Net.ServicePointManager]::SecurityProtocol = "Tls12"
    $ProgressPreference = "SilentlyContinue"
    Invoke-WebRequest -UseBasicParsing "https://github.com/git-for-windows/git/releases/download/$GitTag/MinGit-$GitVersion-64-bit.zip" -OutFile $GitZip
  }
  if ((Get-FileHash $GitZip -Algorithm SHA256).Hash -ne $GitHash) { throw "MinGit does not match its checksum" }
  Add-Type -AssemblyName System.IO.Compression.FileSystem
  [IO.Compression.ZipFile]::ExtractToDirectory($GitZip, "$PSScriptRoot\dist\AIKB\git")
  # Trust what Windows trusts, as company networks need. This is the only change to the package.
  & "dist\AIKB\git\cmd\git.exe" config --file "dist\AIKB\git\etc\gitconfig" http.sslBackend schannel; if ($LASTEXITCODE) { throw "the bundled Git was not configured" }
  Copy-Item "$PSScriptRoot\GIT-NOTICE.txt" "dist\AIKB\git\AIKB-NOTICE.txt"
  if (-not (Test-Path "dist\AIKB\git\cmd\git.exe")) { throw "the bundled Git is incomplete" }
  & "dist\AIKB\git\cmd\git.exe" credential-manager --version; if ($LASTEXITCODE) { throw "the bundled sign-in tool does not start" }
  $v = & "dist\AIKB\aikb-cli.exe" --version
  if ($LASTEXITCODE -ne 0 -or ($v | ConvertFrom-Json).version -ne "2.0.0-rc.8") { throw "packaged CLI version check failed" }
  Write-Host "version: $v"
  if (-not (Test-Path $Iscc)) { $Iscc = "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe" }
  $CompilerArgs = @("/DAppVersion=2.0.0-rc.8", "/DSourceDir=$PSScriptRoot\dist\AIKB", "/O$PSScriptRoot\out")
  if ($SetupX64) { $CompilerArgs += "/DAIKB_SETUP_X64=1" }
  & $Iscc @CompilerArgs AIKB.iss; if ($LASTEXITCODE) { throw "iscc failed" }
  Get-FileHash "out\AIKB-Setup-2.0.0-rc.8.exe" -Algorithm SHA256 | ForEach-Object { "$($_.Hash.ToLower())  AIKB-Setup-2.0.0-rc.8.exe" } | Set-Content "out\AIKB-Setup-2.0.0-rc.8.exe.sha256"
  Write-Host "built out\AIKB-Setup-2.0.0-rc.8.exe"
} finally { Pop-Location }
