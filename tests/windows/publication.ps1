#requires -Version 7.4
# 配布取得・ファイル生成・検査用プロセスは使わない。
using namespace System.IO
using namespace System.IO.Compression
using namespace System.Formats.Tar
using namespace System.Security.Cryptography

$ErrorActionPreference = 'Stop'
$root = Split-Path (Split-Path $PSScriptRoot)
. "$root/.github/check-publication.ps1"

function Assert-Rejected([scriptblock]$Action, [string]$Reason) {
    try { & $Action | Out-Null }
    catch {
        if ($_.Exception.Message -cne $Reason) { throw '想定外の拒否理由です。' }
        return
    }
    throw '拒否条件を見逃しました。'
}

function New-Sample([string[]]$Names, [switch]$Tar) {
    $memory = [MemoryStream]::new()
    try {
        if ($Tar) {
            $gzip = [GZipStream]::new($memory, [CompressionMode]::Compress, $true)
            $writer = [TarWriter]::new($gzip, $true)
            try {
                foreach ($name in $Names) {
                    $entry = [PaxTarEntry]::new([TarEntryType]::RegularFile, $name)
                    $entry.DataStream = [MemoryStream]::new([byte[]](7, 8, 9))
                    try { $writer.WriteEntry($entry) } finally { $entry.DataStream.Dispose() }
                }
            } finally {
                $writer.Dispose()
                $gzip.Dispose()
            }
        } else {
            $zip = [ZipArchive]::new($memory, [ZipArchiveMode]::Create, $true)
            try {
                foreach ($name in $Names) {
                    $part = $zip.CreateEntry($name).Open()
                    try { $part.Write([byte[]](7, 8, 9)) } finally { $part.Dispose() }
                }
            } finally { $zip.Dispose() }
        }
        return ,$memory.ToArray()
    } finally { $memory.Dispose() }
}

function Get-ReleaseBytes { return ,$sample }

foreach ($member in 'gitleaks.exe','fixture/cargo-deny.exe') {
    $tar = $member.EndsWith('cargo-deny.exe')
    $sample = New-Sample @('README', $member) -Tar:$tar
    $sha = [Convert]::ToHexString([SHA256]::HashData($sample))
    $content = Get-VerifiedProgram 'fixture' $sample.Length $sha $member
    if (($content -join ',') -cne '7,8,9') { throw '許可したメンバーの内容が異なります。' }
    Assert-Rejected { Get-VerifiedProgram 'fixture' $sample.Length ('0' * 64) $member } '配布物の SHA-256 が一致しません。'
    Assert-Rejected { Get-VerifiedProgram 'fixture' ($sample.Length + 1) $sha $member } '配布物のバイト数が一致しません。'
    foreach ($names in @('../' + $member), @($member, $member)) {
        $sample = New-Sample $names -Tar:$tar
        $sha = [Convert]::ToHexString([SHA256]::HashData($sample))
        Assert-Rejected { Get-VerifiedProgram 'fixture' $sample.Length $sha $member } '配布物の対象メンバーを一意に取得できません。'
    }
}
'PASS: ZIP と tar.gz の単一対象、SHA-256 不一致、長さ違い、欠落、重複'

$gitDir = 'C:\Tools\Git\cmd'
& {
    function Get-Command { $fixture }
    $fixture = $null
    $message = 'PATH に信頼できる Git for Windows の git.exe が必要です。'
    Assert-Rejected { Get-GitDirectory } $message
    $version = @{ProductName='Git'; OriginalFilename='git.exe'; ProductVersion='2.51.0.windows.2'}
    $fixture = @{Source="$gitDir\git.exe"; FileVersionInfo=$version}
    if ((Get-GitDirectory) -cne $gitDir) { throw 'Git の実行先が違います。' }
    $version.ProductVersion = '2.51.0'
    Assert-Rejected { Get-GitDirectory } $message
}
& {
    function Get-Item([string]$LiteralPath, [switch]$Force) {
        @{FullName=$LiteralPath; LinkType=$null; PSIsContainer=$true; Attributes=$attributes}
    }
    function Get-ChildItem([string]$LiteralPath, [switch]$Force) { if ($occupied -and $Force) { 'hidden' } }
    $attributes = [FileAttributes]::Directory
    $occupied = $false
    $work = 'C:\sample'
    $cache = 'C:\sample-temp\cargo'
    Assert-EmptyCargoHome $cache $work
    $alternate = 'C:/sample-temp/[cargo]/'
    Assert-EmptyCargoHome $alternate $work
    if ((Format-CargoHome $alternate) -cne 'C:\sample-temp\[cargo]') { throw 'Cargo の検査先が違います。' }
    foreach ($bad in '', 'cargo', 'C:cargo', 'C:/', $work, 'C:/SAMPLE/', 'c:/sample/cargo/',
             "$work\cargo", "$work\..\cargo") {
        Assert-Rejected { Assert-EmptyCargoHome $bad $work } '作業ツリーの外に検査専用の CARGO_HOME が必要です。'
    }
    $occupied = $true
    Assert-Rejected { Assert-EmptyCargoHome $cache $work } '空の CARGO_HOME が必要です。'
    $attributes = [FileAttributes]::ReparsePoint
    Assert-Rejected { Assert-EmptyCargoHome $cache $work } 'リンクや別名は指定できません。'
}
$child = New-CheckStart deny @('check') $gitDir
$plain = New-CheckStart scan @('dir') ''
$settings = @{GIT_CONFIG_NOSYSTEM='1'; GIT_CONFIG_GLOBAL='NUL'; GIT_TERMINAL_PROMPT='0'; GIT_ALLOW_PROTOCOL='https'}
foreach ($key in $settings.Keys) {
    if ($child.Environment[$key] -cne $settings[$key] -or $plain.Environment.ContainsKey($key)) {
        throw 'Git の設定が検査先と一致しません。'
    }
}
if (!$child.Environment['PATH'].StartsWith("$gitDir;") -or $child.Environment.ContainsKey('GIT_ASKPASS')) {
    throw 'Git の探索順または認証の隔離が違います。'
}

