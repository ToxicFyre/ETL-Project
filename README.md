# POS ETL & Forecasting Pipeline

A comprehensive ETL (Extract, Transform, Load) pipeline for downloading, cleaning, and aggregating POS sales and payment reports, with time series forecasting capabilities for payment predictions.

## Overview

This project provides an automated pipeline to:
- **Extract** sales and payment data from POS's HTTP API
- **Transform** raw Excel files into clean, normalized CSV format
- **Load** and aggregate data by various dimensions (ticket, group, day, etc.)
- **Forecast** future payment trends using ARIMA time series models
- **Notify** stakeholders via Telegram with forecast results

The pipeline supports multiple branches (sucursales) and handles historical data with branch code changes over time.

## Architecture

The project follows a modular ETL architecture:

```
┌─────────────────┐
│   Extract (A)   │  HTTP API downloads → Raw Excel files
└────────┬────────┘
         │
┌────────▼────────┐
│ Transform (B)   │  Excel cleaning → Normalized CSV
└────────┬────────┘
         │
┌────────▼────────┐
│   Load (C)      │  Aggregation → Processed datasets
└────────┬────────┘
         │
┌────────▼────────┐
│  Forecasting    │  ARIMA models → 7-day forecasts
└─────────────────┘
```

### Directory Structure

```
.
├── data/                    # Data storage (gitignored)
│   ├── a_raw/              # Raw Excel files from POS
│   ├── b_clean/            # Cleaned CSV files
│   └── c_processed/        # Aggregated datasets
├── models/                  # Trained forecasting models
├── scripts/                 # Automation scripts
│   ├── run_daily_forecast.ps1    # Daily forecast automation
│   └── run_specific_etl.ps1      # Manual ETL execution
├── src/
│   ├── pos_etl/        # ETL pipeline modules
│   │   ├── a_extract/      # HTTP extraction
│   │   ├── b_transform/    # Data cleaning
│   │   └── c_load/         # Data aggregation
│   ├── pos_forecasting/ # Forecasting models
│   └── pos_qa/         # Quality assurance
├── utils/                   # Configuration files and utilities
│   ├── sucursales.json     # Branch code mappings
│   └── telegram_notifier.py # Centralized Telegram notification module
└── requirements.txt         # Python dependencies
```

## Installation

### Prerequisites

- Python 3.10 or higher
- Conda (recommended) or virtualenv
- Windows PowerShell (for automation scripts) or Bash (for manual execution)

### Setup

1. **Create a conda environment:**
   ```bash
   conda create -n pos-etl python=3.10
   conda activate pos-etl
   ```

2. **Install dependencies:**
   ```bash
   pip install -r requirements.txt
   ```

3. **Configure environment variables:**
   
   Create a `.env` file or set environment variables:
   ```bash
   # POS API credentials
   export WS_USER="your_email@example.com"
   export WS_PASS="your_password"
   
   # Optional: Custom paths
   export WS_BASE="https://www.pos.net/POS.Web"
   export WS_SUCURSALES="./utils/sucursales.json"
   export WS_TIMEOUT=60
   export WS_RETRIES=3
   
   # Telegram notifications (for forecasting)
   export TELEGRAM_BOT_TOKEN="your_bot_token"
   export TELEGRAM_CHAT_ID="your_chat_id"
   ```

4. **Verify configuration:**
   
   Ensure `utils/sucursales.json` contains your branch mappings (see Configuration section).

## Usage

### ETL Pipeline

#### Payments Data Pipeline

**Full pipeline (download, clean, aggregate):**
```bash
python -m pos_etl.build_payments_dataset
```

**Specific date range:**
```bash
python -m pos_etl.build_payments_dataset \
    --start 2023-01-01 \
    --end 2023-12-31
```

**Dry run (see what would be downloaded):**
```bash
python -m pos_etl.build_payments_dataset --dry-run
```

**Custom chunk size:**
```bash
python -m pos_etl.build_payments_dataset \
    --max-days-per-chunk 90
```

#### Sales Data Pipeline

**Using PowerShell script (Windows):**
```powershell
# Edit scripts/run_specific_etl.ps1 to configure:
# - Date range ($Start, $End)
# - Branches ($Sucursales)
# - Pipeline mode ($PipelineMode: "Sales", "Payments", or "Both")
# - Steps ($Steps: "E", "T", "L", or combinations)

.\scripts\run_specific_etl.ps1
```

**Manual execution:**

1. **Extract (download):**
   ```bash
   python -m pos_etl.a_extract.HTTP_extraction \
       --report Detail \
       --sucursal "Kavia" \
       --start 2025-09-22 \
       --end 2025-09-28 \
       --outdir ./data/a_raw/sales/downloads
   ```

2. **Transform (clean):**
   ```bash
   python -m pos_etl.b_transform.pos_excel_sales_details_cleaner \
       --input-dir ./data/a_raw/sales/downloads \
       --recursive \
       --outdir ./data/b_clean/sales
   ```

3. **Load (aggregate):**
   ```bash
   # Aggregate by ticket
   python -m pos_etl.c_load.aggregate_sales_details_by_ticket \
       --input-dir ./data/b_clean/sales \
       --recursive \
       -o ./data/c_processed/sales/sales_by_ticket.csv
   
   # Aggregate by group
   python -m pos_etl.c_load.aggregate_sales_details_by_group \
       -i ./data/c_processed/sales/sales_by_ticket.csv \
       -o ./data/c_processed/sales/aggregate_sales.csv
   ```

