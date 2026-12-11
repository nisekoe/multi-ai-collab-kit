#Requires -Version 5.1
<#
.SYNOPSIS
    Windows 第二交互前台桌面配置助手（独立本地账户 + 家庭版组策略组件 + RDP 策略 + 只读体检 + .rdp 生成）。
.DESCRIPTION
    为 multi-ai-collab-kit 的浏览器桥接扩展准备独立、不抢焦点的第二桌面环境。
    仅使用 Windows 标准账户、DISM 自带组件与标准 RDP 策略；所有操作透明可读，支持 -DryRun 干跑预览，不写入任何硬编码个人账号或密码。
.EXAMPLE
    # 先只读体检当前 Windows 版本、远程桌面开关与会话策略状态
    .\setup_second_desktop.ps1 -CheckOnly

    # 干跑预览创建第二账户与写入配置（不改系统）
    .\setup_second_desktop.ps1 -Username "ai_desk" -ConfigurePolicies -GenerateRdp ".\second_desktop.rdp" -DryRun

    # 正式执行（请以管理员身份运行 PowerShell；Windows 家庭版可额外加 -InstallHomeGpedit）
    .\setup_second_desktop.ps1 -Username "ai_desk" -ConfigurePolicies -GenerateRdp ".\second_desktop.rdp"
#>
[CmdletBinding()]
param(
    [string]$Username = "ai_desk",
    [string]$RdpHost = "127.0.0.2",
    [int]$Width = 1920,
    [int]$Height = 1080,
    [int]$ScaleFactor = 100,
    [switch]$AddToAdministrators,
    [switch]$SaveCredential,
    [switch]$ConfigurePolicies,
    [switch]$InstallHomeGpedit,
    [switch]$EnableHighRefreshGpu,
    [string]$GenerateRdp = "",
    [switch]$CheckOnly,
    [switch]$DryRun
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

function Test-IsAdmin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    $p = New-Object Security.Principal.WindowsPrincipal($id)
    return $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Get-RdpEnvInfo {
    $os = Get-ItemProperty -Path "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion" -ErrorAction SilentlyContinue
    $edition = if ($os -and $os.EditionID) { $os.EditionID } else { "Unknown" }
    $displayVer = if ($os -and $os.DisplayVersion) { $os.DisplayVersion } else { "" }
    $dll = Join-Path $env:SystemRoot "System32\termsrv.dll"
    $ver = ""
    if (Test-Path $dll) {
        $info = (Get-Item $dll).VersionInfo
        $ver = "$($info.ProductMajorPart).$($info.ProductMinorPart).$($info.ProductBuildPart).$($info.ProductPrivatePart)"
    }
    $deny = (Get-ItemProperty -Path "HKLM:\SYSTEM\CurrentControlSet\Control\Terminal Server" -Name fDenyTSConnections -ErrorAction SilentlyContinue).fDenyTSConnections
    $single = (Get-ItemProperty -Path "HKLM:\SYSTEM\CurrentControlSet\Control\Terminal Server" -Name fSingleSessionPerUser -ErrorAction SilentlyContinue).fSingleSessionPerUser
    $hasGpedit = Test-Path (Join-Path $env:SystemRoot "System32\gpedit.msc")

    return [PSCustomObject]@{
        Edition = "$edition $displayVer".Trim()
        TermsrvVersion = $ver
        HasGpedit = $hasGpedit
        RdpEnabled = ($deny -eq 0)
        SingleSessionPerUser = $single
    }
}

function Invoke-Step {
    param([string]$Desc, [scriptblock]$Action)
    if ($DryRun) {
        Write-Host "[DryRun] $Desc" -ForegroundColor Cyan
    } else {
        Write-Host "[Exec]   $Desc" -ForegroundColor Green
        & $Action
    }
}

Write-Host "=== Windows 第二桌面环境只读体检 ===" -ForegroundColor Yellow
$diag = Get-RdpEnvInfo
Write-Host "  Windows 版本           : $($diag.Edition)"
Write-Host "  termsrv.dll 版本       : $($diag.TermsrvVersion)"
Write-Host "  本地组策略 gpedit.msc  : $(if ($diag.HasGpedit) { '已安装' } else { '未安装（家庭版可加 -InstallHomeGpedit 补装）' })"
Write-Host "  远程桌面已开启         : $($diag.RdpEnabled)"
Write-Host "  单会话策略(0=不限制)   : $($diag.SingleSessionPerUser)"

if ($CheckOnly) {
    exit 0
}

if (-not $DryRun -and -not (Test-IsAdmin)) {
    Write-Error "修改本地账户、注册表与组策略需要以管理员身份运行 PowerShell（或加 -DryRun 仅预览）。"
    exit 2
}

if ($Username -notmatch '^[A-Za-z0-9_.-]{1,20}$') {
    Write-Error "用户名不合法（建议使用 1-20 位纯英文/数字，避免中文路径导致 Sunshine 等工具异常）：$Username"
    exit 2
}

$plainPwd = $null
if (-not $DryRun) {
    $exists = [bool](Get-LocalUser -Name $Username -ErrorAction SilentlyContinue)
    if (-not $exists) {
        $secPwd = Read-Host "请为新建本地账户 [$Username] 输入密码（不会明文保存进脚本）" -AsSecureString
        $secPwd2 = Read-Host "请再次确认密码" -AsSecureString
        $b1 = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secPwd)
        $b2 = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secPwd2)
        try {
            $p1 = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($b1)
            $p2 = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($b2)
            if (-not $p1 -or $p1 -ne $p2) {
                Write-Error "两次输入的密码为空或不一致，已中止。"
                exit 2
            }
            $plainPwd = $p1
        } finally {
            [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b1)
            [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($b2)
        }
        Invoke-Step "创建本地账户 $Username（密码永不过期）" {
            New-LocalUser -Name $Username -Password $secPwd -PasswordNeverExpires -AccountNeverExpires | Out-Null
        }
    } else {
        Write-Host "[Skip]   本地账户 $Username 已存在，跳过创建。" -ForegroundColor DarkGray
    }
} else {
    Write-Host "[DryRun] 若本地账户 $Username 不存在则创建（密码永不过期）" -ForegroundColor Cyan
}

