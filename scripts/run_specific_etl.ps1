<#
.SYNOPSIS
    Run POS ETL pipeline for sales and/or payments data.

.DESCRIPTION
    This script orchestrates the ETL (Extract, Transform, Load) pipeline for
    POS sales and payment reports. It supports:
    - Sales detail reports (Extract -> Transform -> Load)
    - Payment reports (Extract -> Transform -> Load)
    - Both pipelines in sequence
    - Selective step execution (E, T, L, or combinations)

    The script can process multiple branches (sucursales) and date ranges,
    with progress logging and error handling.

.PARAMETER None
    All configuration is done via script variables in the USER CONFIG section.

.CONFIGURATION
    Edit the USER CONFIG section at the top of the script:
    - Start: Start date for data extraction (YYYY-MM-DD)
    - End: End date for data extraction (YYYY-MM-DD)
    - Sucursales: Array of branch names to process
    - PipelineMode: "Sales", "Payments", or "Both"
    - Steps: "E", "T", "L", or combinations (e.g., "ETL", "ET", "L")
    - PythonExe: Python executable name (default: "python")
    - Verbose: Enable detailed logging ($true or $false)

.EXAMPLE
    # Run full sales pipeline for all branches
    $PipelineMode = "Sales"
    $Steps = "ETL"
    .\scripts\run_specific_etl.ps1

.EXAMPLE
    # Only extract payments data (no cleaning/aggregation)
    $PipelineMode = "Payments"
    $Steps = "E"
    .\scripts\run_specific_etl.ps1

.NOTES
    - Requires Python environment with pos_etl module installed
    - Script must be run from project root or scripts directory
    - Date format: YYYY-MM-DD (e.g., "2025-11-03")
    - Steps: E=Extract, T=Transform, L=Load
#>

# run_specific_etl.ps1
# POS ETL pipeline runner for sales and payments
$ErrorActionPreference = "Stop"

<#
.SYNOPSIS
    Import secrets from utils/secrets.env file with fallback to environment variables.

.DESCRIPTION
    Attempts to load environment variables from utils/secrets.env file.
    If the file doesn't exist or a variable isn't found, falls back to
    existing environment variables. Only sets variables that aren't already set.

.PARAMETER SecretsFile
    Path to the secrets.env file (default: utils/secrets.env relative to script)

.EXAMPLE
    Import-SecretsFromEnv
#>
function Import-SecretsFromEnv {
    param(
        [string]$SecretsFile = $null
    )
    
    # Resolve project paths (script is in ./scripts, root is one level up)
    $ScriptDir = $PSScriptRoot
    $ProjectRoot = Split-Path -Parent $ScriptDir
    
    # Default to utils/secrets.env if not provided
    if (-not $SecretsFile) {
        $SecretsFile = Join-Path $ProjectRoot "utils\secrets.env"
    }
    
    # Try to load from secrets.env file
    if (Test-Path $SecretsFile) {
        Write-Host "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] Loading secrets from $SecretsFile"
        Get-Content $SecretsFile | ForEach-Object {
            # Skip empty lines and comments
            $line = $_.Trim()
            if ($line -and -not $line.StartsWith("#")) {
                # Parse KEY=VALUE format
                if ($line -match '^([^=]+)=(.*)$') {
                    $key = $matches[1].Trim()
                    $value = $matches[2].Trim()
                    # Remove quotes if present
                    if ($value.StartsWith('"') -and $value.EndsWith('"')) {
                        $value = $value.Substring(1, $value.Length - 2)
                    }
                    # Only set if not already set in environment
                    if (-not (Get-Item "Env:$key" -ErrorAction SilentlyContinue)) {
                        Set-Item -Path "Env:$key" -Value $value
                    }
                }
            }
        }
    } else {
        Write-Host "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] WARNING: secrets.env not found at $SecretsFile, using environment variables only"
    }
}

# Load secrets from utils/secrets.env (with fallback to environment variables)
Import-SecretsFromEnv

# ================== USER CONFIG (EDIT HERE) ==================
# Date range (used for both sales and payments)
$Start = "2025-11-03"
$End   = "2025-11-09"

# Sucursales by NAME, used for BOTH SALES and PAYMENTS.
# For payments, codes are auto-resolved from sucursales.json by exact key match.
#$Sucursales = @("QIN")
# Example:
$Sucursales = @("Kavia", "Punto Valle", "QIN", "Zambrano", "Carreta", "Nativa", "CrediClub")

# Pipeline mode: "Sales", "Payments", or "Both"
$PipelineMode = "Sales"

# Steps to run (any combination of letters "E", "T", "L"):
#   E  = Extract only
#   ET = Extract + Transform
#   ETL = full pipeline
#   L  = just Load
$Steps = "ETL"