### Forecasting Pipeline

**Run daily forecast (automated):**
```powershell
# Configure Telegram credentials in scripts/run_daily_forecast.ps1
.\scripts\run_daily_forecast.ps1
```

**Manual execution:**
```bash
python -m pos_forecasting.daily_forecast_pipeline
```

The forecasting pipeline:
1. Downloads latest payments data
2. Trains log ARIMA models for 4 metrics × 7 branches = 28 models
3. Generates 7-day forecasts
4. Sends formatted results to Telegram (if configured)

### Quality Assurance

**Run QA checks on payments data:**
```bash
python -m pos_qa.qa_payments \
    --file aggregated_payments_daily.csv \
    --sample-months 5
```

## Configuration

### Branch Configuration (`utils/sucursales.json`)

This file maps branch names to their POS codes and validity periods:

```json
{
  "Kavia": {
    "code": "8777",
    "valid_from": "2024-02-21",
    "valid_to": null
  },
  "Kavia_OLD": {
    "code": "6161",
    "valid_from": "2022-09-20",
    "valid_to": "2024-02-20"
  }
}
```

- `code`: POS branch code
- `valid_from`: Start date (ISO format, `null` = no start limit)
- `valid_to`: End date (ISO format, `null` = still active)

The pipeline automatically uses the correct code based on the date range being processed.

### Environment Variables

| Variable | Description | Required | Default |
|----------|-------------|----------|---------|
| `WS_USER` | POS API username | Yes | - |
| `WS_PASS` | POS API password | Yes | - |
| `WS_BASE` | POS API base URL | No | `https://www.pos.net/POS.Web` |
| `WS_SUCURSALES` | Path to sucursales.json | No | `./utils/sucursales.json` |
| `WS_TIMEOUT` | HTTP request timeout (seconds) | No | `60` |
| `WS_RETRIES` | Number of retry attempts | No | `3` |
| `TELEGRAM_BOT_TOKEN` | Telegram bot token (forecasting) | No | - |
| `TELEGRAM_CHAT_ID` | Telegram chat ID (forecasting) | No | - |

## Project Structure Details

### ETL Modules

- **`a_extract/`**: HTTP extraction from POS API
  - `HTTP_extraction.py`: Main extraction module supporting Detail, Consolidated, and Transfers reports

- **`b_transform/`**: Data cleaning and normalization
  - `pos_excel_sales_details_cleaner.py`: Cleans sales detail reports
  - `pos_excel_payments_cleaner.py`: Cleans payment reports
  - `pos_excel_transfer_cleaner.py`: Cleans transfer reports
  - `ws_cleaning_utils.py`: Shared cleaning utilities

- **`c_load/`**: Data aggregation
  - `aggregate_sales_details_by_ticket.py`: Aggregates sales by ticket
  - `aggregate_sales_details_by_group.py`: Aggregates sales by group
  - `aggregate_payments_by_day.py`: Aggregates payments by day
  - `aggregate_transfer_data.py`: Aggregates transfer data

### Forecasting Modules

- **`pos_forecasting/`**: Time series forecasting
  - `daily_forecast_pipeline.py`: Main forecasting pipeline with ARIMA models
  - `arima.ipynb`: Jupyter notebook for model exploration

### Utilities

- **`utils/`**: Shared utilities and configuration
  - `telegram_notifier.py`: Centralized Telegram Bot API module for sending notifications
    - Handles message splitting, HTML escaping, credential management
    - Used by both Python and PowerShell scripts

### QA Modules

- **`pos_qa/`**: Quality assurance
  - `qa_payments.py`: Validates and reports on payments data quality

## Data Flow

### Payments Pipeline

1. **Extract**: Downloads payment reports for date ranges, respecting branch code windows
2. **Transform**: Cleans Excel files, normalizes columns, handles duplicates
3. **Load**: Aggregates by day, branch, and payment type

### Sales Pipeline

1. **Extract**: Downloads sales detail reports per branch
2. **Transform**: Cleans Excel files, normalizes item-level data
3. **Load**: 
   - First aggregates by ticket (item-level → ticket-level)
   - Then aggregates by group (ticket-level → group-level)

### Forecasting Pipeline

1. Loads aggregated daily payments data
2. Trains log ARIMA models (log-transformed to handle zeros)
3. Generates 7-day forecasts
4. Formats and sends results via Telegram using `utils.telegram_notifier`

## Troubleshooting

### Common Issues

**Authentication errors:**
- Verify `WS_USER` and `WS_PASS` are set correctly
- Check if credentials have expired

**Missing branch codes:**
- Ensure `sucursales.json` contains all required branches
- Verify date ranges match branch validity periods

**Forecast errors:**
- Ensure sufficient historical data (minimum 30 days)
- Check for data quality issues using QA module

**Telegram notifications not working:**
- Verify `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` are set
- Test bot token with Telegram API directly
- Test the Telegram module directly: `python -m utils.telegram_notifier "Test message"`

## Contributing

When contributing to this project:

1. Follow Google-style docstrings for Python code
2. Add inline comments for complex business logic
3. Update documentation when adding new features
4. Test changes with sample data before committing
5. Maintain backward compatibility with existing data structures

## License

[Add your license information here]

## Support

For issues or questions, please [create an issue](link-to-issues) or contact the maintainers.

