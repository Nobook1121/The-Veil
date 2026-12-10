<#
  The Veil · 发布包打包脚本（开发用，不随发布包分发）

  用法：
    powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\package-release.ps1
    powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\package-release.ps1 -Version 1.0.7

  产物：
    release/the-veil-v<版本>.zip
    release/the-veil-v<版本>.zip.sha256

  规则（与项目发布约束一致）：
    - 文件名前缀使用 the-veil，而不是 aibasedtrpg。
    - 纯运行精简包：排除 pytest/pytest-timeout、frontend/src、package*.json、tsconfig*.json、
      前端构建脚本、requirements-all.txt、开发文档、changelog、开发脚本、kiwee-data 与本机用户数据。
    - 随包附带官方插件白名单：dnd5e-srd、dnd5e、dnd5e-vtt、veil-map、fvtt-world-import、
      dice-maiden、motion-dice，并写入启用的 enabled.json。
    - 演示剧本 data/scenarios/scenario-demo-dnd5e-001 与预置角色卡
      （data/runtime/characters）仅本地使用，不随包分发；打包脚本用禁止清单守住这条规则。
    - 保留预构建前端 dist/public、规则集目录 data/rulesets、部署指南、许可证汇总、配置模板、
      示例剧本、离线剧本打包 Skill（skills/scenario-import）与最小运行资源。