# Optional: choose Python executable name
$PythonExe = "python"

# Verbose/debug mode: Set to $true to enable detailed logging from Python scripts
$Verbose = $true
# ============================================================

<#
.SYNOPSIS
    Get current timestamp in standard format.

.DESCRIPTION
    Returns current date/time formatted as "yyyy-MM-dd HH:mm:ss" for consistent logging.

.OUTPUTS
    String: Formatted timestamp.
#>
function ts {
    Get-Date -Format "yyyy-MM-dd HH:mm:ss"
}

<#
.SYNOPSIS
    Write a log message with timestamp.

.DESCRIPTION
    Writes a message to the console with a timestamp prefix for consistent logging.

.PARAMETER Message
    The message to log.

.EXAMPLE
    log "Starting ETL pipeline..."
#>
function log {
    param([string]$Message)
    Write-Host "[$(ts)] $Message"
}

trap {
    log "ERROR: Script failed: $($_.Exception.Message)"
    exit 1
}

# Normalize step flags
$stepsUpper   = $Steps.ToUpper()
$DoExtract    = $stepsUpper.Contains("E")
$DoTransform  = $stepsUpper.Contains("T")
$DoLoad       = $stepsUpper.Contains("L")

if (-not ($DoExtract -or $DoTransform -or $DoLoad)) {
    log "WARNING: No steps selected (Steps='$Steps'). Nothing to do."
    exit 0
}

# --- Resolve project paths (script is in ./scripts, root is one level up) ---
$ScriptDir   = $PSScriptRoot
$ProjectRoot = Split-Path -Parent $ScriptDir

$DataDir        = Join-Path $ProjectRoot "data"

# SALES paths
$RawSalesRoot   = Join-Path $DataDir "a_raw\sales"
$CleanSalesDir  = Join-Path $DataDir "b_clean\sales"
$ProcessedDir   = Join-Path $DataDir "c_processed"
$ProcessedSalesDir = Join-Path $ProcessedDir "sales"
$TicketSalesCSV = Join-Path $ProcessedSalesDir "sales_by_ticket.csv"
$AggregateSales = Join-Path $ProcessedSalesDir "aggregate_sales.csv"

# PAYMENTS (single-run testing) paths
$RawPaymentsSingleRoot   = Join-Path $DataDir "a_raw\payments\single"
$CleanPaymentsRoot       = Join-Path $DataDir "b_clean\payments"
$CleanPaymentsSingleRoot = Join-Path $CleanPaymentsRoot "single"

# Date tag for folder names
$StartDate = [datetime]::Parse($Start)
$WeekTag   = $StartDate.ToString("MM-dd")

$SalesOutDir       = Join-Path $RawSalesRoot            ("downloads-" + $WeekTag)
$PaymentsOutDir    = Join-Path $RawPaymentsSingleRoot   ("downloads-" + $WeekTag)
$CleanPaymentsDir  = Join-Path $CleanPaymentsSingleRoot ("clean-" + $WeekTag)
$AggregatePayments = Join-Path $ProcessedDir "aggregated_payments_single.csv"

# Python package paths
$UtilsDir       = Join-Path $ProjectRoot "utils"
$SucursalesJson = Join-Path $UtilsDir "sucursales.json"
$SrcDir         = Join-Path $ProjectRoot "src"

# --- Make sure Python can see src/pos_etl ---
if ($env:PYTHONPATH) {
    $env:PYTHONPATH = "$SrcDir$([IO.Path]::PathSeparator)$($env:PYTHONPATH)"
} else {
    $env:PYTHONPATH = $SrcDir
}

# --- Environment for the Python scripts (used by HTTP_extraction etc.) ---
# WS_USER and WS_PASS are loaded from utils/secrets.env or environment variables above.
# You can override by setting environment variables before running the script.
$env:WS_SUCURSALES = $SucursalesJson

# --- Load sucursales.json for resolving payment codes ---
if (-not (Test-Path $SucursalesJson)) {
    log "ERROR: sucursales.json not found at $SucursalesJson"
    exit 1
}

$SucConfig = Get-Content -Raw -Path $SucursalesJson | ConvertFrom-Json

function Get-PaymentCodeForBranch {
    param(
        [string]$BranchName,
        $SucConfigObject
    )

    # Exact key match only: "QIN" -> entry "QIN" (NOT "QIN_OLD")
    $prop = $SucConfigObject.PSObject.Properties |
        Where-Object { $_.Name -eq $BranchName }

    if (-not $prop) {
        return $null
    }

    $code = [string]$prop.Value.code
    if (-not $code) {
        return $null
    }

    return $code
}

