param(
 [ValidateSet('setup','start','stop','check','config')][string]$Action='check',
 [string]$DataDir="$HOME/AstroFi-Demo-Data",
 [ValidatePattern('^astrofi-demo(-[a-z0-9]+)?$')][string]$Project='astrofi-demo',
 [switch]$Admin
)
$ErrorActionPreference='Stop'
$root=Split-Path $PSScriptRoot -Parent
$DataDir=(Resolve-Path -LiteralPath $DataDir).Path
Push-Location $root
try {
if ($PSVersionTable.PSVersion.Major -lt 7){throw 'Use PowerShell 7'}
foreach($key in 'ASTROFI_DATABASE_URL','ASTROFI_POSTGRES_PASSWORD','ASTROFI_API_ENV_FILE','BCTC_RELEASE_DIR','BCTC_ETL_BUILD_DIR','BCTC_R2_WORKER_DIR','COMPOSE_FILE','NEWS_VECTOR_URL'){
 if([Environment]::GetEnvironmentVariable($key)){throw "Use a clean shell without $key"}
}
function Invoke-DemoDocker {
 docker @args
 if ($LASTEXITCODE -ne 0) {throw "Docker failed ($LASTEXITCODE). Keep volumes and inspect service logs."}
}
$dir=(Resolve-Path -LiteralPath $DataDir).Path.Replace('\','/')
$state="$HOME/.$Project"
$envFile="$state/stack.env"
if ($Action -eq 'setup' -or $Action -eq 'config') {
 if (!(Test-Path $envFile)) {
  New-Item -ItemType Directory -Force $state,"$state/minio","$state/cache"|Out-Null
  $local=$state.Replace('\','/')
  $user=[guid]::NewGuid().ToString('N')
  $pass=[guid]::NewGuid().ToString('N')
  @"
ASTROFI_MARKET_SNAPSHOT_ID=market-full-v3-97856cbf7b231b4ac5504970
ASTROFI_SEED_MARKET=false
ASTROFI_NEWS_MODE=live
NEWS_RETRIEVAL_MODE=hybrid
NEWS_QUERY_EMBED_ENABLED=true
NEWS_EMBED_FP16=false
NEWS_SYNC_MEMORY=3000m
NEWS_S3_ACCESS_KEY=$([guid]::NewGuid().ToString('N'))
NEWS_S3_SECRET_KEY=$([guid]::NewGuid().ToString('N'))
ASTROFI_API_ENV_FILE=$local/api.env
ASTROFI_ADMIN_ENV_FILE=$local/admin.env
BCTC_RELEASE_DIR=$dir/release
BCTC_R2_WORKER_DIR=$dir/worker
BCTC_ETL_BUILD_DIR=$dir/build
BCTC_DOWNLOAD_MODELS=true
BCTC_MINIO_IMAGE=astrofi-bctc-minio-qa:RELEASE.2025-10-15T17-29-55Z-9e49d5e-go1.24.8
BCTC_MINIO_BUCKET=demo-pdfs
BCTC_MINIO_ROOT_USER=$user
BCTC_MINIO_ROOT_PASSWORD=$pass
BCTC_MINIO_ACCESS_KEY=$user
BCTC_MINIO_SECRET_KEY=$pass
BCTC_MINIO_READ_ACCESS_KEY=$user
BCTC_MINIO_READ_SECRET_KEY=$pass
BCTC_MINIO_DATA_DIR=$local/minio
BCTC_PDF_CACHE_DIR=$local/cache
"@ | Set-Content -Encoding utf8NoBOM $envFile
  "GEMINI_API_KEY=`nIDENTITY_SESSION_SECRET=$([guid]::NewGuid().ToString('N'))" |Set-Content -Encoding utf8NoBOM "$state/api.env"
  'ADMIN_ALLOWED_HOSTS=admin-api,localhost,127.0.0.1'|Set-Content "$state/admin.env"
 }
}
if (!(Test-Path $envFile)){throw 'Run config first'}
if (!((Get-Content $envFile) -contains "BCTC_RELEASE_DIR=$dir/release")){throw 'Reuse original DataDir'}
if ($Action -in 'setup','start','check') {
 foreach ($entry in "BCTC_RELEASE_DIR=$dir/release","BCTC_R2_WORKER_DIR=$dir/worker","BCTC_ETL_BUILD_DIR=$dir/build") {
  $name=($entry -split '=')[0]
  $lines=@(Get-Content $envFile | Where-Object { $_ -match "^$name=" })
  if ($lines.Count -ne 1 -or $lines[0] -cne $entry) { throw "Unexpected $name in stack.env" }
 }
 & "$PSScriptRoot/financial-r2/Package-Demo.ps1" -Action verify -DataDir $dir
}
$dc=@('compose','-p',$Project,'--env-file',$envFile)
foreach($part in 'core','financial','admin','admin-financial','news','rss','news-vector','news-sync','etl','financial-minio','demo'){
 $dc+=@('-f',"infra/compose/docker-compose.$part.yml")
}
function Invoke-DemoCompose { Invoke-DemoDocker @dc @args }
if($Action -eq 'stop'){Invoke-DemoCompose stop;return}
Invoke-DemoCompose config --quiet
if($Action -eq 'config'){Write-Output "Set GEMINI_API_KEY in $state/api.env";return}
function Read-DemoCounts {
 (Invoke-DemoCompose exec -T postgres psql -U finagent -Atc 'select (select count(*) from price_bars),(select count(*) from market_features),(select count(*) from source_documents)')
}
if($Action -eq 'setup'){
 if(!(Select-String -Quiet -Path "$state/api.env" -Pattern '^GEMINI_API_KEY=\S+')){throw "Set GEMINI_API_KEY in $state/api.env"}
 if((Get-FileHash "$dir/manifest.json").Hash -ne ((Get-Content "$dir/checksums.sha256" -Raw) -split ' ')[0]){throw 'Manifest mismatch'}
 $manifest=Get-Content -Raw "$dir/manifest.json"|ConvertFrom-Json -AsHashtable
 if($manifest.db -ne '0025_portfolio_ai_consent'){throw 'Wrong snapshot'}
 foreach($item in $manifest.files.GetEnumerator()){
  if((Get-FileHash -LiteralPath "$dir/$($item.Key)").Hash -ne $item.Value[1]){throw "Bad file: $($item.Key)"}
 }
 Invoke-DemoDocker load -i "$dir/minio.tar"
 Invoke-DemoCompose build api frontend financial-etl admin-web
 Invoke-DemoDocker build --build-arg "BASE_IMAGE=$Project-backend" -t "$Project-news-sync" -f infra/docker/news-sync/Dockerfile .
 Invoke-DemoCompose up -d --wait postgres
 $v=Invoke-DemoCompose exec -T postgres psql -U finagent -Atc "select to_regclass('public.alembic_version')"
 if(!$v){Invoke-DemoCompose run --rm --no-deps market-init alembic upgrade 0025_portfolio_ai_consent}
 $counts=Read-DemoCounts
 if($counts -eq '0|0|0'){
  $ver=Invoke-DemoCompose exec -T postgres psql -U finagent -Atc 'select version_num from alembic_version'
  if($ver -ne $manifest.db){throw 'Unexpected migration. Use a new demo project.'}
  Invoke-DemoCompose cp "$dir/public.dump" postgres:/tmp/public.dump
  Invoke-DemoCompose exec -T postgres sh -ec 'pg_restore -l /tmp/public.dump | grep -v alembic_version >/tmp/toc; pg_restore --single-transaction -L /tmp/toc -U finagent -d finagent /tmp/public.dump'
  if((Read-DemoCounts) -ne '1194070|1194070|614'){throw 'Unexpected imported counts'}
 } elseif(!(Test-Path "$state/restored") -and $counts -ne '1194070|1194070|614'){throw 'Unknown database. Choose another project.'}
 '4684b96'|Set-Content "$state/restored"
 Invoke-DemoCompose up -d financial-minio financial-qdrant
 Start-Sleep -Seconds 6
 Invoke-DemoCompose run --rm --no-deps financial-etl python -c "import boto3,os; e=os.environ; s=boto3.client('s3',endpoint_url=e['BCTC_MINIO_ENDPOINT_URL'],aws_access_key_id=e['BCTC_MINIO_ACCESS_KEY'],aws_secret_access_key=e['BCTC_MINIO_SECRET_KEY']); b=e['BCTC_MINIO_BUCKET']; s.create_bucket(Bucket=b) if b not in [i['Name'] for i in s.list_buckets()['Buckets']] else None"
 foreach($task in 'sync','hydrate-cache'){
  $extra=@()
  if($task -eq 'hydrate-cache'){$extra=@('--output','/var/lib/astrofi/verified-pdf-cache')}
  Invoke-DemoCompose run --rm --no-deps financial-etl python -m scripts.financial_pdf_minio --artifact-dir /tmp/proof $task --release /srv/financial/release/release.json @extra
 }
 $sha=(Get-Content "$dir/release/inventory.json" -Raw|ConvertFrom-Json).bundle_manifest_sha256
 Invoke-DemoCompose run --rm --no-deps -v "${dir}/release:/srv/financial/release:ro" --entrypoint python news-sync -m scripts.prepare_financial_dense_qdrant --release /srv/financial/release/release.json --bundle-manifest-sha256 $sha --url http://financial-qdrant:6333 --output /tmp/vector.json
}
$apiPort=Invoke-DemoCompose config --format json | ConvertFrom-Json | ForEach-Object { $_.services.api.ports[0].published }
$webPort=Invoke-DemoCompose config --format json | ConvertFrom-Json | ForEach-Object { $_.services.frontend.ports[0].published }
if($Action -in 'setup','start'){
 if(!(Test-Path "$state/restored")){throw 'Run setup first'}
 $services=@('frontend','rss-worker','news-sync','news-seaweed','qdrant','financial-minio','financial-qdrant','searxng','prefect','financial-etl')
 if($Admin){$services+='admin-web'}
 Invoke-DemoCompose up -d --no-build @services
}
Invoke-DemoCompose ps -a
$required=@('postgres','api','frontend','rss-worker','news-sync','news-seaweed','qdrant','financial-minio','financial-qdrant','searxng','prefect','financial-etl')
if($Admin){$required+=@('admin-api','admin-web')}
$limit=if($Action -eq 'check'){1}else{120}
$probeKey=[guid]::NewGuid().ToString('N')
for($i=0;$i -lt $limit;$i++){
 $running=@(Invoke-DemoCompose ps --status running --services)
 $missing=@($required|Where-Object {$_ -notin $running})
 $reason="Waiting for services $($missing -join ', ')"
 if(!$missing.Count){
  try {
   $url="http://127.0.0.1:$webPort/api/v1"
   $reason='Web proxy or API unavailable'
   $ready=Invoke-RestMethod "$url/ready" -TimeoutSec 5
   $reason='Financial worker is still warming up or no report is ready'
   $reports=Invoke-RestMethod "$url/financial-reports" -TimeoutSec 6 -Headers @{'X-Conversation-Key'=$probeKey}
   if($ready.status -eq 'ready' -and $reports.worker_startup -eq 'ready' -and @($reports.documents|Where-Object status -eq 'ready').Count){
    $reason=$null
    break
   }
  }catch{ Write-Verbose $reason }
 }
 if($i+1 -lt $limit){Start-Sleep 3}
}
if($reason){throw "$reason. Inspect compose logs and run check again. Do not re-import data."}
Read-DemoCounts
Invoke-DemoCompose exec -T postgres psql -U finagent -c 'select status,count(*) from news_sync group by status'
Invoke-RestMethod "http://127.0.0.1:$apiPort/api/v1/ready"
(Invoke-WebRequest "http://127.0.0.1:$webPort" -UseBasicParsing).StatusCode

} finally {Pop-Location}
