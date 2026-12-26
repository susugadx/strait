#requires -Version 7.4
# 信頼済みのクリーンな Windows x64 作業ツリーで実行する。Linux 版と同じリリースを使う。
using namespace System.IO
using namespace System.IO.Compression
using namespace System.Formats.Tar
using namespace System.Security.Cryptography

[CmdletBinding(PositionalBinding=$false)]
param([string]$VcRuntime140Path)

function Get-ReleaseBytes([uri]$Url, [int]$Size) {
    $handler = [Net.Http.HttpClientHandler]::new()
    $handler.AllowAutoRedirect = $false
    $handler.UseCookies = $false
    $client = [Net.Http.HttpClient]::new($handler)
    try {
        $client.Timeout = [TimeSpan]::FromMinutes(2)
        $client.MaxResponseContentBufferSize = $Size
        # 一時リンクは再利用せず、資格情報や配布先のクエリも表示しない。
        foreach ($hop in 0, 1) {
            $hosts = if ($hop) { 'release-assets.githubusercontent.com', 'objects.githubusercontent.com' } else { 'github.com' }
            if ($Url.Scheme -ne 'https' -or !$Url.IsDefaultPort -or $Url.UserInfo -or $Url.Fragment -or
                $Url.Host -notin $hosts) { throw '配布先を確認できません。' }
            $response = $client.GetAsync($Url).GetAwaiter().GetResult()
            try {
                if ([int]$response.StatusCode -in 301,302,303,307,308) {
                    $Url = $response.Headers.Location
                    continue
                }
                if (!$response.IsSuccessStatusCode) { throw '配布取得に失敗しました。' }
                return ,$response.Content.ReadAsByteArrayAsync().GetAwaiter().GetResult()
            } finally { $response.Dispose() }
        }
        throw '許可された転送回数を超えました。'
    } finally { $client.Dispose() }
}

function Read-ReleaseMember([byte[]]$Bytes, [string]$Member) {
    $source = [MemoryStream]::new($Bytes, $false)
    $output = [MemoryStream]::new()
    try {
        if ($Member -ceq 'gitleaks.exe') {
            $archive = [ZipArchive]::new($source, [ZipArchiveMode]::Read)
            try {
                $found = @($archive.Entries | Where-Object { $_.FullName -ceq $Member })
                if ($found.Count -ne 1 -or $found[0].Length -le 0 -or $found[0].Length -gt 64MB) {
                    throw 'ZIP の対象が一意でないか長さが不正です。'
                }
                $inputStream = $found[0].Open()
                try { $inputStream.CopyTo($output) } finally { $inputStream.Dispose() }
            } finally { $archive.Dispose() }
        } else {
            $gzip = [GZipStream]::new($source, [CompressionMode]::Decompress)
            $reader = [TarReader]::new($gzip)
            try {
                while ($null -ne ($entry = $reader.GetNextEntry())) {
                    if ($entry.Name -cne $Member) { continue }
                    if ($output.Length -or $entry.EntryType -notin 'RegularFile','V7RegularFile' -or
                        $entry.Length -le 0 -or $entry.Length -gt 64MB) {
                        throw 'tar の対象が一意の通常ファイルではありません。'
                    }
                    $entry.DataStream.CopyTo($output)
                }
            } finally {
                $reader.Dispose()
                $gzip.Dispose()
            }
        }
        if (!$output.Length) { throw '対象の実行ファイルがありません。' }
        return ,$output.ToArray()
    } finally {
        $source.Dispose()
        $output.Dispose()
    }
}

function Get-VerifiedProgram([string]$Url, [int]$Size, [string]$Sha256, [string]$Member) {
    try { $bytes = Get-ReleaseBytes $Url $Size }
    catch { throw '固定配布物の HTTPS 取得に失敗しました。' }
    if ($bytes.Length -ne $Size) { throw '配布物のバイト数が一致しません。' }
    if ([Convert]::ToHexString([SHA256]::HashData($bytes)) -cne $Sha256) { throw '配布物の SHA-256 が一致しません。' }
    try { return ,(Read-ReleaseMember $bytes $Member) }
    catch { throw '配布物の対象メンバーを一意に取得できません。' }
}

function Get-GitDirectory {
    $git = Get-Command git.exe -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (!$git -or $git.FileVersionInfo.ProductName -ine 'Git' -or $git.FileVersionInfo.OriginalFilename -ine 'git.exe' -or
        $git.FileVersionInfo.ProductVersion -notmatch '\.windows\.') {
        throw 'PATH に信頼できる Git for Windows の git.exe が必要です。'
    }
    [Path]::GetDirectoryName($git.Source)
}