# Build map: BranchName -> [code] for PAYMENTS (single code per exact name)
$BranchCodeMap = @{}
foreach ($branch in $Sucursales) {
    $code = Get-PaymentCodeForBranch -BranchName $branch -SucConfigObject $SucConfig
    if (-not $code) {
        log "WARNING: [PAYMENTS] No code found in sucursales.json for branch '$branch'"
        continue
    }
    # store as single-element array to keep loop logic simple
    $BranchCodeMap[$branch] = ,$code
}

# Prepare common dirs
log "Preparing folders under $ProjectRoot"
New-Item -ItemType Directory -Force -Path $DataDir                 | Out-Null
New-Item -ItemType Directory -Force -Path $RawSalesRoot            | Out-Null
New-Item -ItemType Directory -Force -Path $RawPaymentsSingleRoot   | Out-Null
New-Item -ItemType Directory -Force -Path $CleanSalesDir           | Out-Null
New-Item -ItemType Directory -Force -Path $CleanPaymentsSingleRoot | Out-Null
New-Item -ItemType Directory -Force -Path $ProcessedDir            | Out-Null
New-Item -ItemType Directory -Force -Path $ProcessedSalesDir       | Out-Null

# For SALES: clear outputs only if corresponding steps will run
if ($PipelineMode -in @("Sales", "Both")) {
    if ($DoTransform) {
        Get-ChildItem -Path $CleanSalesDir -Filter *.csv -ErrorAction Ignore |
            Remove-Item -Force -ErrorAction Ignore
    }
    if ($DoLoad) {
        Remove-Item $TicketSalesCSV -Force -ErrorAction Ignore
        Remove-Item $AggregateSales -Force -ErrorAction Ignore
    }
}

# For PAYMENTS: clear outputs only if corresponding steps will run
if ($PipelineMode -in @("Payments", "Both")) {
    if ($DoTransform) {
        Get-ChildItem -Path $CleanPaymentsDir -Filter *.csv -ErrorAction Ignore |
            Remove-Item -Force -ErrorAction Ignore
    }
    if ($DoLoad) {
        Remove-Item $AggregatePayments -Force -ErrorAction Ignore
    }
}

# Always run Python in project root
Set-Location $ProjectRoot

