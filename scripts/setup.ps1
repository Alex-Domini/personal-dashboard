#Requires -Version 5.1
[CmdletBinding()]
param()

Set-PSDebug -Off
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false

$stage = 'locate the repository'
$project = 'personal-dashboard'
$names = @('DASHBOARD_DB_PASSWORD_FILE', 'DASHBOARD_DB_MIGRATOR_PASSWORD_FILE', 'DASHBOARD_DB_APP_PASSWORD_FILE')
$composeEnvironment = @('COMPOSE_DISABLE_ENV_FILE', 'COMPOSE_ENV_FILES', 'COMPOSE_PROFILES', 'COMPOSE_REMOVE_ORPHANS')
$savedEnvironment = @{}
$originalEncoding = [Console]::OutputEncoding
$setupMutex = $null
$ownsMutex = $false
$exitCode = 0

function Get-DockerOutput {
    # Windows PowerShell can treat native stderr (including Compose progress) as an error record.
    $ErrorActionPreference = 'Continue'
    $result = & $docker @args 2>$null
    if ($LASTEXITCODE -ne 0) { throw 'Docker command failed.' }
    $result
}

function Invoke-ComposeStep([string]$Description, [string[]]$Arguments) {
    $script:stage = $Description
    Write-Host $Description
    Get-DockerOutput @compose @Arguments | Out-Null
}

function Get-SecretPath([string]$Path) {
    if ($Path -notmatch '^[a-zA-Z]:[/\\]' -or $Path.Substring(2).Contains(':')) {
        throw 'Use an absolute local secret path.'
    }
    $fullPath = [IO.Path]::GetFullPath($Path)
    if ($fullPath.Equals($root, [StringComparison]::OrdinalIgnoreCase) -or
        $fullPath.StartsWith("$root\", [StringComparison]::OrdinalIgnoreCase)) {
        throw 'Use a secret path outside the repository.'
    }
    for ($current = $fullPath; $current; $current = [IO.Path]::GetDirectoryName($current)) {
        $item = Get-Item -LiteralPath $current -Force -ErrorAction SilentlyContinue
        if ($item -and ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw 'Links and reparse points are not allowed in secret paths.'
        }
    }
    $fullPath
}

function Assert-PrivateAcl([string]$Path) {
    $item = Get-Item -LiteralPath $Path -Force
    if ($PSVersionTable.PSEdition -eq 'Desktop') {
        $acl = $item.GetAccessControl()
    } else {
        $acl = [IO.FileSystemAclExtensions]::GetAccessControl($item)
    }
    if ($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -notin $trustedSids) {
        throw 'The secret path has an unexpected owner.'
    }
    foreach ($rule in $acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])) {
        if ($rule.AccessControlType -eq 'Allow' -and $rule.IdentityReference.Value -notin $trustedSids) {
            throw 'The secret path is accessible to an unexpected account.'
        }
    }
}

function New-PrivateDirectory([string]$Path) {
    $acl = New-Object Security.AccessControl.DirectorySecurity
    $acl.SetAccessRuleProtection($true, $false)
    foreach ($sid in $trustedSids) {
        $identity = [Security.Principal.SecurityIdentifier]::new($sid)
        $rule = [Security.AccessControl.FileSystemAccessRule]::new(
            $identity, 'FullControl', 'ContainerInherit, ObjectInherit', 'None', 'Allow')
        $acl.AddAccessRule($rule)
    }
    if ($PSVersionTable.PSEdition -eq 'Desktop') {
        [IO.Directory]::CreateDirectory($Path, $acl) | Out-Null
    } else {
        [IO.FileSystemAclExtensions]::Create([IO.DirectoryInfo]::new($Path), $acl)
    }
}

function Assert-SecretFile([string]$Path) {
    $file = Get-Item -LiteralPath $Path -Force
    if ($file -isnot [IO.FileInfo]) { throw 'Use a regular secret file.' }
    Assert-PrivateAcl $Path
    if ($file.Length -notin 64, 65) { throw 'Expected 64 lowercase hex characters.' }
    if ([Text.Encoding]::ASCII.GetString([IO.File]::ReadAllBytes($Path)) -cnotmatch '\A[0-9a-f]{64}\n?\z') {
        throw 'Expected 64 lowercase hex characters, optionally followed by LF.'
    }
}

