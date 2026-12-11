#Requires -Version 5.1
<#
.SYNOPSIS
    安全清理/回滚第二桌面辅助项（RDP 凭据、可选移除本地账户）。
    默认仅打印将执行的操作，需显式传入 -ConfirmExecute 才会修改系统。
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$Username,
    [string]$RdpHost = "127.0.0.2",
    [switch]$RemoveLocalUser,
    [switch]$ConfirmExecute
)

Set-StrictMode -Version Latest

if (-not $ConfirmExecute) {
    Write-Host "[预览模式] 将对账户 [$Username] 执行以下清理（加 -ConfirmExecute 才会真实执行）：" -ForegroundColor Yellow
    Write-Host "  1. 删除凭据管理器中的 TERMSRV/$RdpHost"
    if ($RemoveLocalUser) {
        Write-Host "  2. 删除本地账户 $Username（不会自动删除 C:\Users\$Username 文件夹，防止误删数据）" -ForegroundColor Red
    }
    exit 0
}

& cmdkey.exe /delete:"TERMSRV/$RdpHost" 2>$null | Out-Null
if ($RemoveLocalUser) {
    Remove-LocalUser -Name $Username -ErrorAction SilentlyContinue
}
Write-Host "清理完成。若此前使用了第三方多会话组件，请对照其上游仓库卸载指引恢复。" -ForegroundColor Green