#>
param(
    [string]$Version = ''
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot

# 版本唯一真源：backend/trpg_server/version.py。显式传参只允许与它一致。
$VersionFile = Join-Path $Root 'backend/trpg_server/version.py'
if (-not (Test-Path $VersionFile)) {
    throw "缺少版本真源文件: backend/trpg_server/version.py"
}
$VersionSource = [System.IO.File]::ReadAllText($VersionFile, [System.Text.Encoding]::UTF8)
$VersionMatch = [regex]::Match($VersionSource, 'APP_VERSION\s*=\s*"([^"]+)"')
if (-not $VersionMatch.Success) {
    throw "无法从 version.py 解析 APP_VERSION"
}
$VersionFromFile = $VersionMatch.Groups[1].Value
if ([string]::IsNullOrWhiteSpace($Version)) {
    $Version = $VersionFromFile
} elseif ($Version -ne $VersionFromFile) {
    throw "传入版本 $Version 与 version.py 的 $VersionFromFile 不一致"
}
$Name = "the-veil-v$Version"
$Staging = Join-Path $env:TEMP "veil-release-$Name"
$App = Join-Path $Staging $Name
$OutDir = Join-Path $Root 'release'
$Zip = Join-Path $OutDir "$Name.zip"
$HashFile = "$Zip.sha256"

function Write-Step([string]$Text) {
    Write-Host "[package] $Text"
}

function Copy-Relative([string]$Relative) {
    $source = Join-Path $Root $Relative
    if (-not (Test-Path $source)) {
        throw "缺少必需文件/目录: $Relative"
    }
    $target = Join-Path $App $Relative
    $parent = Split-Path -Parent $target
    if (-not (Test-Path $parent)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    Copy-Item -Path $source -Destination $target -Recurse -Force
}

function Assert-Present([string]$Relative) {
    $path = Join-Path $App $Relative
    if (-not (Test-Path $path)) {
        throw "发布包缺少必需内容: $Relative"
    }
}

function Assert-Absent([string]$Relative) {
    $path = Join-Path $App $Relative
    if (Test-Path $path) {
        throw "发布包混入了禁止内容: $Relative"
    }
}

# 首启状态的真实来源：data/config/general.toml 首次启动时从 config/templates/general.toml 复制，
# [site] setup_dismissed 必须为 false，且包内不能带任何 OWNER/运行数据。
function Test-SetupDismissedDisabled([string]$TomlText) {
    $site = [regex]::Match($TomlText, '(?ms)^\s*\[site\]\s*\r?\n(.*?)(?=^\s*\[|\z)')
    if (-not $site.Success) {
        return $false
    }
    return [regex]::IsMatch($site.Groups[1].Value, '(?m)^\s*setup_dismissed\s*=\s*false\s*(#.*)?$')
}

function Assert-FirstRunReady {
    $problems = New-Object System.Collections.Generic.List[string]

    $templatePath = Join-Path $App 'config/templates/general.toml'
    if (-not (Test-Path $templatePath)) {
        $problems.Add('缺少 config/templates/general.toml（首次启动无法生成站点配置）')
    } else {
        $toml = [System.IO.File]::ReadAllText($templatePath, [System.Text.Encoding]::UTF8)
        if (-not (Test-SetupDismissedDisabled $toml)) {
            $problems.Add('config/templates/general.toml 的 [site] setup_dismissed 不是 false（首启会跳过安装向导）')
        }
    }

    foreach ($item in @('data/config', 'data/runtime', 'data/users', 'backend/data')) {
        if (Test-Path (Join-Path $App $item)) {
            $problems.Add("混入了运行时/用户数据目录: $item")
        }
    }

    Get-ChildItem -Path $App -Recurse -File -Force | Where-Object {
        $_.Name -in @('users.sqlite3', 'users.json')
    } | ForEach-Object {
        $problems.Add("混入了用户数据库: $($_.FullName.Substring($App.Length + 1))")
    }

    if (-not (Test-Path (Join-Path $App 'dist/public/js/setup-wizard.js'))) {
        $problems.Add('缺少首启向导脚本 dist/public/js/setup-wizard.js')
    }

    if ($problems.Count -gt 0) {
        $detail = ($problems | ForEach-Object { "  - $_" }) -join [Environment]::NewLine
        throw @"
发布包首启校验失败，已中止打包：
$detail
要求：包内不得包含 OWNER/用户数据与 data/config、data/runtime；
配置模板的 [site] setup_dismissed 必须为 false，且必须包含首启向导脚本。
"@
    }
    Write-Step '首启校验通过: setup_dismissed=false，未混入用户/运行数据'
}

function Assert-ZipFirstRunReady([string]$ZipPath) {
    $problems = New-Object System.Collections.Generic.List[string]
    $archive = [System.IO.Compression.ZipFile]::OpenRead($ZipPath)
    try {
        $entries = @($archive.Entries)
        foreach ($entry in $entries) {
            $relative = (($entry.FullName -replace '\\', '/') -replace '^[^/]+/', '')
            foreach ($prefix in @('data/config/', 'data/runtime/', 'data/users/', 'backend/data/')) {
                if ($relative.StartsWith($prefix)) {
                    $problems.Add("压缩包内混入: $relative")
                }
            }
            if ($entry.Name -in @('users.sqlite3', 'users.json')) {
                $problems.Add("压缩包内混入用户数据库: $relative")
            }
        }

        $templateEntry = $entries | Where-Object {
            (($_.FullName -replace '\\', '/') -replace '^[^/]+/', '') -eq 'config/templates/general.toml'
        } | Select-Object -First 1
        if (-not $templateEntry) {
            $problems.Add('压缩包缺少 config/templates/general.toml')
        } else {
            $reader = New-Object System.IO.StreamReader($templateEntry.Open(), [System.Text.Encoding]::UTF8)
            try {
                $toml = $reader.ReadToEnd()
            } finally {
                $reader.Dispose()
            }
            if (-not (Test-SetupDismissedDisabled $toml)) {
                $problems.Add('压缩包内配置模板的 [site] setup_dismissed 不是 false')
            }
        }
    } finally {
        $archive.Dispose()
    }

    if ($problems.Count -gt 0) {
        Remove-Item -Path $ZipPath -Force -ErrorAction SilentlyContinue
        $detail = ($problems | ForEach-Object { "  - $_" }) -join [Environment]::NewLine
        throw "发布包首启校验失败（已删除坏包 $Name.zip）：$([Environment]::NewLine)$detail"
    }
    Write-Step '压缩包首启校验通过'
}

# 官方插件策略：官方插件必须随包、必须在启用列表里，且不得混入本机安装的其他插件。
function Assert-OfficialPlugins {
    $official = @('dnd5e-srd', 'dnd5e', 'dnd5e-vtt', 'veil-map', 'fvtt-world-import', 'dice-maiden', 'motion-dice')
    $problems = New-Object System.Collections.Generic.List[string]

    foreach ($id in $official) {
        if (-not (Test-Path (Join-Path $App "data/plugins/$id/plugin.json"))) {
            $problems.Add("缺少官方插件: $id")
        }
    }

    $enabledPath = Join-Path $App 'data/plugins/enabled.json'
    if (-not (Test-Path $enabledPath)) {
        $problems.Add('缺少 data/plugins/enabled.json（官方插件不会默认启用）')
    } else {
        try {
            $enabledDoc = Get-Content $enabledPath -Raw -Encoding UTF8 | ConvertFrom-Json
            $enabledIds = @($enabledDoc.enabled)
            foreach ($id in $official) {
                if ($enabledIds -notcontains $id) {
                    $problems.Add("官方插件不在启用列表中: $id")
                }
            }
        } catch {
            $problems.Add('data/plugins/enabled.json 不是合法 JSON')
        }
    }

    $pluginsRoot = Join-Path $App 'data/plugins'
    if (Test-Path $pluginsRoot) {
        Get-ChildItem -Path $pluginsRoot -Directory -Force | Where-Object {
            $official -notcontains $_.Name
        } | ForEach-Object {
            $problems.Add("混入非官方插件目录: data/plugins/$($_.Name)")
        }
    }

    if ($problems.Count -gt 0) {
        $detail = ($problems | ForEach-Object { "  - $_" }) -join [Environment]::NewLine
        throw @"
发布包官方插件校验失败，已中止打包：
$detail
要求：data/plugins 下必须包含 $($official -join '、') 官方插件，
enabled.json 必须启用它们，且不得混入本机安装的其他插件。
"@
    }
    Write-Step "官方插件校验通过: $($official -join '、') 已随包并默认启用"
}

function Assert-ZipOfficialPlugins([string]$ZipPath) {
    $official = @('dnd5e-srd', 'dnd5e', 'dnd5e-vtt', 'veil-map', 'fvtt-world-import', 'dice-maiden', 'motion-dice')
    $problems = New-Object System.Collections.Generic.List[string]
    $archive = [System.IO.Compression.ZipFile]::OpenRead($ZipPath)
    try {
        $entries = @($archive.Entries)
        $relatives = @($entries | ForEach-Object {
            ($_.FullName -replace '\\', '/') -replace '^[^/]+/', ''
        })

        foreach ($id in $official) {
            if ($relatives -notcontains "data/plugins/$id/plugin.json") {
                $problems.Add("压缩包缺少官方插件: $id")
            }
        }

        $enabledEntry = $entries | Where-Object {
            (($_.FullName -replace '\\', '/') -replace '^[^/]+/', '') -eq 'data/plugins/enabled.json'
        } | Select-Object -First 1
        if (-not $enabledEntry) {
            $problems.Add('压缩包缺少 data/plugins/enabled.json')
        } else {
            $reader = New-Object System.IO.StreamReader($enabledEntry.Open(), [System.Text.Encoding]::UTF8)
            try {
                $enabledDoc = $reader.ReadToEnd() | ConvertFrom-Json
            } finally {
                $reader.Dispose()
            }
            $enabledIds = @($enabledDoc.enabled)
            foreach ($id in $official) {
                if ($enabledIds -notcontains $id) {
                    $problems.Add("压缩包启用列表缺少官方插件: $id")
                }
            }
        }

        $pluginDirs = $relatives | Where-Object { $_ -match '^data/plugins/([^/]+)/' } | ForEach-Object {
            [regex]::Match($_, '^data/plugins/([^/]+)/').Groups[1].Value
        } | Sort-Object -Unique
        foreach ($dir in $pluginDirs) {
            if ($official -notcontains $dir) {
                $problems.Add("压缩包混入非官方插件: data/plugins/$dir")
            }
        }
    } finally {
        $archive.Dispose()
    }

    if ($problems.Count -gt 0) {
        Remove-Item -Path $ZipPath -Force -ErrorAction SilentlyContinue
        $detail = ($problems | ForEach-Object { "  - $_" }) -join [Environment]::NewLine
        throw "发布包官方插件校验失败（已删除坏包 $Name.zip）：$([Environment]::NewLine)$detail"
    }
    Write-Step '压缩包官方插件校验通过'
}

function Assert-NoDevArtifacts {
    $problems = New-Object System.Collections.Generic.List[string]

    $reqPath = Join-Path $App 'requirements.txt'
    if (-not (Test-Path $reqPath)) {
        $problems.Add('缺少 requirements.txt')
    } else {
        $reqLines = [System.IO.File]::ReadAllLines($reqPath, [System.Text.Encoding]::UTF8)
        foreach ($line in $reqLines) {
            $trimmed = $line.Trim()
            if (-not $trimmed -or $trimmed.StartsWith('#')) { continue }
            if ($trimmed -match '(?i)^(pytest|pytest-timeout)\b') {
                $problems.Add("requirements.txt 包含开发测试依赖: $trimmed")
            }
        }
    }

    if ($problems.Count -gt 0) {
        $detail = ($problems | ForEach-Object { "  - $_" }) -join [Environment]::NewLine
        throw "发布包开发依赖/资料清理校验失败，已中止打包：$([Environment]::NewLine)$detail"
    }
    Write-Step '开发依赖与资料清理校验通过'
}

function Assert-ZipNoDevArtifacts([string]$ZipPath) {
    $problems = New-Object System.Collections.Generic.List[string]
    $forbiddenPrefixes = @(
        'frontend/',
        'tests/',
        'docs/',
        'research/',
        '.aoci/',
        'skills/film-scoring/',
        'skills/scenario-create/',
        'data/plugins/dnd5e/kiwee-data/'
    )
    $forbiddenExact = @(
        'requirements-dev.txt',
        'requirements-all.txt',
        'package.json',
        'package-lock.json',
        'tsconfig.json',
        'tsconfig.frontend.json',
        'tsconfig.react.json',
        'pyrightconfig.json',
        'pytest.ini',
        'scripts/build-frontend.mjs',
        'scripts/relocate-tools.mjs',
        'scripts/package-release.ps1',
        'scripts/verify.ps1',
        'data/plugins/fvtt-world-import/fvtt_world_import/dump.py',
        'AGENTS.md',
        'aoci.txt',
        'aoci.code.txt',
        'aoci.meta.txt'
    )
    $forbiddenExtensions = @('.pyc', '.pyo', '.sqlite3', '.db')

    $archive = [System.IO.Compression.ZipFile]::OpenRead($ZipPath)
    try {
        $entries = @($archive.Entries)
        foreach ($entry in $entries) {
            $relative = (($entry.FullName -replace '\\', '/') -replace '^[^/]+/', '')
            if (-not $relative) { continue }
            foreach ($prefix in $forbiddenPrefixes) {
                if ($relative.StartsWith($prefix)) {
                    $problems.Add("压缩包内混入禁止目录内容: $relative")
                }
            }
            if ($forbiddenExact -contains $relative) {
                $problems.Add("压缩包内混入开发文件: $relative")
            }
            foreach ($ext in $forbiddenExtensions) {
                if ($relative.EndsWith($ext, [System.StringComparison]::OrdinalIgnoreCase)) {
                    $problems.Add("压缩包内混入二进制/数据库/字节码缓存: $relative")
                }
            }
        }

        $reqEntry = $entries | Where-Object {
            (($_.FullName -replace '\\', '/') -replace '^[^/]+/', '') -eq 'requirements.txt'
        } | Select-Object -First 1
        if (-not $reqEntry) {
            $problems.Add('压缩包缺少 requirements.txt')
        } else {
            $reader = New-Object System.IO.StreamReader($reqEntry.Open(), [System.Text.Encoding]::UTF8)
            try {
                $reqText = $reader.ReadToEnd()
            } finally {
                $reader.Dispose()
            }
            foreach ($line in ($reqText -split "`r?`n")) {
                $trimmed = $line.Trim()
                if (-not $trimmed -or $trimmed.StartsWith('#')) { continue }
                if ($trimmed -match '(?i)^(pytest|pytest-timeout)\b') {
                    $problems.Add("压缩包内 requirements.txt 包含测试依赖: $trimmed")
                }
            }
        }
    } finally {
        $archive.Dispose()
    }

    if ($problems.Count -gt 0) {
        Remove-Item -Path $ZipPath -Force -ErrorAction SilentlyContinue
        $detail = ($problems | ForEach-Object { "  - $_" }) -join [Environment]::NewLine
        throw "压缩包开发资料审计失败（已删除坏包 $Name.zip）：$([Environment]::NewLine)$detail"
    }
    Write-Step '压缩包无开发资料审计通过'
}

if (Test-Path $Staging) {
    Remove-Item -Path $Staging -Recurse -Force
}
New-Item -ItemType Directory -Path $App -Force | Out-Null

Write-Step "暂存目录: $Staging"

# ---------------------------------------------------------------- 根目录文件
$rootFiles = @(
    'server.py',
    'start.cmd',
    'start-bootstrap.ps1',
    'requirements.txt',
    'requirements-vector.txt',
    'requirements-vector-qdrant.txt',
    'requirements-ocr.txt',
    'LICENSE',
    'THIRD-PARTY-LICENSES.md',
    'README.md',
    'AGENT-INSTALL.md',
    'DEPLOYMENT.md',
    '使用指南.txt',
    '更新.cmd'
)
foreach ($file in $rootFiles) {
    Copy-Relative $file
}

# ---------------------------------------------------------------- 运行必需目录
$runtimeDirs = @(
    'backend',
    'config',
    'dist',
    'data/assets/theme',
    'data/assets/vendor',
    'data/occupations',
    'data/rulesets'
)
foreach ($dir in $runtimeDirs) {
    Copy-Relative $dir
}

# ---------------------------------------------------------------- 仅随包分发玩家侧离线剧本打包 Skill
Copy-Relative 'skills/scenario-import'

# ---------------------------------------------------------------- 单文件运行资源
Copy-Relative 'data/character_skills.json'
# 玩家侧更新脚本（随包分发，不依赖 git / Python）
Copy-Relative 'scripts/update-release.ps1'
# 应用内一键更新的收尾助手（进程退出后替换文件并重启）
Copy-Relative 'scripts/apply_update.py'

# ---------------------------------------------------------------- 官方插件（白名单）
# 只复制官方插件，避免把本机安装的第三方插件打进发布包；
# 启用列表重写为确定值，保证新用户解压启动后即开即用。
$officialPlugins = @('dnd5e-srd', 'dnd5e', 'dnd5e-vtt', 'veil-map', 'fvtt-world-import', 'dice-maiden', 'motion-dice')
foreach ($plugin in $officialPlugins) {
    Copy-Relative "data/plugins/$plugin"
}
# 清理插件目录内仅本地生成或开发 CLI 用的文件（如 kiwee 本地快照库、dump.py 等）
$kiweeLocalData = Join-Path $App 'data/plugins/dnd5e/kiwee-data'
if (Test-Path $kiweeLocalData) {
    Remove-Item -Path $kiweeLocalData -Recurse -Force
    Write-Step '已排除本地生成的 kiwee-data 目录'
}
$fvttDumpCli = Join-Path $App 'data/plugins/fvtt-world-import/fvtt_world_import/dump.py'
if (Test-Path $fvttDumpCli) {
    Remove-Item -Path $fvttDumpCli -Force
    Write-Step '已排除开发 CLI 脚本 dump.py'
}
Get-ChildItem -Path (Join-Path $App 'data/plugins') -Recurse -Force -File -Include '*.sqlite3', '*.db' -ErrorAction SilentlyContinue | ForEach-Object {
    Remove-Item -Path $_.FullName -Force
}
$EnabledPath = Join-Path $App 'data/plugins/enabled.json'
$EnabledDoc = [ordered]@{
    version    = 1
    enabled    = @($officialPlugins)
    updated_at = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ss')
}
[System.IO.File]::WriteAllText(
    $EnabledPath,
    ($EnabledDoc | ConvertTo-Json),
    (New-Object System.Text.UTF8Encoding($false))
)
Write-Step "随包官方插件: $($officialPlugins -join '、') 已默认启用"

# 示例剧本（包内改名为「示例剧本」，避免沿用系统测试命名）
Copy-Relative 'data/scenarios/scenario-1793438085450'
$sampleScenario = Join-Path $App 'data/scenarios/scenario-1793438085450'
Get-ChildItem -Path $sampleScenario -Recurse -File -Filter '*.json' | ForEach-Object {
    $text = [System.IO.File]::ReadAllText($_.FullName, [System.Text.Encoding]::UTF8)
    $updated = $text.Replace('裂隙回廊（系统测试剧本）', '裂隙回廊（示例剧本）')
    if ($updated -ne $text) {
        [System.IO.File]::WriteAllText($_.FullName, $updated, (New-Object System.Text.UTF8Encoding($false)))
        Write-Step "示例剧本标题已更新: $($_.FullName.Substring($App.Length + 1))"
    }
}

# ---------------------------------------------------------------- 清理禁止内容
$forbiddenNames = @('__pycache__', '.pytest_cache', '.DS_Store', 'Thumbs.db', '.venv', 'node_modules', '.git')
Get-ChildItem -Path $App -Recurse -Force -Directory | Where-Object { $forbiddenNames -contains $_.Name } | ForEach-Object {
    Remove-Item -Path $_.FullName -Recurse -Force
}
Get-ChildItem -Path $App -Recurse -Force -File -Include '*.pyc', '*.pyo' | ForEach-Object {
    Remove-Item -Path $_.FullName -Force
}
Get-ChildItem -Path $App -Recurse -Force -File -Include '.env', '.gitignore' | ForEach-Object {
    Remove-Item -Path $_.FullName -Force
}

# ---------------------------------------------------------------- 构建清单与致谢校验
# 发布包内写一份构建清单：关于页优先读 data/runtime/build.json，缺失时回退到这里。
$Sha = 'local'
if (Get-Command git -ErrorAction SilentlyContinue) {
    $Sha = (git -C $Root rev-parse --short HEAD 2>$null)
    if ([string]::IsNullOrWhiteSpace($Sha)) {
        $Sha = 'local'
    }
}
$Manifest = [ordered]@{
    version  = $Version
    mode     = 'release'
    sha      = $Sha
    built_at = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssK')
    channel  = 'stable'
}
$ManifestPath = Join-Path $App 'backend/trpg_server/build_manifest.json'
[System.IO.File]::WriteAllText(
    $ManifestPath,
    ($Manifest | ConvertTo-Json),
    (New-Object System.Text.UTF8Encoding($false))
)
Write-Host "构建清单: version=$Version sha=$Sha" -ForegroundColor DarkGray

# 占位符不允许进入发布包：credits.json 缺失或含 CHANGE_ME 都直接中止。
$CreditsPath = Join-Path $App 'backend/trpg_server/resources/credits.json'
if (-not (Test-Path $CreditsPath)) {
    throw '缺少 backend/trpg_server/resources/credits.json'
}
$CreditsText = [System.IO.File]::ReadAllText($CreditsPath, [System.Text.Encoding]::UTF8)
if ($CreditsText -match 'CHANGE_ME') {
    throw 'credits.json 仍包含 CHANGE_ME 占位符，不能进入发布包'
}

# ---------------------------------------------------------------- 必需内容断言
$required = @(
    'AGENT-INSTALL.md',
    'DEPLOYMENT.md',
    'THIRD-PARTY-LICENSES.md',
    'LICENSE',
    '使用指南.txt',
    'config/templates/general.toml',
    'dist/public/index.html',
    'dist/public/js/react/main.js',
    'dist/public/js/react/main.css',
    'backend/trpg_server/__init__.py',
    'data/character_skills.json',
    'data/rulesets/coc7/catalogs/phobias.json',
    'data/rulesets/coc7/catalogs/manias.json',
    'data/rulesets/coc7/catalogs/weapons/builtin/common.json',
    'data/assets/vendor/font-awesome',
    'data/assets/vendor/bootstrap/bootstrap.min.css',
    'data/assets/vendor/bootstrap/bootstrap.bundle.min.js',
    'data/assets/vendor/socket.io/socket.io.min.js',
    'data/assets/vendor/marked/marked.min.js',
    'data/assets/vendor/dompurify/purify.min.js',
    'data/scenarios/scenario-1793438085450/scenario.json',
    '更新.cmd',
    'scripts/update-release.ps1',
    'scripts/apply_update.py',
    'skills/scenario-import/SKILL.md',
    'data/plugins/dnd5e-vtt/plugin.json',
    'data/plugins/fvtt-world-import/plugin.json',
    'data/plugins/dice-maiden/plugin.json',
    'data/plugins/motion-dice/plugin.json'
)
foreach ($item in $required) {
    Assert-Present $item
}

# 随包前端库完整性：按 VENDOR-MANIFEST.json 校验 SHA-256，防止发布包内被替换成任意内容。
$VendorManifestRelative = 'data/assets/vendor/VENDOR-MANIFEST.json'
Assert-Present $VendorManifestRelative
$VendorManifest = Get-Content (Join-Path $App $VendorManifestRelative) -Raw -Encoding UTF8 | ConvertFrom-Json
foreach ($entry in $VendorManifest.files) {
    Assert-Present $entry.path
    $actualHash = (Get-FileHash -Path (Join-Path $App $entry.path) -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actualHash -ne $entry.sha256.ToLowerInvariant()) {
        throw "随包前端库校验失败: $($entry.path)（应为 $($entry.version) 官方产物）"
    }
}

$forbidden = @(
    'docs',
    'tests',
    'research',
    'frontend',
    'release/changelog',
    '.gitignore',
    '.git',
    '.venv',
    'node_modules',
    '.worktrees',
    '.aoci',
    'AGENTS.md',
    'aoci.txt',
    'aoci.code.txt',
    'aoci.meta.txt',
    'package.json',
    'package-lock.json',
    'tsconfig.json',
    'tsconfig.frontend.json',
    'tsconfig.react.json',
    'pyrightconfig.json',
    'pytest.ini',
    'requirements-dev.txt',
    'requirements-all.txt',
    'scripts/build-frontend.mjs',
    'scripts/relocate-tools.mjs',
    'scripts/package-release.ps1',
    'scripts/verify.ps1',
    'skills/film-scoring',
    'skills/scenario-create',
    'data/plugins/dnd5e/kiwee-data',
    'data/plugins/fvtt-world-import/fvtt_world_import/dump.py',
    'data/config',
    'data/runtime',
    'data/users',
    'backend/data',
    'data/scenarios/scenario-demo-dnd5e-001',
    'data/scenarios/scenario-lmop-5e-001',
    'data/assets/aiplatform',
    'data/assets/avatars',
    'data/assets/bgm'
)
foreach ($item in $forbidden) {
    Assert-Absent $item
}

# 首启防线：打包结束前直接校验暂存产物，防止打出「解压后不进入安装向导」的坏包
Assert-FirstRunReady
Assert-OfficialPlugins
Assert-NoDevArtifacts

# ---------------------------------------------------------------- 生成压缩包
if (-not (Test-Path $OutDir)) {
    New-Item -ItemType Directory -Path $OutDir -Force | Out-Null
}
if (Test-Path $Zip) {
    Remove-Item -Path $Zip -Force
}

Add-Type -AssemblyName System.IO.Compression.FileSystem
[System.IO.Compression.ZipFile]::CreateFromDirectory(
    $Staging,
    $Zip,
    [System.IO.Compression.CompressionLevel]::Optimal,
    $false
)

# 再对最终 zip 做一次独立审计；不通过会删除坏包并非零退出
Assert-ZipFirstRunReady $Zip
Assert-ZipOfficialPlugins $Zip
Assert-ZipNoDevArtifacts $Zip

$hash = (Get-FileHash -Path $Zip -Algorithm SHA256).Hash.ToLowerInvariant()
$zipSizeMb = [math]::Round((Get-Item $Zip).Length / 1MB, 2)
"$hash  $Name.zip" | Set-Content -Path $HashFile -Encoding ASCII

# ---------------------------------------------------------------- 汇总
$fileCount = (Get-ChildItem -Path $App -Recurse -File | Measure-Object).Count
$uncompressedMb = [math]::Round((Get-ChildItem -Path $App -Recurse -File | Measure-Object Length -Sum).Sum / 1MB, 2)

Write-Step "文件数: $fileCount"
Write-Step "解压后大小: $uncompressedMb MB"
Write-Step "压缩包: $Zip ($zipSizeMb MB)"
Write-Step "SHA256: $hash"
Write-Step "顶层内容:"
Get-ChildItem -Path $App -Force | Sort-Object Name | ForEach-Object {
    $kind = if ($_.PSIsContainer) { 'dir ' } else { 'file' }
    Write-Host ("  [{0}] {1}" -f $kind, $_.Name)
}

Write-Host ''
Write-Host "完成。校验文件: $HashFile"