function New-SecretFile([string]$Path) {
    $temporary = Join-Path $secretDirectory ('.secret.' + [IO.Path]::GetRandomFileName())
    $ownsTemporary = $false
    try {
        $file = [IO.File]::Open($temporary, 'CreateNew', 'Write', 'None')
        $ownsTemporary = $true
        $file.Dispose()
        Assert-PrivateAcl $temporary
        $file = [IO.File]::Open($temporary, 'Open', 'Write', 'None')
        try {
            $bytes = New-Object byte[] 32
            $rng = [Security.Cryptography.RandomNumberGenerator]::Create()
            try { $rng.GetBytes($bytes) } finally { $rng.Dispose() }
            $hex = [BitConverter]::ToString($bytes).Replace('-', '').ToLowerInvariant()
            $encoded = [Text.Encoding]::ASCII.GetBytes($hex)
            $file.Write($encoded, 0, $encoded.Length)
        } finally {
            $file.Dispose()
        }
        Assert-SecretFile $temporary
        [IO.File]::Move($temporary, $Path)
        $ownsTemporary = $false
    } finally {
        if ($ownsTemporary) { [IO.File]::Delete($temporary) }
    }
}

function Assert-ExistingMount([string]$Service, [string]$Destination, [string]$Expected) {
    $script:stage = "verify existing $Service secret mount"
    $containers = Get-DockerOutput @compose ps --all --quiet $Service
    foreach ($container in $containers) {
        $mounts = Get-DockerOutput inspect --format '{{range .Mounts}}{{println .Destination .Source}}{{end}}' $container
        $mount = $mounts | Where-Object { $_.StartsWith("$Destination ", [StringComparison]::Ordinal) }
        $expectedVmPath = '/' + $Expected.Substring(0, 1) + $Expected.Substring(2).Replace('\', '/')
        if (-not $mount -or $mount.Substring($Destination.Length + 1) -notin @(
            $Expected, "/host_mnt$expectedVmPath", "/run/desktop/mnt/host$expectedVmPath")) {
            throw 'The existing container mounts a different secret file.'
        }
    }
}

try {
    $root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).ProviderPath
    $compose = @('compose', '--project-name', $project, '--project-directory', $root, '-f', (Join-Path $root 'compose.yaml'))
    [Console]::OutputEncoding = [Text.Encoding]::UTF8

    $stage = 'Docker, Docker Compose with --wait, and curl.exe are required'
    $docker = (Get-Command docker.exe -CommandType Application).Source
    $curl = (Get-Command curl.exe -CommandType Application).Source
    Get-DockerOutput compose version | Out-Null
    if ((Get-DockerOutput compose up --help | Out-String) -notmatch '--wait-timeout') { throw 'Compose lacks --wait-timeout.' }

    $stage = 'connect to a local Docker Engine in Linux-container mode'
    $endpoint = $env:DOCKER_HOST
    if (-not $endpoint -or $env:DOCKER_CONTEXT) {
        $endpoint = Get-DockerOutput context inspect --format '{{.Endpoints.docker.Host}}'
    }
    if ($endpoint -notmatch '^npipe:/{2,4}\./pipe/') { throw 'Expected a local named pipe.' }
    $stage = 'a local Docker Engine 28 or newer in Linux-container mode is required'
    $engine = Get-DockerOutput info --format '{{.OSType}} {{.ServerVersion}}'
    if ($engine -notmatch '^linux ([0-9]+)\.' -or [int]$Matches[1] -lt 28) {
        throw 'Unsupported Docker Engine.'
    }

    $stage = 'acquire the setup lock'
    $setupMutex = [Threading.Mutex]::new($false, 'Local\PersonalDashboardSetup')
    try { $ownsMutex = $setupMutex.WaitOne(0) } catch [Threading.AbandonedMutexException] { $ownsMutex = $true }
    if (-not $ownsMutex) { throw 'Another setup is running.' }

    $stage = 'check whether the PostgreSQL volume already exists'
    $volume = "${project}_pgdata"
    $volumeExists = (Get-DockerOutput volume ls --filter "name=$volume" --format '{{.Name}}') -ccontains $volume

    $stage = 'resolve the three secret file paths'
    foreach ($name in ($names + $composeEnvironment)) {
        $savedEnvironment[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
    }
    $env:COMPOSE_DISABLE_ENV_FILE = '1'
    $env:COMPOSE_REMOVE_ORPHANS = '0'
    $env:COMPOSE_ENV_FILES = $null
    $env:COMPOSE_PROFILES = $null

    $userSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $trustedSids = @($userSid, 'S-1-5-18', 'S-1-5-32-544')
    $paths = @($names | ForEach-Object { [string]$savedEnvironment[$_] })
    $provided = @($paths | Where-Object { $_ }).Count
    $managed = $provided -eq 0
    if ($managed) {
        $secretDirectory = Get-SecretPath (Join-Path $env:LOCALAPPDATA 'PersonalDashboard\secrets')
        $paths = @('db-admin-password.txt', 'db-migrator-password.txt', 'db-app-password.txt' |
            ForEach-Object { Join-Path $secretDirectory $_ })
    } elseif ($provided -ne $names.Count) {
        $stage = 'set all three secret path variables together'
        throw 'Partial path configuration.'
    }
    $paths = @($paths | ForEach-Object { Get-SecretPath $_ })
    if (@($paths | Sort-Object -Unique).Count -ne $names.Count) { throw 'Use a separate file for each role.' }

    for ($index = 0; $index -lt $paths.Count; $index++) {
        $path = $paths[$index]
        $name = $names[$index]
        if (Test-Path -LiteralPath $path) {
            $stage = "validate the format and ACL of $name and its directory"
            Assert-PrivateAcl (Split-Path -LiteralPath $path)
            Assert-SecretFile $path
        } elseif ($volumeExists) {
            $stage = "restore the existing secret for $name before using the PostgreSQL volume"
            throw 'Missing secret for the existing volume.'
        } elseif (-not $managed) {
            $stage = "locate the supplied secret file for $name"
            throw 'Missing supplied secret file.'
        }
        [Environment]::SetEnvironmentVariable($name, $path, 'Process')
    }

    if ($managed) {
        $stage = 'prepare the private secret directory'
        if (-not (Test-Path -LiteralPath $secretDirectory)) { New-PrivateDirectory $secretDirectory }
        if (-not (Test-Path -LiteralPath $secretDirectory -PathType Container)) { throw 'Expected a directory.' }
        $null = Get-SecretPath $secretDirectory
        Assert-PrivateAcl $secretDirectory
    }
    for ($index = 0; $index -lt $paths.Count; $index++) {
        if (-not (Test-Path -LiteralPath $paths[$index])) {
            if (-not $managed -or $volumeExists) { throw 'Required secret file is missing.' }
            $stage = "create the secret for $($names[$index])"
            New-SecretFile $paths[$index]
        }
    }

    Invoke-ComposeStep 'Validate Docker Compose configuration' @('--profile', 'setup', '--profile', 'migrations', 'config', '--quiet')
    Assert-ExistingMount db /run/secrets/db_admin_password $paths[0]
    Assert-ExistingMount app /run/secrets/db_app_password $paths[2]
    Invoke-ComposeStep 'Validate secret files in db-setup' @('run', '--rm', '-T', '--no-deps', 'db-setup', '--validate-only')

    $probe = 'from pathlib import Path; import sys; from app.core.database import read_db_password; read_db_password(Path(sys.argv[1]))'
    $probeArgs = @('run', '--build', '--rm', '-T', '--no-deps', '--entrypoint', 'python')
    Invoke-ComposeStep 'Check migration secret inside its container' ($probeArgs + @('migrate', '-c', $probe, '/run/secrets/db_migrator_password'))
    Invoke-ComposeStep 'Check application secret inside its container' ($probeArgs + @('app', '-c', $probe, '/run/secrets/db_app_password'))
    $upArgs = @('up', '-d', '--no-recreate', '--wait', '--wait-timeout', '120')
    Invoke-ComposeStep 'Start PostgreSQL and wait for its healthcheck' ($upArgs + @('db'))
    Invoke-ComposeStep 'Configure PostgreSQL roles' @('run', '--rm', '-T', '--no-deps', 'db-setup')
    Invoke-ComposeStep 'Apply Alembic migrations' @('run', '--rm', '-T', '--no-deps', 'migrate')
    Invoke-ComposeStep 'Start the dashboard and Nginx' ($upArgs + @('--build', 'db', 'app', 'nginx'))

    $stage = 'check http://127.0.0.1:8080/health through Nginx'
    for ($attempt = 1; $attempt -le 5; $attempt++) {
        $response = & $curl --silent --fail --noproxy '*' --max-time 3 --write-out '\n%{http_code}' http://127.0.0.1:8080/health 2>$null
        if ($LASTEXITCODE -eq 0 -and ($response -join "`n") -ceq "{`"status`":`"ok`"}`n200") {
            Write-Host 'Personal Dashboard is ready at http://127.0.0.1:8080/'
            break
        }
        if ($attempt -eq 5) { throw 'Dashboard healthcheck failed.' }
        Start-Sleep -Seconds 1
    }
} catch {
    [Console]::Error.WriteLine("Setup failed: $stage")
    $exitCode = 1
} finally {
    foreach ($name in $savedEnvironment.Keys) {
        [Environment]::SetEnvironmentVariable($name, $savedEnvironment[$name], 'Process')
    }
    [Console]::OutputEncoding = $originalEncoding
    if ($ownsMutex) { $setupMutex.ReleaseMutex() }
    if ($setupMutex) { $setupMutex.Dispose() }
}
exit $exitCode
