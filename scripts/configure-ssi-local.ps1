param([string]$EnvFile)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path $PSScriptRoot -Parent
$pythonPath = Join-Path $projectRoot 'backend\.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $pythonPath)) { throw 'Không tìm thấy Python của dự án.' }
function Read-PrivateValue([string]$Prompt) {
    $secureValue = Read-Host $Prompt -AsSecureString
    $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureValue)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer) }
}
Write-Host 'Nhập khóa FCData của SSI. Các giá trị sẽ không hiện trên màn hình hoặc đi vào lịch sử terminal.'
$values = @{}
$values.SSI_FCDATA_API_KEY = Read-PrivateValue 'API Key'
$values.SSI_FCDATA_API_SECRET = Read-PrivateValue 'API Secret'
$values.SSI_FCDATA_PRIVATE_KEY = Read-PrivateValue 'Private Key (bo trong neu chi doc du lieu)'
$values.SSI_FCDATA_PROTOCOL = 'v3'
$values.SSI_LIVE_ENABLED = 'true'
$values.MARKET_DATA_MODE = 'live'
foreach ($requiredName in @('SSI_FCDATA_API_KEY','SSI_FCDATA_API_SECRET')) {
    if ([string]::IsNullOrWhiteSpace($values[$requiredName])) { throw "Thiếu $requiredName; chưa ghi cấu hình." }
}
if (-not $EnvFile) { $EnvFile = Join-Path $projectRoot '.env' }
$scriptText = @"
import json, sys
from pathlib import Path
from dotenv import set_key
values = json.loads(sys.stdin.read())
path = Path(sys.argv[1])
for name, value in values.items():
    set_key(path, name, value, quote_mode='always')
print('Da luu khoa FCData vao cau hinh local; khong hien thi khoa.')
"@
$previousOutputEncoding = $OutputEncoding
$OutputEncoding = New-Object System.Text.UTF8Encoding($false)
try {
    $values | ConvertTo-Json -Compress | & $pythonPath -c $scriptText $envFile
    if ($LASTEXITCODE -ne 0) { throw 'Không lưu được cấu hình.' }
} finally { $values.Clear(); $OutputEncoding = $previousOutputEncoding }
Write-Host 'Báo Codex: đã cấu hình SSI. Không gửi khóa trong chat.'


