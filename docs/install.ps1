# Ask SQL installer for Windows.
#   powershell -c "irm https://amirhsafaei2001.github.io/ask-sql/install.ps1 | iex"
# Installs uv (a Python package manager) if needed, then Ask SQL in its own environment,
# and starts it. Nothing needs administrator rights. Remove it with: uv tool uninstall ask-sql
& {
    $ErrorActionPreference = 'Stop'
    $repo = 'https://github.com/amirhsafaei2001/ask-sql'
    $source = if ($env:ASK_SQL_SOURCE) { $env:ASK_SQL_SOURCE } else { "$repo/archive/refs/heads/main.zip" }
    $versions = if ($env:ASK_SQL_VERSIONS) { $env:ASK_SQL_VERSIONS } else {
        'https://raw.githubusercontent.com/amirhsafaei2001/ask-sql/main/constraints.txt'
    }

    function Find-Uv {
        $found = Get-Command uv -ErrorAction SilentlyContinue
        if ($found) { return $found.Source }
        $usual = Join-Path $HOME '.local\bin\uv.exe'
        if (Test-Path $usual) { return $usual }
    }

    $uv = Find-Uv
    if (-not $uv) {
        Write-Host 'Installing uv ...'
        Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression
        $uv = Find-Uv
        if (-not $uv) { throw 'uv could not be installed. See https://docs.astral.sh/uv/' }
    }

    Write-Host 'Installing Ask SQL (the first time takes a few minutes) ...'
    & $uv tool install --python 3.12 --force --constraints $versions "ask-sql @ $source"
    if ($LASTEXITCODE) { throw 'The installation failed. The messages above say why.' }
    & $uv tool update-shell | Out-Null

    Write-Host ''
    Write-Host 'Done. Next time, open a new terminal and type: ask-sql' -ForegroundColor Green
    if (-not $env:ASK_SQL_NO_START) { & (Join-Path (& $uv tool dir --bin) 'ask-sql.exe') }
}