# ============================================================
# SALES PIPELINE (Detail reports)
# ============================================================
if ($PipelineMode -in @("Sales", "Both")) {
    log "=== SALES PIPELINE (Steps: $Steps) ==="

    $TotalSales = $Sucursales.Count

    # --------- E: Extract ---------
    if ($DoExtract) {
        $stepStart = Get-Date
        log "START: [SALES] Downloading reports ($Start..$End) -> $SalesOutDir for $TotalSales sucursales"
        New-Item -ItemType Directory -Force -Path $SalesOutDir | Out-Null

        $i = 0
        foreach ($S in $Sucursales) {
            $i++
            log "  [$i/$TotalSales] Downloading SALES: $S"

            & $PythonExe -m pos_etl.a_extract.HTTP_extraction `
                --report Detail `
                --sucursal "$S" `
                --start "$Start" `
                --end "$End" `
                --outdir "$SalesOutDir"
        }

        $elapsed = [int]((Get-Date) - $stepStart).TotalSeconds
        log "DONE: [SALES] Downloading in ${elapsed}s"
    } else {
        log "SKIP: [SALES] Extract (E) disabled."
    }

    # --------- T: Transform (clean) ---------
    if ($DoTransform) {
        $stepStart = Get-Date
        log "START: [SALES] Cleaning raw files from $SalesOutDir -> $CleanSalesDir"

        & $PythonExe -m pos_etl.b_transform.pos_excel_sales_details_cleaner `
            --input-dir "$SalesOutDir" `
            --recursive `
            --outdir "$CleanSalesDir"

        $elapsed = [int]((Get-Date) - $stepStart).TotalSeconds
        log "DONE: [SALES] Cleaning in ${elapsed}s"
    } else {
        log "SKIP: [SALES] Transform (T) disabled."
    }

    # --------- L: Load (aggregate) ---------
    if ($DoLoad) {
        # Step 1: Aggregate by ticket
        $stepStart = Get-Date
        log "START: [SALES] Aggregating item-wise CSVs by ticket -> $TicketSalesCSV"

        $ticketArgs = @(
            "-m", "pos_etl.c_load.aggregate_sales_details_by_ticket",
            "--input-dir", "$CleanSalesDir",
            "--recursive",
            "-o", "$TicketSalesCSV"
        )
        if ($Verbose) {
            $ticketArgs += "--verbose"
        }
        & $PythonExe $ticketArgs

        $elapsed = [int]((Get-Date) - $stepStart).TotalSeconds
        log "DONE: [SALES] Ticket aggregation in ${elapsed}s"

        # Step 2: Aggregate by group
        $stepStart = Get-Date
        log "START: [SALES] Aggregating ticket CSV by group -> $AggregateSales"

        $groupArgs = @(
            "-m", "pos_etl.c_load.aggregate_sales_details_by_group",
            "-i", "$TicketSalesCSV",
            "-o", "$AggregateSales"
        )
        if ($Verbose) {
            $groupArgs += "--verbose"
        }
        & $PythonExe $groupArgs

        $elapsed = [int]((Get-Date) - $stepStart).TotalSeconds
        log "DONE: [SALES] Group aggregation in ${elapsed}s"
    } else {
        log "SKIP: [SALES] Load (L) disabled."
    }

    log "SALES pipeline finished."
    log "  Raw (this run): $SalesOutDir"
    log "  Clean:          $CleanSalesDir"
    log "  Tickets:        $TicketSalesCSV"
    log "  Aggregate:      $AggregateSales"
}

# ============================================================
# PAYMENTS PIPELINE (single-file style, codes from sucursales.json)
# ============================================================
if ($PipelineMode -in @("Payments", "Both")) {
    log "=== PAYMENTS PIPELINE (Steps: $Steps) ==="

    # Count how many codes we actually found
    $TotalPay = 0
    foreach ($codes in $BranchCodeMap.Values) {
        $TotalPay += $codes.Count
    }

    # --------- E: Extract (download Payments_*.xlsx) ---------
    if ($DoExtract) {
        $stepStart = Get-Date
        log "START: [PAYMENTS] Downloading payments ($Start..$End) -> $PaymentsOutDir for $TotalPay codes ($($BranchCodeMap.Keys -join ', '))"
        New-Item -ItemType Directory -Force -Path $PaymentsOutDir | Out-Null

        $j = 0
        foreach ($branch in $BranchCodeMap.Keys) {
            $codes = $BranchCodeMap[$branch]
            foreach ($code in $codes) {
                $j++
                log "  [$j/$TotalPay] Downloading PAYMENTS for branch '$branch' (code=$code)"

                & $PythonExe -m pos_etl.a_extract.HTTP_extraction `
                    --report Payments `
                    --sucursal-id "$code" `
                    --start "$Start" `
                    --end "$End" `
                    --outdir "$PaymentsOutDir"
            }
        }

        $elapsed = [int]((Get-Date) - $stepStart).TotalSeconds
        log "DONE: [PAYMENTS] Downloading in ${elapsed}s"
    } else {
        log "SKIP: [PAYMENTS] Extract (E) disabled."
    }

    # --------- T: Transform (clean, one file at a time) ---------
    if ($DoTransform) {
        $stepStart = Get-Date
        log "START: [PAYMENTS] Cleaning raw payment files from $PaymentsOutDir -> $CleanPaymentsDir"

        New-Item -ItemType Directory -Force -Path $CleanPaymentsDir | Out-Null

        $files = Get-ChildItem -Path $PaymentsOutDir -Filter "Payments_*.xlsx" -File -ErrorAction Ignore
        if (-not $files) {
            log "WARNING: [PAYMENTS] No Payments_*.xlsx files found in $PaymentsOutDir"
        } else {
            $k = 0
            foreach ($f in $files) {
                $k++
                log "  [$k/$($files.Count)] Cleaning $($f.Name)"

                $cleanerArgs = @(
                    "-m", "pos_etl.b_transform.pos_excel_payments_cleaner",
                    "--input", "$($f.FullName)",
                    "--outdir", "$CleanPaymentsDir"
                )
                if ($Verbose) {
                    $cleanerArgs += "--verbose"
                }
                & $PythonExe $cleanerArgs
            }
        }

        $elapsed = [int]((Get-Date) - $stepStart).TotalSeconds
        log "DONE: [PAYMENTS] Cleaning in ${elapsed}s"
    } else {
        log "SKIP: [PAYMENTS] Transform (T) disabled."
    }

    # --------- L: Load (aggregate payments) ---------
    if ($DoLoad) {
        $stepStart = Get-Date
        log "START: [PAYMENTS] Aggregating cleaned payments from $CleanPaymentsDir -> $AggregatePayments"

        & $PythonExe -m pos_etl.c_load.aggregate_payments_by_day `
            --input-dir "$CleanPaymentsDir" `
            --recursive `
            --out "$AggregatePayments"

        $elapsed = [int]((Get-Date) - $stepStart).TotalSeconds
        log "DONE: [PAYMENTS] Aggregating in ${elapsed}s"
    } else {
        log "SKIP: [PAYMENTS] Load (L) disabled."
    }

    log "PAYMENTS pipeline finished."
    log "  Raw (this run): $PaymentsOutDir"
    log "  Clean:          $CleanPaymentsDir"
    log "  Aggregate:      $AggregatePayments"
}

log "ALL REQUESTED PIPELINES DONE."
