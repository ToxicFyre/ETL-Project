#!/usr/bin/env bash
set -euo pipefail

# ---- EDIT THESE EACH WEEK ----
START="2025-11-17"
END="2025-11-23"
SUCURSALES=("Kavia" "Punto Valle" "QIN" "Zambrano" "Carreta" "Nativa" "CrediClub")

# Verbose/debug mode: Set to "true" to enable detailed logging from Python scripts
VERBOSE="false"
# ------------------------------

ts() { date '+%Y-%m-%d %H:%M:%S'; }
log() { echo "[$(ts)] $*"; }

trap 'log "ERROR: Script failed on line $LINENO"; exit 1' ERR

# --- Resolve project paths (script is in ./scripts, root is one level up) ---
SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"

# Load environment variables from secrets.env with proper CRLF handling
load_secrets_from_env() {
    local secrets_file="$1"
    if [[ ! -f "$secrets_file" ]]; then
        log "WARNING: secrets.env not found at $secrets_file, using environment variables only"
        return 1
    fi
    
    while IFS= read -r line || [[ -n "$line" ]]; do
        # Remove carriage returns from end of line (handle CRLF line endings)
        line="${line%$'\r'}"
        
        # Strip comments (everything after #)
        line="${line%%#*}"
        
        # Trim leading and trailing whitespace
        line="${line#"${line%%[![:space:]]*}"}"
        line="${line%"${line##*[![:space:]]}"}"
        
        # Skip empty lines
        [[ -z "$line" ]] && continue
        
        # Parse KEY=VALUE format
        if [[ "$line" =~ ^([^=]+)=(.*)$ ]]; then
            local key="${BASH_REMATCH[1]}"
            local value="${BASH_REMATCH[2]}"
            
            # Trim key and value
            key="${key#"${key%%[![:space:]]*}"}"
            key="${key%"${key##*[![:space:]]}"}"
            value="${value#"${value%%[![:space:]]*}"}"
            value="${value%"${value##*[![:space:]]}"}"
            
            # Remove surrounding quotes if present
            if [[ "$value" =~ ^\"(.*)\"$ ]]; then
                value="${BASH_REMATCH[1]}"
            elif [[ "$value" =~ ^\'.*\'$ ]]; then
                # Remove single quotes from start and end
                value="${value#\'}"
                value="${value%\'}"
            fi
            
            # Only set if not already set in environment
            if [[ -z "${!key:-}" ]]; then
                export "$key"="$value"
            fi
        fi
    done < "$secrets_file"
}

# Load secrets from utils/secrets.env
load_secrets_from_env "$PROJECT_ROOT/utils/secrets.env"

DATA_DIR="$PROJECT_ROOT/data"
RAW_SALES_ROOT="$DATA_DIR/a_raw/sales"
CLEAN_SALES_DIR="$DATA_DIR/b_clean/sales"
PROCESSED_DIR="$DATA_DIR/c_processed"
PROCESSED_SALES_DIR="$PROCESSED_DIR/sales"
TICKET_SALES_CSV="$PROCESSED_SALES_DIR/sales_by_ticket.csv"
AGGREGATE_PATH="$PROCESSED_SALES_DIR/aggregate_sales.csv"

UTILS_DIR="$PROJECT_ROOT/utils"
WS_SUCURSALES_PATH="$UTILS_DIR/sucursales.json"

# --- Make sure Python can see src/pos_etl ---
export PYTHONPATH="$PROJECT_ROOT/src:${PYTHONPATH:-}"

# Compute week tag from START date (MM-DD)
WEEK_TAG="$(
  python3 - <<PY
from datetime import datetime
start = datetime.strptime("$START", "%Y-%m-%d")
print(start.strftime("%m-%d"))
PY
)"
OUTDIR="$RAW_SALES_ROOT/downloads-$WEEK_TAG"

# --- Environment for the Python scripts ---
export WS_SUCURSALES="$WS_SUCURSALES_PATH"

# --- Prepare dirs ---
log "Preparing folders under $PROJECT_ROOT"
mkdir -p "$RAW_SALES_ROOT" "$OUTDIR" "$CLEAN_SALES_DIR" "$PROCESSED_DIR" "$PROCESSED_SALES_DIR"

rm -f "$CLEAN_SALES_DIR"/*.csv 2>/dev/null || true
rm -f "$TICKET_SALES_CSV"      2>/dev/null || true
rm -f "$AGGREGATE_PATH"        2>/dev/null || true

# Always run Python from project root
cd "$PROJECT_ROOT"

# --- 1) Download (EXTRACT) ---
TOTAL=${#SUCURSALES[@]}
STEP_START=$SECONDS
log "START: Downloading reports (${START}..${END}) -> ${OUTDIR} for ${TOTAL} sucursales"

i=0
for S in "${SUCURSALES[@]}"; do
  i=$((i+1))
  log "  [$i/${TOTAL}] Downloading: ${S}"
  python3 -m pos_etl.a_extract.HTTP_extraction \
    --report Detail \
    --sucursal "$S" \
    --start "$START" \
    --end "$END" \
    --outdir "$OUTDIR"
done
log "DONE: Downloading in $((SECONDS-STEP_START))s"

# --- 2) Clean (TRANSFORM) ---
STEP_START=$SECONDS
log "START: Cleaning raw files from ${OUTDIR} -> ${CLEAN_SALES_DIR}"

python3 -m pos_etl.b_transform.pos_excel_sales_details_cleaner \
  --input-dir "$OUTDIR" \
  --recursive \
  --outdir "$CLEAN_SALES_DIR"

log "DONE: Cleaning in $((SECONDS-STEP_START))s"

# --- 3) Aggregate by ticket (LOAD step 1) ---
STEP_START=$SECONDS
log "START: Aggregating item-wise CSVs by ticket -> ${TICKET_SALES_CSV}"

VERBOSE_FLAG=""
if [ "$VERBOSE" = "true" ]; then
  VERBOSE_FLAG="--verbose"
fi

python3 -m pos_etl.c_load.aggregate_sales_details_by_ticket \
  --input-dir "$CLEAN_SALES_DIR" \
  --recursive \
  -o "$TICKET_SALES_CSV" \
  $VERBOSE_FLAG

log "DONE: Ticket aggregation in $((SECONDS-STEP_START))s"

# --- 4) Aggregate by group (LOAD step 2) ---
STEP_START=$SECONDS
log "START: Aggregating ticket CSV by group -> ${AGGREGATE_PATH}"

python3 -m pos_etl.c_load.aggregate_sales_details_by_group \
  -i "$TICKET_SALES_CSV" \
  -o "$AGGREGATE_PATH" \
  $VERBOSE_FLAG

log "DONE: Group aggregation in $((SECONDS-STEP_START))s"

log "ALL DONE."
log "  Raw:       $OUTDIR"
log "  Clean:     $CLEAN_SALES_DIR"
log "  Tickets:   $TICKET_SALES_CSV"
log "  Aggregate: $AGGREGATE_PATH"