function New-CheckStart([string]$Program, [string[]]$Arguments, [string]$GitDirectory) {
    $start = [Diagnostics.ProcessStartInfo]::new($Program)
    $start.WorkingDirectory = $root
    $start.UseShellExecute = $false
    $start.RedirectStandardOutput = $true
    $start.RedirectStandardError = $true
    $start.RedirectStandardInput = $true
    foreach ($argument in $Arguments) { $start.ArgumentList.Add($argument) }
    $start.Environment.Clear()
    foreach ($key in 'SystemRoot','SystemDrive','ComSpec','PATH','PATHEXT','TEMP','TMP','USERPROFILE','LOCALAPPDATA',
                      'APPDATA','ProgramFiles','ProgramFiles(x86)','CARGO_HOME','RUSTUP_HOME') {
        $value = [Environment]::GetEnvironmentVariable($key)
        if ($key -ceq 'CARGO_HOME') { $value = Format-CargoHome $value }
        if ($value) { $start.Environment[$key] = $value }
    }
    if ($GitDirectory) {
        # cargo-deny が公開アドバイザリを取得する Git に既存の認証や設定を渡さない。
        $start.Environment['PATH'] = "$GitDirectory;$($start.Environment['PATH'])"
        $start.Environment['GIT_CONFIG_NOSYSTEM'] = '1'
        $start.Environment['GIT_CONFIG_GLOBAL'] = 'NUL'
        $start.Environment['GIT_TERMINAL_PROMPT'] = '0'
        $start.Environment['GIT_ALLOW_PROTOCOL'] = 'https'
    }
    return $start
}

function Invoke-Check([string]$Program, [string[]]$Arguments, [string]$Stage, [string]$GitDirectory) {
    $start = New-CheckStart $Program $Arguments $GitDirectory
    # 子の診断に候補値や私用パスが入るため、両ストリームを並行して破棄する。
    try {
        $process = [Diagnostics.Process]::Start($start)
        try {
            $process.StandardInput.Close()
            $stdout = $process.StandardOutput.BaseStream.CopyToAsync([Stream]::Null)
            $stderr = $process.StandardError.BaseStream.CopyToAsync([Stream]::Null)
            $process.WaitForExit()
            [Threading.Tasks.Task]::WaitAll(@($stdout, $stderr))
            $code = $process.ExitCode
        } finally { $process.Dispose() }
    } catch { throw "$Stage の起動または結果取得に失敗しました。" }
    if ($code -ne 0) { throw "$Stage が失敗しました（終了値 $code）。" }
    Write-Output "PASS: $Stage"
}

function Invoke-Checks([string]$Leaks, [string]$Deny, [string[]]$Manifests, [string]$Node, [string]$Npm, [string]$GitDirectory) {
    Invoke-Check $Leaks @('dir','.', '--redact','--no-banner') 'Gitleaks'
    $index = 0
    foreach ($manifest in $Manifests) {
        $index++
        Invoke-Check $Deny @('--config','.github/deny.toml','--locked','--manifest-path',$manifest,
                             'check','advisories','licenses','sources') "cargo-deny $index/$($Manifests.Count)" $GitDirectory
    }
    Invoke-Check $Node @($Npm,'--prefix','web','run','check:dependencies') 'Web 依存検査'
}

function Get-RustManifests {
    if (![File]::Exists("$root/server/Cargo.toml")) { throw 'サーバーのマニフェストがありません。' }
    $crates = @(Get-ChildItem -LiteralPath "$root/crates" -Directory -Force |
        Where-Object { [File]::Exists((Join-Path $_.FullName 'Cargo.toml')) } | Sort-Object Name)
    if (!$crates.Count) { throw 'クレートのマニフェストがありません。' }
    'server/Cargo.toml'
    foreach ($crate in $crates) { "crates/$($crate.Name)/Cargo.toml" }
}

function Save-Program($Directory, [string]$Name, [byte[]]$Bytes, $Owned) {
    $path = Join-Path $Directory.FullName $Name
    $file = [File]::Open($path, 'CreateNew', 'Write', 'None')
    try { $file.Write($Bytes) } finally { $file.Dispose() }
    $reader = [File]::Open($path, 'Open', 'Read', 'Read')
    try {
        $digest = [SHA256]::HashData($Bytes)
        $item = Get-Item -LiteralPath $path
        if ($item.LinkType -or ![Linq.Enumerable]::SequenceEqual($digest, [SHA256]::HashData($reader))) {
            throw '保存したファイルが一致しません。'
        }
        $Owned.Add(@{ Path=$path; Created=$item.CreationTimeUtc; Hash=[Convert]::ToHexString($digest); Reader=$reader })
    } catch {
        $reader.Dispose()
        throw
    }
    return $path
}

