param(
    [string]$BackupDir = ".\deploy\backup\dumps",
    [int]$RetentionDays = 30,
    [string]$Database = "qistara_inventory",
    [string]$User = "qistara",
    [string]$Container = "qistara_tech-postgres-1",
    [string]$BackendContainer = "qistara_tech-backend-1"
)

$ErrorActionPreference = "Stop"
$resolvedDir = (New-Item -ItemType Directory -Force -Path $BackupDir).FullName
$stamp = (Get-Date).ToUniversalTime().ToString("yyyyMMddTHHmmssZ")
$fileName = "qistara_inventory_$stamp.dump"
$outFile = Join-Path $resolvedDir $fileName

cmd /c "docker exec $Container pg_dump -U $User -d $Database -Fc > `"$outFile`""
if ($LASTEXITCODE -ne 0) {
    throw "pg_dump failed with exit code $LASTEXITCODE"
}

$hash = (Get-FileHash -Path $outFile -Algorithm SHA256).Hash
"$hash  $fileName" | Set-Content -Path "$outFile.sha256"

# Uploaded documents (invoice images / PDFs) live in the backend's attachments volume.
$docsName = "qistara_attachments_$stamp.tar.gz"
$docsFile = Join-Path $resolvedDir $docsName
cmd /c "docker exec $BackendContainer tar czf - -C /app/data attachments > `"$docsFile`""
if ($LASTEXITCODE -ne 0) {
    throw "attachments backup failed with exit code $LASTEXITCODE"
}

$cutoff = (Get-Date).AddDays(-$RetentionDays)
Get-ChildItem -Path $resolvedDir -Include "qistara_inventory_*.dump*", "qistara_attachments_*.tar.gz" -Recurse |
    Where-Object { $_.LastWriteTime -lt $cutoff } |
    Remove-Item -Force

Write-Output "Backup created: $outFile"
Write-Output "Documents backup: $docsFile"
