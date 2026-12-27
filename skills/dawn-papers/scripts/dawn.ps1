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
# 相对配置和导入路径以调用位置为准。隔离模式排除当前目录，只从指定程序目录加载。
$entry = 'import sys; sys.path.insert(0, sys.argv.pop(1)); from dawn_papers.cli import main; sys.exit(main())'
& $python -E -I -B -X utf8 -c $entry $project @args
exit $LASTEXITCODE
