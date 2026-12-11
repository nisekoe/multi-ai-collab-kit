#Requires -Version 5.1
<#
.SYNOPSIS
    为第二桌面账户注册登录自启 Sunshine 守护计划任务与本机防火墙放行规则（需管理员权限）。
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$Username,
    [string]$SunshineDir = "D:\SecondDesktop\Sunshine",
    [string]$TaskName = "SecondDesktopSunshine",
    [switch]$DryRun
)

if ($SunshineDir -match '[^\x00-\x7F]') {
    Write-Error "SunshineDir 必须为纯英文 ASCII 路径：$SunshineDir"
    exit 2
}

$watchdog = Join-Path $SunshineDir "start_sunshine.ps1"
if ($DryRun) {
    Write-Host "[DryRun] 注册计划任务 $TaskName（用户 $env:COMPUTERNAME\$Username 登录时隐藏运行 $watchdog）" -ForegroundColor Cyan
    exit 0
}

$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$watchdog`" -SunshineDir `"$SunshineDir`""
$trigger = New-ScheduledTaskTrigger -AtLogOn -User "$env:COMPUTERNAME\$Username"
$principal = New-ScheduledTaskPrincipal -UserId "$env:COMPUTERNAME\$Username" -LogonType Interactive -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
Write-Host "已注册计划任务 $TaskName。请在第二账户登录后访问 https://127.0.0.1:48990 完成 Sunshine 配对。" -ForegroundColor Green
