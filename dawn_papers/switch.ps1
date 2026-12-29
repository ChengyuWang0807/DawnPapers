# 用外部 Windows PowerShell 脱离正在替换的 Python 和程序目录，只在更新时启动。
$ErrorActionPreference = 'Stop'
$job = [Console]::In.ReadToEnd() | ConvertFrom-Json
$root = [IO.Path]::GetFullPath($job.root)
$work = [IO.Path]::GetFullPath($job.work)
$parentPath = [IO.Path]::GetDirectoryName($root)
if ([IO.Path]::GetDirectoryName($work) -ne $parentPath -or
    [IO.Path]::GetFileName($work) -notmatch '^\.dawn-update-[a-z0-9_]{8}$' -or
    $job.manifest -notmatch '^[a-f0-9]{64}$' -or
    [IO.Path]::GetFullPath((Get-Location).Path) -ne $parentPath) { exit 2 }
$stage = [IO.Path]::Combine($work, 'new')
$backup = $root + '.backup-' + $job.previous + '-' + [Guid]::NewGuid().ToString('N').Substring(0,8)
$lockFile = [IO.Path]::Combine($job.config, 'switch.lock')

function Save-UpgradeResult([string]$Code) {
    $temp = $job.result + '.tmp'
    [IO.File]::WriteAllText($temp, "$Code $($job.previous) $($job.target)", [Text.Encoding]::ASCII)
    if ([IO.File]::Exists($job.result)) {
        [IO.File]::Replace($temp, $job.result, [NullString]::Value)
    } else {
        [IO.File]::Move($temp, $job.result)
    }
}

function Move-ProgramFolder([string]$Source, [string]$Destination) {
    for ($attempt = 0; ; $attempt++) {
        try {
            [IO.Directory]::Move($Source, $Destination)
            return
        } catch {
            if ($attempt -ge 24 -or [IO.Directory]::Exists($Destination)) { throw }
            Start-Sleep -Milliseconds 200
        }
    }
}

function Invoke-DesktopControl([string]$Operation) {
    $entry = switch ($Operation) {
        'stop' { "dawn_papers.upgrader --stop $([int]$job.port)" }
        'restart' { "dawn_papers.desktop --restart $([int]$job.port)" }
        'discard' { "dawn_papers.upgrader --discard $([IO.Path]::GetFileName($work)) $($job.manifest)" }
    }
    $start = New-Object System.Diagnostics.ProcessStartInfo
    $start.FileName = [IO.Path]::Combine($root, 'runtime\python.exe')
    $start.Arguments = "-E -B -X utf8 -m $entry"
    $start.WorkingDirectory = $root
    $start.UseShellExecute = $false
    $start.CreateNoWindow = $true
    $process = [Diagnostics.Process]::Start($start)
    try {
        $process.WaitForExit()
        if ($process.ExitCode -ne 0) { throw 'Desktop verification failed' }
    } finally {
        $process.Dispose()
    }
}

$gate = [IO.File]::Open($lockFile, 'OpenOrCreate', 'ReadWrite', 'None')
try {
    Save-UpgradeResult 'restarting'
    try {
        Invoke-DesktopControl 'stop'
    } catch {
        Save-UpgradeResult 'busy'
        exit 1
    }
    $moved = $false
    $swapped = $false
    try {
        Move-ProgramFolder $root $backup
        $moved = $true
        Move-ProgramFolder $stage $root
        $swapped = $true
        Invoke-DesktopControl 'restart'
    } catch {
        # 只有本次移动过的目录可以复位。绝不替换其他进程新建的同名目录。
        try {
            if ($swapped) { Move-ProgramFolder $root $stage }
            if ($moved) { Move-ProgramFolder $backup $root }
        } catch {
            Save-UpgradeResult 'restore'
            exit 1
        }
        try {
            Invoke-DesktopControl 'restart'
        } catch {
            Save-UpgradeResult 'offline'
            exit 1
        }
        if ($swapped) { Save-UpgradeResult 'rollback' } else { Save-UpgradeResult 'locked' }
        try { Invoke-DesktopControl 'discard' } catch { }
        exit 1
    }
    Save-UpgradeResult 'done'
} finally {
    $gate.Dispose()
    # 成功时暂存区为空。失败时保留无法确认的文件，绝不删除程序或备份。
    if ([IO.Directory]::Exists($work) -and ![IO.Directory]::GetFileSystemEntries($work).Length) {
        [IO.Directory]::Delete($work)
    }
}
