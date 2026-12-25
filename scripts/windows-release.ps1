# Version and opt-in Authenticode policy shared by the native and Inno builds.
function Get-EasyFormatVersion([string]$Root) {
    $file = Join-Path $Root 'desktop_ui/release.json'
    $value = (Get-Content -LiteralPath $file -Raw -Encoding utf8 | ConvertFrom-Json).version
    if ($value -isnot [string] -or $value -cnotmatch '^[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}\z' -or
            ($value.Split('.') | Where-Object { [int]$_ -gt 65535 })) {
        throw 'desktop_ui/release.json 需要三段式 Windows 版本号。'
    }
    return $value
}

function Assert-EasyFormatVersion([string]$Bundle, [string]$Expected) {
    $info = (Get-Item -LiteralPath (Join-Path $Bundle 'EasyFormat.exe')).VersionInfo
    if ($info.ProductName -cne 'EasyFormat' -or $info.ProductVersion -cne "$Expected.0" -or
        $info.FileVersion -cne "$Expected.0" -or (Get-EasyFormatVersion (Join-Path $Bundle '_internal')) -cne $Expected) {
        throw '主程序、内置版本信息和发布版本不一致。'
    }
    foreach ($name in 'CHANGELOG.md', 'desktop_ui/locales/en/updates.json',
             'licenses/LICENSE', 'licenses/THIRD_PARTY.md', 'licenses/components.json') {
        $path = Join-Path $Bundle "_internal/$name"
        if (!(Test-Path -LiteralPath $path -PathType Leaf) -or !(Get-Item -LiteralPath $path).Length) {
            throw "缺少更新记录、翻译或许可文件。$name"
        }
    }
}

function Get-EasyFormatSigner([string]$Thumbprint, [string]$Timestamp) {
    if (!$Thumbprint -and !$Timestamp) { return }
    if ($Thumbprint -cnotmatch '^[A-Fa-f0-9]{40}\z' -or
        $Timestamp -cnotmatch '^https?://[a-zA-Z0-9.-]+(:[0-9]+)?(/[a-zA-Z0-9._/-]*)?\z' -or
        ![Uri]::IsWellFormedUriString($Timestamp, [UriKind]::Absolute)) {
        throw '请同时指定 40 位证书指纹和受信任的 RFC 3161 时间戳服务 URL。'
    }
    $cert = Get-Item -LiteralPath "Cert:\CurrentUser\My\$Thumbprint" -ErrorAction Stop
    $now = Get-Date
    $usage = $cert.Extensions | Where-Object { $_.Oid.Value -eq '2.5.29.37' } |
        ForEach-Object { $_.EnhancedKeyUsages.Value }
    if (!$cert.HasPrivateKey -or $cert.NotBefore -gt $now -or $cert.NotAfter -lt $now -or
        $usage -notcontains '1.3.6.1.5.5.7.3.3') {
        throw '请选择当前用户证书存储中带私钥的有效代码签名证书。'
    }
    $sdk = Join-Path ([Environment]::GetFolderPath('ProgramFilesX86')) 'Windows Kits/10/bin'
    $tool = Get-ChildItem -LiteralPath $sdk -Directory |
        Where-Object { $_.Name -match '^\d+\.\d+\.\d+\.\d+$' } |
        Sort-Object { [version]$_.Name } -Descending |
        ForEach-Object { Join-Path $_.FullName 'x64/signtool.exe' } |
        Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
    if (!$tool) { throw '缺少 Windows SDK x64 SignTool。' }
    return @{
        Tool = $tool
        Thumbprint = $cert.Thumbprint
        Arguments = @('sign', '/s', 'My', '/sha1', $cert.Thumbprint, '/fd', 'SHA256',
                      '/tr', $Timestamp, '/td', 'SHA256')
    }
}

function Assert-EasyFormatSignature([string]$File, [hashtable]$Signer) {
    & $Signer.Tool verify /pa /all /tw $File
    if ($LASTEXITCODE -ne 0) { throw "Authenticode 或时间戳验证失败。$File" }
    $result = Get-AuthenticodeSignature -LiteralPath $File
    if ($result.Status -ne 'Valid' -or !$result.TimeStamperCertificate -or
        $result.SignerCertificate.Thumbprint -ne $Signer.Thumbprint) {
        throw "签名证书、时间戳或信任链与发布要求不符。$File"
    }
}
