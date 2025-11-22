<#
.SYNOPSIS
    Daily payments forecasting pipeline with Telegram notifications.

.DESCRIPTION
    This script orchestrates the complete daily forecasting workflow:
    1. Runs the Python forecasting pipeline (downloads data, trains models, generates forecasts)
    2. Captures output and errors for logging
    3. Sends formatted error notifications to Telegram if the pipeline fails

    The script is designed to be run via Windows Task Scheduler for automated daily execution.
    It handles error capture, logging, and Telegram notifications with HTML formatting.

.PARAMETER None
    All configuration is done via environment variables and script variables.

.CONFIGURATION
    Edit the USER CONFIG section at the top of the script:
    - TELEGRAM_BOT_TOKEN: Telegram bot token (get from @BotFather)
    - TELEGRAM_CHAT_ID: Telegram chat ID (get from bot API)
    - WS_USER: POS API username
    - WS_PASS: POS API password
    - PythonExe: Python executable name (default: "python")

.EXAMPLE
    .\scripts\run_daily_forecast.ps1

.NOTES
    - Requires Python environment with pos_forecasting module installed
    - Telegram credentials are optional (forecasts will still be generated)
    - Script must be run from project root or scripts directory
    - Error messages are truncated to 3000 chars for Telegram (4096 char limit)

#>

# run_daily_forecast.ps1
# Daily payments forecasting pipeline with Telegram notifications
# Can be scheduled via Windows Task Scheduler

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
# Telegram Bot Configuration
# Get these from:
# - Bot Token: Create a bot via @BotFather on Telegram
# - Chat ID: Send a message to your bot, then visit: https://api.telegram.org/bot<YOUR_BOT_TOKEN>/getUpdates
# Secrets are loaded from utils/secrets.env or environment variables above.
# You can override by setting environment variables before running the script.

# POS API credentials (for payments data download)
# Secrets are loaded from utils/secrets.env or environment variables above.
# You can override by setting environment variables before running the script.

# Optional: choose Python executable name
$PythonExe = "python"

# Optional: Enable verbose logging for debugging
# Set to "true" (case-insensitive) to enable --verbose flag
# Can also be set via environment variable FORECAST_VERBOSE
if (-not $env:FORECAST_VERBOSE) {
    $env:FORECAST_VERBOSE = "false"  # Default to false
}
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
    log "Starting pipeline..."
#>
function log {
    param([string]$Message)
    Write-Host "[$(ts)] $Message"
}

trap {
    log "ERROR: Script failed: $($_.Exception.Message)"
    log "Stack trace: $($_.ScriptStackTrace)"
    exit 1
}

# --- Resolve project paths (script is in ./scripts, root is one level up) ---
$ScriptDir   = $PSScriptRoot
$ProjectRoot = Split-Path -Parent $ScriptDir

$UtilsDir       = Join-Path $ProjectRoot "utils"
$SucursalesJson = Join-Path $UtilsDir "sucursales.json"
$SrcDir         = Join-Path $ProjectRoot "src"

# --- Validate required files ---
if (-not (Test-Path $SucursalesJson)) {
    log "ERROR: sucursales.json not found at $SucursalesJson"
    exit 1
}

# --- Validate Telegram credentials ---
if ($env:TELEGRAM_BOT_TOKEN -eq "YOUR_BOT_TOKEN_HERE" -or -not $env:TELEGRAM_BOT_TOKEN) {
    log "WARNING: TELEGRAM_BOT_TOKEN not set. Forecasts will be generated but not sent to Telegram."
}

if ($env:TELEGRAM_CHAT_ID -eq "YOUR_CHAT_ID_HERE" -or -not $env:TELEGRAM_CHAT_ID) {
    log "WARNING: TELEGRAM_CHAT_ID not set. Forecasts will be generated but not sent to Telegram."
}

# --- Set environment variables for Python scripts ---
$env:WS_SUCURSALES = $SucursalesJson

# --- Make sure Python can see src/pos_etl and src/pos_forecasting ---
if ($env:PYTHONPATH) {
    $env:PYTHONPATH = "$SrcDir$([IO.Path]::PathSeparator)$($env:PYTHONPATH)"
} else {
    $env:PYTHONPATH = $SrcDir
}

# --- Change to project root ---
Set-Location $ProjectRoot