Invoke-Step "将 $Username 加入 Remote Desktop Users 组" {
    try { Add-LocalGroupMember -Group "Remote Desktop Users" -Member $Username -ErrorAction Stop } catch {}
}

if ($AddToAdministrators) {
    Invoke-Step "将 $Username 加入 Administrators 组" {
        try { Add-LocalGroupMember -Group "Administrators" -Member $Username -ErrorAction Stop } catch {}
    }
}

if ($InstallHomeGpedit) {
    Invoke-Step "为 Windows 家庭版补充安装本地组策略组件（DISM）" {
        $pkgs = Get-ChildItem "$env:SystemRoot\servicing\Packages" -Filter "Microsoft-Windows-GroupPolicy-Client*.mum"
        foreach ($pkg in $pkgs) {
            & dism.exe /online /norestart /add-package:"$($pkg.FullName)" | Out-Null
        }
    }
}

if ($ConfigurePolicies) {
    Invoke-Step "开启远程桌面并配置多用户并发策略（fDenyTSConnections=0 / fSingleSessionPerUser=0 / MaxInstanceCount=999999）" {
        $ts = "HKLM:\SYSTEM\CurrentControlSet\Control\Terminal Server"
        Set-ItemProperty -Path $ts -Name "fDenyTSConnections" -Type DWord -Value 0
        Set-ItemProperty -Path $ts -Name "fSingleSessionPerUser" -Type DWord -Value 0

        $pol = "HKLM:\SOFTWARE\Policies\Microsoft\Windows NT\Terminal Services"
        if (-not (Test-Path $pol)) { New-Item -Path $pol -Force | Out-Null }
        New-ItemProperty -Path $pol -Name "fDenyTSConnections" -PropertyType DWord -Value 0 -Force | Out-Null
        New-ItemProperty -Path $pol -Name "fSingleSessionPerUser" -PropertyType DWord -Value 0 -Force | Out-Null
        New-ItemProperty -Path $pol -Name "MaxInstanceCount" -PropertyType DWord -Value 999999 -Force | Out-Null
    }
}

if ($EnableHighRefreshGpu) {
    Invoke-Step "写入虚拟屏高刷与 GPU 硬件编码注册表（DWMFRAMEINTERVAL=8 / bEnumerateHWBeforeSW=1）" {
        $ws = "HKLM:\SYSTEM\CurrentControlSet\Control\Terminal Server\WinStations"
        New-ItemProperty -Path $ws -Name "DWMFRAMEINTERVAL" -PropertyType DWord -Value 8 -Force | Out-Null
        $pol = "HKLM:\SOFTWARE\Policies\Microsoft\Windows NT\Terminal Services"
        if (-not (Test-Path $pol)) { New-Item -Path $pol -Force | Out-Null }
        New-ItemProperty -Path $pol -Name "bEnumerateHWBeforeSW" -PropertyType DWord -Value 1 -Force | Out-Null
    }
}

if ($SaveCredential -and $plainPwd) {
    Invoke-Step "向 Windows 凭据管理器写入 TERMSRV/$RdpHost（便于一键免密连接）" {
        & cmdkey.exe /generic:"TERMSRV/$RdpHost" /user:"$env:COMPUTERNAME\$Username" /pass:"$plainPwd" | Out-Null
    }
}

if ($GenerateRdp) {
    $rdpContent = @"
screen mode id:i:1
desktopwidth:i:$Width
desktopheight:i:$Height
desktopscalefactor:i:$ScaleFactor
smart sizing:i:1
session bpp:i:32
full address:s:$RdpHost
username:s:$env:COMPUTERNAME\$Username
audiomode:i:2
redirectclipboard:i:1
"@
    Invoke-Step "生成一键启动文件 $GenerateRdp" {
        $parent = Split-Path -Parent $GenerateRdp
        if ($parent -and -not (Test-Path $parent)) { New-Item -ItemType Directory -Path $parent -Force | Out-Null }
        Set-Content -Path $GenerateRdp -Value $rdpContent -Encoding UTF8
    }
}

Write-Host "`n下一步：请对照 README.md 的上游来源导航核对多会话 RDP 环境，随后双击生成的 .rdp 文件连入 $RdpHost。" -ForegroundColor Cyan