function Close-Tools($Directory, $Owned) {
    foreach ($item in $Owned) { $item.Reader.Dispose() }
    $current = Get-Item -LiteralPath $Directory.FullName
    if ($current.LinkType -or $current.CreationTimeUtc -ne $Directory.CreationTimeUtc) { throw '一時領域が変わりました。' }
    foreach ($item in $Owned) {
        $file = Get-Item -LiteralPath $item.Path
        if ($file.LinkType -or $file.CreationTimeUtc -ne $item.Created -or
            (Get-FileHash -LiteralPath $item.Path).Hash -cne $item.Hash) { throw '生成物が変わりました。' }
        [File]::Delete($item.Path)
    }
    [Directory]::Delete($current.FullName, $false)
}

function Assert-VcRuntimePath([string]$Path) {
    # 別のドライブや共有への解決が起きる前に、明示した Redist のファイル名だけに絞る。
    if ($Path -notmatch '\A[A-Z]:\\(?:[^\\/:*?"<>|\x00-\x1F]+\\)*VC\\Redist\\MSVC\\14\.[0-9]+\.[0-9]+\\x64\\Microsoft\.VC143\.CRT\\vcruntime140\.dll\z' -or
        $Path -match '[ .]\\|~[0-9]' -or [Management.Automation.WildcardPattern]::ContainsWildcardCharacters($Path)) {
        throw 'Redist の絶対パスが必要です。'
    }
}

function Assert-VcRuntimeImage([long]$Length, [string]$Machine, [string]$Digest) {
    if ($Length -ne 124544 -or $Machine -cne 'Amd64' -or
        $Digest -cne 'D5E4D9A3E835FA679450145D6A7D94E36573A509317111904D9B3712C30D9066') {
        throw '固定した x64 ランタイムと一致しません。'
    }
}

function Assert-LocalItem($Item, [string]$Current, [bool]$Folder) {
    if ($item.LinkType -or ($item.Attributes -band [FileAttributes]::ReparsePoint) -or
        $item.FullName -ine $current -or $item.PSIsContainer -ne $Folder) {
        throw 'リンクや別名は指定できません。'
    }
}