function Invoke-Check([string]$Program, [string[]]$Arguments, [string]$Stage, [string]$GitDirectory) {
    if (($Program -ceq 'deny') -ne ($GitDirectory -ceq $gitDir)) { throw 'Git の引き渡し先が違います。' }
    $calls.Add("$Program $($Arguments -join ' ')")
    if ($calls.Count -eq $failAt) { throw '架空の検査失敗' }
}

$manifests = @(Get-RustManifests)
$actual = @('server/Cargo.toml') + @(Resolve-Path "$root/crates/*/Cargo.toml" -Relative -RelativeBasePath $root |
    ForEach-Object { $_.Replace('\','/').Substring(2) } | Sort-Object)
if ($actual.Count -lt 2 -or (Compare-Object $actual $manifests -CaseSensitive)) { throw '対象漏れ' }
$want = @('scan dir . --redact --no-banner')
foreach ($manifest in $manifests) {
    $want += "deny --config .github/deny.toml --locked --manifest-path $manifest check advisories licenses sources"
}
$want += 'node npm-cli.js --prefix web run check:dependencies'
$calls = [Collections.Generic.List[string]]::new()
$failAt = 0
Invoke-Checks scan deny $manifests node npm-cli.js $gitDir
if (($want -join [char]10) -cne ($calls -join [char]10)) { throw '順序または検査項目が違います。' }
foreach ($failAt in 1, 2, $want.Count) {
    $calls = [Collections.Generic.List[string]]::new()
    Assert-Rejected { Invoke-Checks scan deny $manifests node npm-cli.js $gitDir } '架空の検査失敗'
    if ($calls.Count -ne $failAt) { throw '失敗後にも検査を実行しました。' }
}
"PASS: サーバーと全クレート $($manifests.Count) 件、秘密情報と Web の検査順、各経路の失敗時停止"

$dll = 'C:\Tools\VC\Redist\MSVC\14.44.35112\x64\Microsoft.VC143.CRT\vcruntime140.dll'
Assert-VcRuntimePath $dll
foreach ($invalid in '', $dll.Substring(3), "\\host\share\$dll", $dll.Replace('x64','x86'),
         $dll.Replace('Tools','..'), $dll.Replace('Tools','*'), ($dll + ':stream'), "$dll.bak") {
    Assert-Rejected { Assert-VcRuntimePath $invalid } 'Redist の絶対パスが必要です。'
}
$entry = @{ FullName=$dll; PSIsContainer=$false; Attributes=[FileAttributes]::Normal; LinkType=$null }
Assert-LocalItem $entry $dll $false
$entry.LinkType = 'HardLink'
Assert-Rejected { Assert-LocalItem $entry $dll $false } 'リンクや別名は指定できません。'
$parent = @{ FullName='C:\Tools'; PSIsContainer=$true; Attributes=[FileAttributes]::ReparsePoint }
Assert-Rejected { Assert-LocalItem $parent 'C:\Tools' $true } 'リンクや別名は指定できません。'
$pin = 'D5E4D9A3E835FA679450145D6A7D94E36573A509317111904D9B3712C30D9066'
Assert-VcRuntimeImage 124544 Amd64 $pin
$errorText = '固定した x64 ランタイムと一致しません。'
Assert-Rejected { Assert-VcRuntimeImage 124544 I386 $pin } $errorText
Assert-Rejected { Assert-VcRuntimeImage 124543 Amd64 $pin } $errorText
Assert-Rejected { Assert-VcRuntimeImage 124544 Amd64 ('0' * 64) } $errorText
"PASS: VC++ ランタイムの指定先、リンク、アーキテクチャ、サイズと SHA-256"