# --- Run the forecasting pipeline ---
log "Starting daily payments forecasting pipeline..."
log "Project root: $ProjectRoot"
log "Python executable: $PythonExe"
log "PYTHONPATH: $env:PYTHONPATH"
if ($env:FORECAST_VERBOSE -eq "true" -or $env:FORECAST_VERBOSE -eq "True" -or $env:FORECAST_VERBOSE -eq "TRUE") {
    log "Verbose mode: ENABLED (FORECAST_VERBOSE=$($env:FORECAST_VERBOSE))"
} else {
    log "Verbose mode: DISABLED (set FORECAST_VERBOSE=true to enable)"
}

# Initialize variables for error handling
$pythonOutput = ""
$exitCode = 0
$pipelineError = $null

try {
    $pipelineStart = Get-Date
    
    # Run the Python module and stream output in real-time while also capturing it
    # Use 2>&1 to redirect stderr to stdout so we capture everything
    # Note: External commands don't throw exceptions in PowerShell by default,
    # so we need to check $LASTEXITCODE after execution
    # Temporarily change error action to continue so we can capture output even on failure
    $oldErrorAction = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    
    # Check if verbose mode is enabled
    $verboseEnabled = $env:FORECAST_VERBOSE -eq "true" -or $env:FORECAST_VERBOSE -eq "True" -or $env:FORECAST_VERBOSE -eq "TRUE"
    if ($verboseEnabled) {
        log "Verbose mode enabled (FORECAST_VERBOSE=$($env:FORECAST_VERBOSE))"
    }
    
    # Build Python command arguments
    $pythonArgs = @("-u", "-m", "pos_forecasting.daily_forecast_pipeline")
    if ($verboseEnabled) {
        $pythonArgs += "--verbose"
    }
    
    # Stream output in real-time and capture it simultaneously
    # Use -u flag for unbuffered Python output so it streams immediately
    $script:pythonOutput = ""
    & $PythonExe $pythonArgs 2>&1 | ForEach-Object {
        # Display each line immediately
        Write-Host $_
        # Also capture it for error handling (use script scope to ensure variable is accessible)
        # Convert to string explicitly to handle ErrorRecord objects from stderr redirection
        $script:pythonOutput += [string]$_ + "`n"
    }
    $exitCode = $LASTEXITCODE
    # Copy back to local scope for use in error handling
    $pythonOutput = $script:pythonOutput
    
    # Restore error action
    $ErrorActionPreference = $oldErrorAction
    
    # Check if Python exited with an error code
    if ($exitCode -ne 0) {
        $pipelineError = "Python script exited with code $exitCode"
        throw $pipelineError
    }
    
    $pipelineEnd = Get-Date
    $duration = $pipelineEnd - $pipelineStart
    
    log "Pipeline completed successfully in $($duration.TotalSeconds) seconds"
    exit 0
    
} catch {
    if (-not $pipelineError) {
        $pipelineError = $_.Exception.Message
    }
    log "ERROR: Pipeline execution failed: $pipelineError"
    log "Exception type: $($_.Exception.GetType().FullName)"
    
    # Log the Python output for debugging
    if ($pythonOutput) {
        log "Python output captured (length: $($pythonOutput.Length) chars)"
        # Log last 20 lines to console for debugging
        $outputLines = $pythonOutput -split "`r?`n"
        $lastLines = if ($outputLines.Count -gt 20) { 
            $outputLines[-20..-1] 
        } else { 
            $outputLines 
        }
        log "Last 20 lines of Python output:"
        $lastLines | ForEach-Object { log "  $_" }
    } else {
        log "WARNING: No Python output captured"
    }
    
    <#
    .SYNOPSIS
        Escape HTML special characters for safe Telegram HTML formatting.

    .DESCRIPTION
        Escapes HTML special characters (&, <, >) to prevent HTML injection
        and ensure proper rendering in Telegram messages. Must escape &
        first to avoid double-escaping.

    .PARAMETER text
        Text to escape.

    .OUTPUTS
        String: HTML-escaped text.
    #>
    function ConvertTo-HtmlEscaped {
        param([string]$text)
        if (-not $text) { return "" }
        # Escape in correct order: & first, then < and >
        # This prevents double-escaping (e.g., &amp;lt; instead of &lt;)
        $text = $text -replace '&', '&amp;'
        $text = $text -replace '<', '&lt;'
        $text = $text -replace '>', '&gt;'
        return $text
    }
    
    # Build comprehensive error message using HTML formatting
    # Use simple text symbol to avoid encoding issues
    $errorMsg = "[ERROR] <b>Forecast Pipeline Error</b>`n`n"
    
    # Determine the actual error content
    # If we have Python output, use that (it contains the full traceback)
    # Otherwise, use the exception message
    $errorContent = ""
    if ($pythonOutput -and $pythonOutput.Trim()) {
        log "Using Python output for error message (length: $($pythonOutput.Length))"
        # Extract error lines from Python output
        $outputLines = $pythonOutput -split "`r?`n"
        
        # Look for actual Python traceback pattern: "Traceback (most recent call last):"
        # Also look for Python exception types (Error, Exception, etc.)
        $tracebackStart = -1
        $errorLineIndex = -1
        
        # First, search from the end backwards for the traceback pattern
        for ($i = $outputLines.Count - 1; $i -ge 0; $i--) {
            $line = $outputLines[$i]
            # Look for "Traceback (most recent call last):" pattern first (this is the start)
            if ($line -match 'Traceback\s*\(most recent call last\)\s*:') {
                $tracebackStart = $i
                log "Found traceback pattern at line ${i}"
                break
            }
        }
        
        # If we found a traceback, look for the error message after it
        # If we didn't find a traceback, look for the error message
        if ($tracebackStart -ge 0) {
            # Look forward from traceback to find the error message
            for ($i = $tracebackStart; $i -lt $outputLines.Count; $i++) {
                $line = $outputLines[$i]
                if ($line -match '^\s*[\w]+Error\s*:|^\s*[\w]+Exception\s*:') {
                    $errorLineIndex = $i
                    log "Found error message at line ${i}: $line"
                    break
                }
            }
        } else {
            # No traceback found, search backwards for error message
            for ($i = $outputLines.Count - 1; $i -ge 0; $i--) {
                $line = $outputLines[$i]
                if ($line -match '^\s*[\w]+Error\s*:|^\s*[\w]+Exception\s*:') {
                    $errorLineIndex = $i
                    log "Found error message at line ${i} (no traceback found): $line"
                    # Look backwards from error to see if there's a traceback we missed
                    for ($j = $i - 1; $j -ge [Math]::Max(0, $i - 20); $j--) {
                        if ($outputLines[$j] -match 'Traceback') {
                            $tracebackStart = $j
                            log "Found traceback at line ${j} (before error)"
                            break
                        }
                    }
                    break
                }
            }
        }
        
        # Determine the start line for extraction
        $extractStart = if ($tracebackStart -ge 0) { $tracebackStart } elseif ($errorLineIndex -ge 0) { $errorLineIndex } else { -1 }
        
        # If we found a traceback or error, extract from there
        if ($extractStart -ge 0) {
            log "Extracting error from line $extractStart to end"
            # Get from start to end (up to 60 lines to capture full error and traceback)
            $maxErrorLines = 60
            $endLine = [Math]::Min($extractStart + $maxErrorLines - 1, $outputLines.Count - 1)
            $errorLines = $outputLines[$extractStart..$endLine]
            $errorContent = $errorLines -join "`n"
            log "Extracted $($errorLines.Count) lines of error content (from line $extractStart to $endLine)"
        } else {
            # No clear traceback found, but exit code indicates error
            # Look for any error-like patterns in the last portion of output
            log "No clear traceback found, checking last portion for errors"
            $lastPortion = if ($outputLines.Count -gt 30) { 
                $outputLines[-30..-1] 
            } else { 
                $outputLines 
            }
            
            # Check if any line looks like an error
            $hasError = $false
            foreach ($line in $lastPortion) {
                if ($line -match "Error|Exception|Traceback|Failed|failed") {
                    $hasError = $true
                    break
                }
            }
            
            if ($hasError -or $exitCode -ne 0) {
                # Use last portion if it contains errors or exit code indicates failure
                $errorContent = $lastPortion -join "`n"
                log "Using last $($lastPortion.Count) lines (contains errors or exit code $exitCode)"
            } else {
                # No clear error found, use exception message
                $errorContent = $pipelineError
                log "No clear error in output, using exception message"
            }
        }
    } else {
        log "No Python output available, using exception message"
        # Fall back to exception message
        $errorContent = $pipelineError
    }
    
    # Escape the error content
    $escapedError = ConvertTo-HtmlEscaped $errorContent
    
    # Truncate if too long (but keep more than before)
    if ($escapedError.Length -gt 3000) {
        $escapedError = $escapedError.Substring(0, 3000) + "`n... (truncated - see logs for full error)"
    }
    
    # Always use <pre> for error content to preserve formatting
    $errorMsg += "Pipeline failed:`n<pre>$escapedError</pre>`n"
    
    if ($exitCode -ne 0) {
        $errorMsg += "Exit code: <code>$exitCode</code>`n"
    }
    
    log "Error message prepared (length: $($errorMsg.Length) chars, error content: $($escapedError.Length) chars)"
    
    # Try to send error notification to Telegram if credentials are available
    if ($env:TELEGRAM_BOT_TOKEN -and $env:TELEGRAM_CHAT_ID -and 
        $env:TELEGRAM_BOT_TOKEN -ne "YOUR_BOT_TOKEN_HERE" -and 
        $env:TELEGRAM_CHAT_ID -ne "YOUR_CHAT_ID_HERE") {
        
        # Ensure chat_id is a string (Telegram accepts both string and integer)
        $chatId = $env:TELEGRAM_CHAT_ID.ToString()
        $url = "https://api.telegram.org/bot$($env:TELEGRAM_BOT_TOKEN)/sendMessage"
        
        try {
            # Telegram has a 4096 character limit, so truncate if necessary
            $maxLength = 4000  # Leave some buffer
            if ($errorMsg.Length -gt $maxLength) {
                $errorMsg = $errorMsg.Substring(0, $maxLength) + "`n`n... (truncated)"
            }
            
            # Build payload as hashtable
            $payloadHash = @{
                chat_id = $chatId
                text = $errorMsg
                parse_mode = "HTML"
            }
            
            # Convert to JSON - use -Compress to avoid extra whitespace
            # Use UTF8 encoding to handle special characters properly
            $payload = $payloadHash | ConvertTo-Json -Depth 10 -Compress
            $payloadBytes = [System.Text.Encoding]::UTF8.GetBytes($payload)
            
            log "Sending error notification to Telegram (message length: $($errorMsg.Length) chars)"
            
            # Use Invoke-WebRequest for better control over encoding
            Invoke-WebRequest -Uri $url -Method Post -Body $payloadBytes -ContentType "application/json; charset=utf-8" -ErrorAction Stop | Out-Null
            log "Error notification sent to Telegram successfully"
        } catch {
            $telegramError = $_.Exception.Message
            log "Failed to send error notification to Telegram: $telegramError"
            
            # Try to get more details about the Telegram API error
            if ($_.Exception.Response) {
                try {
                    $stream = $_.Exception.Response.GetResponseStream()
                    $reader = New-Object System.IO.StreamReader($stream)
                    $responseBody = $reader.ReadToEnd()
                    $reader.Close()
                    $stream.Close()
                    log "Telegram API error response: $responseBody"
                    
                    # Try to parse the error response JSON
                    try {
                        $errorJson = $responseBody | ConvertFrom-Json
                        if ($errorJson.description) {
                            log "Telegram API error description: $($errorJson.description)"
                        }
                        if ($errorJson.error_code) {
                            log "Telegram API error code: $($errorJson.error_code)"
                        }
                    } catch {
                        # Not JSON, that's okay
                    }
                } catch {
                    log "Could not read Telegram API error response: $($_.Exception.Message)"
                }
            }
            
            # As a fallback, try sending a simpler plain text message without HTML
            try {
                log "Attempting to send simplified error message (plain text)..."
                $simpleMsg = "[ERROR] Forecast Pipeline Error`n`nPipeline failed. Exit code: $exitCode`n`nError: $($pipelineError.Substring(0, [Math]::Min(500, $pipelineError.Length)))"
                
                $simplePayloadHash = @{
                    chat_id = $chatId
                    text = $simpleMsg
                }
                $simplePayload = $simplePayloadHash | ConvertTo-Json -Compress
                $simplePayloadBytes = [System.Text.Encoding]::UTF8.GetBytes($simplePayload)
                
                Invoke-WebRequest -Uri $url -Method Post -Body $simplePayloadBytes -ContentType "application/json; charset=utf-8" -ErrorAction Stop | Out-Null
                log "Simplified error notification sent to Telegram"
            } catch {
                log "Failed to send simplified error notification: $($_.Exception.Message)"
            }
        }
    }
    
    exit 1
}