function Format-CargoHome([string]$HomePath) {
    $HomePath.Replace('/','\').TrimEnd('\')
}

function Assert-EmptyCargoHome([string]$HomePath, [string]$Checkout) {
    $HomePath = Format-CargoHome $HomePath
    if ($HomePath -notmatch '\A[A-Z]:\\[^\\/:*?"<>|\x00-\x1F]+(?:\\[^\\/:*?"<>|\x00-\x1F]+)*\z' -or
        $HomePath -match '[ .]\\|[ .]\z|~[0-9]' -or
        $HomePath -ieq $Checkout -or $HomePath.StartsWith("$Checkout\", [StringComparison]::OrdinalIgnoreCase)) {
        throw '作業ツリーの外に検査専用の CARGO_HOME が必要です。'
    }
    Assert-LocalPath $HomePath $true
    if (Get-ChildItem -LiteralPath $HomePath -Force -ErrorAction Stop | Select-Object -First 1) {
        throw '空の CARGO_HOME が必要です。'
    }
}

function Assert-LocalPath([string]$Path, [bool]$Folder) {
    # Redist と検査用 Cargo 領域で、親を含めて配置を確認する。
    $drive = [Path]::GetPathRoot($Path)
    if ([DriveInfo]::new($drive).DriveType -ne 'Fixed' -or [Path]::GetFullPath($Path) -cne $Path) {
        throw 'ローカルの絶対パスが必要です。'
    }
    # 末尾だけでなく、親のジャンクション等もたどらない。
    $current = $drive
    foreach ($part in $Path.Substring($drive.Length).Split('\')) {
        $current = [Path]::Combine($current, $part)
        $item = Get-Item -LiteralPath $current -Force -ErrorAction Stop
        Assert-LocalItem $item $current ($Folder -or $current -cne $Path)
    }
}

function Read-VcRuntime140([string]$Path) {
    Assert-VcRuntimePath $Path
    Assert-LocalPath $Path $false
    $inputFile = [File]::Open($Path, 'Open', 'Read', 'Read')
    try {
        if ($inputFile.Length -ne 124544) { throw '固定した x64 ランタイムと一致しません。' }
        $bytes = [byte[]]::new($inputFile.Length)
        $inputFile.ReadExactly($bytes, 0, $bytes.Length)
        $inputFile.Position = 0
        $pe = [Reflection.PortableExecutable.PEReader]::new($inputFile)
        try {
            Assert-VcRuntimeImage $bytes.Length $pe.PEHeaders.CoffHeader.Machine ([Convert]::ToHexString([SHA256]::HashData($bytes)))
        } finally { $pe.Dispose() }
        return ,$bytes
    } finally { $inputFile.Dispose() }
}


function Invoke-Publication {
    [CmdletBinding(PositionalBinding=$false)]
    param([string]$VcRuntime140Path)
    $runtime = $null
    $ErrorActionPreference = 'Stop'
    $root = Split-Path -Parent $PSScriptRoot
    $phase = '起動条件'
    $owned = [Collections.Generic.List[object]]::new()
    try {
        if (!$IsWindows -or [Runtime.InteropServices.RuntimeInformation]::OSArchitecture -ne 'X64') {
            throw 'Windows x64 が必要です。'
        }
        if ($PSBoundParameters.ContainsKey('VcRuntime140Path')) {
            $phase = 'VC++ ランタイム'
            $runtime = Read-VcRuntime140 $VcRuntime140Path
            $phase = '起動条件'
        }
        $phase = 'Git for Windows'
        $gitDirectory = Get-GitDirectory
        $phase = 'CARGO_HOME（作業ツリー外の空の専用フォルダーが必要）'
        Assert-EmptyCargoHome $env:CARGO_HOME $root
        $phase = '起動条件'
        $manifests = @(Get-RustManifests)
        $node = (Get-Command node.exe -CommandType Application | Select-Object -First 1).Source
        $npm = Join-Path (Split-Path $node) 'node_modules/npm/bin/npm-cli.js'
        if (!$node -or ![File]::Exists($npm)) { throw 'npm 同梱の Node.js が必要です。' }
        $phase = '検査用一時領域'
        $fresh = [Directory]::CreateTempSubdirectory('strait-check-')
        $tools = @{FullName=$fresh.FullName; CreationTimeUtc=$fresh.CreationTimeUtc}
        try {
            if ($fresh.Attributes -band [FileAttributes]::ReparsePoint) { throw '一時領域を確認できません。' }
            $phase = 'Gitleaks'
            $scan = Get-VerifiedProgram 'https://github.com/gitleaks/gitleaks/releases/download/v8.30.1/gitleaks_8.30.1_windows_x64.zip' 8438883 'D29144DEFF3A68AA93CED33DDDF84B7FDC26070ADD4AA0F4513094C8332AFC4E' 'gitleaks.exe'
            $leaks = Save-Program $tools 'gitleaks.exe' $scan $owned
            $phase = 'cargo-deny'
            $release = 'cargo-deny-0.22.3-x86_64-pc-windows-msvc'
            $audit = Get-VerifiedProgram "https://github.com/EmbarkStudios/cargo-deny/releases/download/0.22.3/$release.tar.gz" 4887964 '244CE1116E926A0C16DEC32FFFCAAC92F6580C14768C8609C3BE6861291D724C' "$release/cargo-deny.exe"
            $deny = Save-Program $tools 'cargo-deny.exe' $audit $owned
            if ($null -ne $runtime) {
                $phase = 'VC++ ランタイム'
                $null = Save-Program $tools 'vcruntime140.dll' $runtime $owned
            }
            $phase = '依存と秘密情報の検査'
            Invoke-Checks $leaks $deny $manifests $node $npm $gitDirectory
        } finally {
            try { Close-Tools $tools $owned }
            catch { Write-Warning '一時領域の回収が未完了です。残存物の所有と同一性を確認してください。'; throw '一時領域の回収に失敗しました。' }
        }
    } catch {
        $reason = $_.Exception.Message
        if ($reason -cnotmatch '\A(PATH に信頼できる Git for Windows の git\.exe が必要です|固定配布物の HTTPS 取得に失敗しました|配布物の(バイト数が一致しません| SHA-256 が一致しません|対象メンバーを一意に取得できません)|一時領域の回収に失敗しました|(cargo-deny [0-9]+/[0-9]+|Gitleaks|Web 依存検査) (の起動または結果取得に失敗しました|が失敗しました（終了値 -?[0-9]+）))。\z') {
            $reason = '対象、ツール、アクセス権と一時領域を確認してください。'
        }
        throw "$phase : $reason"
    }
}

if ($MyInvocation.InvocationName -ne '.') { Invoke-Publication @PSBoundParameters }
