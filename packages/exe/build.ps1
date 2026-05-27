param(
    [switch]$Clean
)

$ErrorActionPreference = "Stop"

$repoRoot = Resolve-Path (Join-Path $PSScriptRoot "..\..")
$exeRoot = Resolve-Path $PSScriptRoot
$distDir = Join-Path $exeRoot "dist"
$workDir = Join-Path $exeRoot "build"
$specDir = $exeRoot

if ($Clean) {
    Remove-Item -Recurse -Force $distDir, $workDir -ErrorAction SilentlyContinue
}

try {
    py -3.13 -m PyInstaller --version | Out-Null
}
catch {
    throw "PyInstaller is not installed. Run: py -3.13 -m pip install pyinstaller"
}

$paths = @(
    $repoRoot
    (Join-Path $repoRoot "packages\core\src")
)

$addData = @(
    (Join-Path $repoRoot "prompts") + ";prompts"
    (Join-Path $repoRoot "README.md") + ";."
    (Join-Path $repoRoot "projects\README.md") + ";projects"
)

$args = @(
    "--noconsole"
    "--clean"
    "--name", "SubtitlePipeline"
    "--distpath", $distDir
    "--workpath", $workDir
    "--specpath", $specDir
)

foreach ($path in $paths) {
    $args += "--paths"
    $args += $path
}

foreach ($data in $addData) {
    $args += "--add-data"
    $args += $data
}

$args += (Join-Path $repoRoot "packages\exe\src\subtitle_pipeline_exe\__main__.py")

Push-Location $repoRoot
try {
    py -3.13 -m PyInstaller @args
}
finally {
    Pop-Location
}
