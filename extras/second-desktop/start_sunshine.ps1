# 便携版 Sunshine 守护启动脚本（防网页点重启后进程退出不复活）
# 重要：Sunshine 安装目录必须使用纯英文 ASCII 路径（如 D:\SecondDesktop\Sunshine），
# 含中文路径会导致 OpenSSL 读取证书失败（HTTPS 48990 拒绝连接）！
[CmdletBinding()]
param(
    [string]$SunshineDir = "D:\SecondDesktop\Sunshine"
)

if ($SunshineDir -match '[^\x00-\x7F]') {
    Write-Error "检测到非 ASCII（中文/特殊字符）路径：$SunshineDir 。请将便携版 Sunshine 放到纯英文路径后再运行！"
    exit 2
}

$exe = Join-Path $SunshineDir "sunshine.exe"
$conf = Join-Path $SunshineDir "config\sunshine.conf"
$out = Join-Path $SunshineDir "stdout.txt"
$err = Join-Path $SunshineDir "stderr.txt"

if (-not (Test-Path $exe)) {
    Write-Error "未找到 $exe，请先下载官方便携版 Sunshine 并解压到 $SunshineDir"
    exit 2
}

Set-Location -LiteralPath $SunshineDir
while ($true) {
    if (-not (Get-Process -Name sunshine -ErrorAction SilentlyContinue)) {
        $p = Start-Process -FilePath $exe -ArgumentList $conf -WorkingDirectory $SunshineDir -WindowStyle Hidden -RedirectStandardOutput $out -RedirectStandardError $err -PassThru
        $p.WaitForExit()
    }
    Start-Sleep -Seconds 2
}
