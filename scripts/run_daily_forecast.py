#!/usr/bin/env python3
"""Standalone script for daily payments forecasting pipeline.

This script can be used with external schedulers (cron, systemd, etc.)
or run manually. It reads configuration from environment variables.

Environment variables required:
    TELEGRAM_BOT_TOKEN: Telegram bot token
    TELEGRAM_CHAT_ID: Telegram chat ID
    WS_USER: POS username (optional, for payments ETL)
    WS_PASS: POS password (optional, for payments ETL)
    WS_SUCURSALES: Path to sucursales.json (optional)

Usage:
    export TELEGRAM_BOT_TOKEN="your_token"
    export TELEGRAM_CHAT_ID="your_chat_id"
    python scripts/run_daily_forecast.py
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# Add src to path
script_dir = Path(__file__).resolve().parent
project_root = script_dir.parent
src_dir = project_root / "src"

if str(src_dir) not in sys.path:
    sys.path.insert(0, str(src_dir))

# Import and run the main pipeline
from pos_forecasting.daily_forecast_pipeline import main

if __name__ == "__main__":
    # Change to project root
    os.chdir(project_root)
    
    # Run the pipeline
    main()

