# 以脚本所在目录为起点。正式安装的轻量入口只保存程序所在目录。
$ErrorActionPreference = "Stop"
$skill = Split-Path -Parent $PSScriptRoot
$location = Join-Path $skill "application.txt"
if (Test-Path -LiteralPath $location -PathType Leaf) {
    $project = (Get-Content -LiteralPath $location -Encoding UTF8 -Raw).Trim()
} else {
    $project = Split-Path -Parent (Split-Path -Parent $skill)
}
$python = Join-Path $project "runtime\python.exe"
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    $python = Join-Path $project ".venv\Scripts\python.exe"
}
if (-not (Test-Path -LiteralPath $python -PathType Leaf) -or
        -not (Test-Path -LiteralPath (Join-Path $project "dawn_papers\cli.py") -PathType Leaf)) {
    throw "没有找到朝闻道运行目录。请在解压后的程序中重新连接对话入口。"
}
Push-Location -LiteralPath $project
try {
    & $python -E -B -X utf8 -m dawn_papers.cli @args
    $code = $LASTEXITCODE
} finally { Pop-Location }
exit $code
