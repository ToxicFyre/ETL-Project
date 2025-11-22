"""Daily payments forecasting pipeline with log ARIMA models and Telegram notifications.

This module orchestrates:
1. Downloading latest payments data
2. Training log ARIMA models for 4 metrics across 7 branches
3. Generating 7-day forecasts
4. Sending formatted Telegram messages
"""

from __future__ import annotations

import os
import re
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Dict, Optional, Tuple

import numpy as np
import pandas as pd
from itertools import product
from statsmodels.tsa.statespace.sarimax import SARIMAX

# Add src to path for imports
src_dir = Path(__file__).resolve().parent.parent
if str(src_dir) not in sys.path:
    sys.path.insert(0, str(src_dir))

from pos_etl import config
from pos_etl.build_payments_dataset import build_payments_dataset

# Configuration
BRANCHES = ["Zambrano", "Punto Valle", "QIN", "Kavia", "CrediClub", "Carreta", "Nativa"]
METRICS = ["ingreso_efectivo", "ingreso_credito", "ingreso_debito", "ingreso_total"]
FORECAST_DAYS = 7
SEASONAL_PERIOD = 7


def sanitize_for_console(text: str) -> str:
    """Sanitize text for console output by removing emojis and HTML tags.
    
    This prevents UnicodeEncodeError on Windows console which uses cp1252 encoding.
    
    Args:
        text: Text that may contain emojis and HTML tags
        
    Returns:
        Sanitized text safe for console output
    """
    # Remove emojis (Unicode characters outside ASCII range)
    # This regex matches emojis and other non-ASCII characters
    text = re.sub(r'[^\x00-\x7F]+', '', text)
    # Remove HTML tags
    text = re.sub(r'<[^>]+>', '', text)
    return text


def train_log_arima(
    series: pd.Series,
    steps: int = FORECAST_DAYS,
    seasonal_period: int = SEASONAL_PERIOD,
    p_range: Tuple[int, ...] = (0, 1, 2),
    d_range: Tuple[int, ...] = (0, 1),
    q_range: Tuple[int, ...] = (0, 1, 2),
    P_range: Tuple[int, ...] = (0, 1),
    D_range: Tuple[int, ...] = (0, 1),
    Q_range: Tuple[int, ...] = (0, 1),
) -> Tuple[object, pd.Series]:
    """Train log ARIMA model and generate forecast.
    
    Args:
        series: Time series with DateTimeIndex (raw values, not log-transformed)
        steps: Number of days to forecast
        seasonal_period: Seasonal period (default: 7 for weekly seasonality)
        p_range, d_range, q_range: ARIMA order parameter ranges
        P_range, D_range, Q_range: Seasonal order parameter ranges
        
    Returns:
        Tuple of (fitted_model, forecast_series) where forecast is back-transformed to original scale
    """
    # Convert to log space for ARIMA modeling
    # Using log transformation helps handle:
    # 1. Non-negative values (payments can't be negative)
    # 2. Multiplicative seasonality (common in sales data)
    # 3. Heteroscedasticity (variance increases with level)
    # Note: series should already have missing days filled with 0.0
    series_float = series.astype(float)
    
    # Ensure no NaN/inf values (fill with 0.0 if any remain)
    series_float = series_float.replace([np.inf, -np.inf], np.nan).fillna(0.0)
    
    # Use log1p (log(1+x)) instead of log(x) to handle zeros correctly
    # log1p(0) = 0, whereas log(0) = -inf
    # This is important because branches may have zero-sale days (closed, holidays)
    series_log = np.log1p(series_float)
    
    # After log transform, zeros become zeros, so we keep all values
    # Only handle any remaining NaN/inf values (shouldn't happen, but safety)
    series_log = series_log.replace([np.inf, -np.inf], np.nan)
    if series_log.isna().any():
        # If there are still NaN values, fill with a small negative value
        # (log1p of a very small number) to avoid issues
        series_log = series_log.fillna(np.log1p(1e-10))
    
    if len(series_log) < 30:
        raise ValueError(f"Insufficient data: only {len(series_log)} observations")
    
    best_aic = np.inf
    best_order = None
    best_seasonal = None
    best_model = None
    
    # Grid search over ARIMA hyperparameters
    # We try all combinations and select the model with lowest AIC (Akaike Information Criterion)
    # AIC balances model fit with complexity (lower is better)
    # Many combinations will fail (e.g., non-stationary, non-invertible), which is expected
    for p, d, q in product(p_range, d_range, q_range):
        for P, D, Q in product(P_range, D_range, Q_range):
            order = (p, d, q)
            seasonal_order = (P, D, Q, seasonal_period)
            
            try:
                model = SARIMAX(
                    series_log,
                    order=order,
                    seasonal_order=seasonal_order,
                    enforce_stationarity=False,
                    enforce_invertibility=False,
                )
                res = model.fit(disp=False)
                if res.aic < best_aic:
                    best_aic = res.aic
                    best_order = order
                    best_seasonal = seasonal_order
                    best_model = res
            except Exception:
                # Many combinations will fail; that's fine
                continue
    
    if best_model is None:
        raise ValueError("No valid model found during hyperparameter search")
    
    # Generate forecast in log space
    forecast_log = best_model.get_forecast(steps=steps)
    forecast_series_log = forecast_log.predicted_mean
    
    # Back-transform from log space to original scale using expm1 (exp(x) - 1)
    # This is the inverse of log1p: expm1(log1p(x)) = x
    forecast_series = np.expm1(forecast_series_log)
    
    # Ensure forecasts are non-negative (shouldn't happen after expm1, but safety check)
    # Negative forecasts would be nonsensical for payment amounts
    forecast_series = forecast_series.clip(lower=0.0)
    
    # Create future dates for forecast index
    last_date = series.index[-1]
    future_dates = pd.date_range(
        start=last_date + timedelta(days=1),
        periods=steps,
        freq="D"
    )
    forecast_series.index = future_dates
    
    return best_model, forecast_series


def build_daily_series(df: pd.DataFrame, branch: str, metric: str) -> pd.Series:
    """Build daily time series for a specific branch and metric.
    
    Missing days (weekends, holidays when branch is closed) are treated as zero-sale days.
    
    Args:
        df: DataFrame with columns 'sucursal', 'fecha', and metric columns
        branch: Branch name (sucursal)
        metric: Metric column name
        
    Returns:
        Daily Series indexed by date, with missing days filled with 0.0
    """
    branch_data = df.loc[df["sucursal"] == branch, ["fecha", metric]].copy()
    branch_data = branch_data.set_index("fecha")
    
    # Create full date range from first to last date
    if len(branch_data) == 0:
        return pd.Series(dtype=float)
    
    date_range = pd.date_range(
        start=branch_data.index.min(),
        end=branch_data.index.max(),
        freq="D"
    )
    branch_data = branch_data.reindex(date_range, fill_value=0.0)
    branch_data = branch_data.sort_index()
    
    # Fill any remaining NaN values with 0.0 (shouldn't happen, but safety check)
    branch_data[metric] = branch_data[metric].fillna(0.0)
    
    return branch_data[metric]


def calculate_ingreso_total(df: pd.DataFrame) -> pd.DataFrame:
    """Calculate ingreso_total as sum of all ingreso columns.
    
    Args:
        df: DataFrame with payment columns
        
    Returns:
        DataFrame with added 'ingreso_total' column
    """
    df = df.copy()
    
    # Find all ingreso columns (excluding propinas, num_tickets, etc.)
    ingreso_cols = [col for col in df.columns if col.startswith("ingreso_")]
    
    if not ingreso_cols:
        raise ValueError("No 'ingreso_' columns found in data")
    
    # Sum all ingreso columns (excluding ingreso_total if it already exists)
    ingreso_cols_to_sum = [col for col in ingreso_cols if col != "ingreso_total"]
    df["ingreso_total"] = df[ingreso_cols_to_sum].sum(axis=1)
    
    return df


def generate_forecasts(
    csv_path: Optional[Path] = None,
) -> Tuple[Dict[str, Dict[str, pd.Series]], pd.DataFrame, date]:
    """Generate 7-day forecasts for all branches and metrics.
    
    Args:
        csv_path: Path to aggregated_payments_daily.csv. If None, uses default from config.
        
    Returns:
        Tuple of:
        - Nested dictionary: {branch: {metric: forecast_series}}
        - DataFrame with historical data
        - Last date in historical data
    """
    if csv_path is None:
        csv_path = config.PROC_PAYMENTS_DIR / "aggregated_payments_daily.csv"
    
    if not csv_path.exists():
        raise FileNotFoundError(f"Payments data not found at {csv_path}")
    
    # Load data
    df = pd.read_csv(csv_path)
    df["fecha"] = pd.to_datetime(df["fecha"])
    df = df.sort_values(["sucursal", "fecha"])
    
    # Calculate total
    df = calculate_ingreso_total(df)
    
    # Get last date in historical data
    last_historical_date = df["fecha"].max().date()
    
    forecasts: Dict[str, Dict[str, pd.Series]] = {}
    
    successful_forecasts = 0
    failed_forecasts = 0
    
    for branch in BRANCHES:
        forecasts[branch] = {}
        
        for metric in METRICS:
            try:
                # Build series (missing days are already filled with 0.0)
                series = build_daily_series(df, branch, metric)
                
                # Series should have no NaN values (missing days are 0.0)
                # But check for any remaining NaN/inf just in case
                series = series.replace([np.inf, -np.inf], np.nan).fillna(0.0)
                
                if len(series) < 30:
                    print(f"  Warning: {branch} - {metric}: insufficient data ({len(series)} obs), skipping")
                    failed_forecasts += 1
                    continue
                
                # Train model and forecast
                print(f"  Training {branch} - {metric}...")
                _, forecast = train_log_arima(series, steps=FORECAST_DAYS)
                forecasts[branch][metric] = forecast
                successful_forecasts += 1
                
            except Exception as e:
                print(f"  Error forecasting {branch} - {metric}: {e}")
                failed_forecasts += 1
                continue
    
    print(f"\n  Forecast summary: {successful_forecasts} successful, {failed_forecasts} failed")
    
    # Check if we have any forecasts at all
    total_forecasts = sum(len(metrics) for metrics in forecasts.values())
    if total_forecasts == 0:
        raise ValueError("No forecasts were generated. Check data availability and model training errors.")
    
    return forecasts, df, last_historical_date


def format_telegram_message(
    forecasts: Dict[str, Dict[str, pd.Series]],
    historical_df: pd.DataFrame,
    last_historical_date: date,
) -> str:
    """Format forecasts as a Telegram-friendly message using HTML formatting.
    
    Args:
        forecasts: Nested dictionary {branch: {metric: forecast_series}}
        historical_df: DataFrame with historical payment data
        last_historical_date: Last date in historical data
        
    Returns:
        Formatted message string with Telegram HTML formatting
        
    Raises:
        ValueError: If no forecasts are provided
    """
    if not forecasts or not any(forecasts.values()):
        raise ValueError("No forecasts to format")
    
    # Spanish day names
    days_es = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo"]
    
    # Metric display names
    metric_names = {
        "ingreso_efectivo": "Efectivo",
        "ingreso_credito": "Crédito",
        "ingreso_debito": "Débito",
        "ingreso_total": "Total",
    }
    
    lines = ["📊 <b>Forecast de Pagos - Próximos 7 Días</b>\n"]
    
    # Track totals across all branches for each metric and each day
    # Structure: {metric: {date: total_value}}
    daily_totals = {metric: {} for metric in METRICS}
    
    for branch in BRANCHES:
        if branch not in forecasts or not forecasts[branch]:
            continue
        
        lines.append(f"<b>{branch}</b>")
        
        for metric in METRICS:
            if metric not in forecasts[branch]:
                continue
            
            forecast_series = forecasts[branch][metric]
            metric_display = metric_names[metric]
            
            lines.append(f"{metric_display}:")
            
            # Daily breakdown
            total = 0.0
            for forecast_date, value in forecast_series.items():
                day_name = days_es[forecast_date.weekday()]
                date_str = forecast_date.strftime("%Y-%m-%d")
                # Format currency - $ is safe in HTML
                value_str = f"${value:,.2f}"
                lines.append(f"  {day_name} {date_str}: {value_str}")
                total += value
                
                # Accumulate daily totals across branches
                # Convert forecast_date to date if it's a Timestamp
                forecast_date_key = forecast_date.date() if isinstance(forecast_date, pd.Timestamp) else forecast_date
                if forecast_date_key not in daily_totals[metric]:
                    daily_totals[metric][forecast_date_key] = 0.0
                daily_totals[metric][forecast_date_key] += value
            
            # Total for this metric
            total_str = f"${total:,.2f}"
            lines.append(f"  <b>Total: {total_str}</b>\n")
        
        lines.append("")  # Blank line between branches
    
    # Add TOTAL section with daily breakdown
    lines.append("<b>TOTAL:</b>")
    
    # Get all unique dates from forecasts (sorted)
    all_dates = set()
    for metric in METRICS:
        all_dates.update(daily_totals[metric].keys())
    all_dates = sorted([d.date() if isinstance(d, pd.Timestamp) else d for d in all_dates])
    
    for metric in METRICS:
        metric_display = metric_names[metric]
        lines.append(f"{metric_display}:")
        
        for forecast_date in all_dates:
            if forecast_date in daily_totals[metric]:
                day_name = days_es[forecast_date.weekday()]
                date_str = forecast_date.strftime("%Y-%m-%d")
                value = daily_totals[metric][forecast_date]
                value_str = f"${value:,.2f}"
                lines.append(f"  {day_name} {date_str}: {value_str}")
        
        # Calculate and show total for this metric
        metric_total = sum(daily_totals[metric].values())
        total_str = f"${metric_total:,.2f}"
        lines.append(f"  <b>Total: {total_str}</b>\n")
    
    # Add Cash Flow section
    lines.append("<b>Cash Flow (Depósitos Reales):</b>")
    
    # Calculate cash flow deposits based on actual banking schedule
    # Cash deposits (efectivo): Batched deposits on Mon/Wed/Fri
    #   - Monday: deposits from Fri+Sat+Sun (weekend cash)
    #   - Wednesday: deposits from Mon+Tue
    #   - Friday: deposits from Wed+Thu
    # Credit/Debit deposits: 1-day lag (next business day)
    #   - Monday: deposits from previous Fri+Sat+Sun
    #   - Tuesday: deposits from Monday
    #   - Wednesday: deposits from Tuesday
    #   - Thursday: deposits from Wednesday
    #   - Friday: deposits from Thursday
    
    # Get historical data for dates before/on last_historical_date
    historical_by_date = {}
    for _, row in historical_df.iterrows():
        fecha = row["fecha"].date()
        if fecha not in historical_by_date:
            historical_by_date[fecha] = {
                "ingreso_efectivo": 0.0,
                "ingreso_credito": 0.0,
                "ingreso_debito": 0.0,
            }
        historical_by_date[fecha]["ingreso_efectivo"] += row.get("ingreso_efectivo", 0.0) or 0.0
        historical_by_date[fecha]["ingreso_credito"] += row.get("ingreso_credito", 0.0) or 0.0
        historical_by_date[fecha]["ingreso_debito"] += row.get("ingreso_debito", 0.0) or 0.0
    
    # Helper function to get value (historical or forecast)
    # Missing dates are treated as zero-sale days (branch closed, holiday, etc.)
    def get_value(target_date: date, metric: str) -> float:
        if target_date <= last_historical_date:
            # Use historical data - missing dates return 0.0 (branch closed)
            return historical_by_date.get(target_date, {}).get(metric, 0.0)
        else:
            # Use forecast data - daily_totals now uses date keys
            # If date not in forecast, return 0.0 (shouldn't happen, but safety)
            return daily_totals[metric].get(target_date, 0.0)
    
    # Create cash flow dictionary: {deposit_date: {type: amount}}
    cash_flow = {}
    
    # Calculate deposits for each day in the forecast period
    # Note: We need to look back at dates that might be before the forecast period
    # (e.g., Monday deposits need Fri/Sat/Sun which might be historical)
    for forecast_date in all_dates:
        forecast_date_obj = forecast_date
        
        # Monday deposits: Cash from Fri+Sat+Sun, Credit/Debit from Fri+Sat+Sun
        if forecast_date_obj.weekday() == 0:  # Monday
            fri_date = forecast_date_obj - timedelta(days=3)
            sat_date = forecast_date_obj - timedelta(days=2)
            sun_date = forecast_date_obj - timedelta(days=1)
            
            cash_deposit = (
                get_value(fri_date, "ingreso_efectivo") +
                get_value(sat_date, "ingreso_efectivo") +
                get_value(sun_date, "ingreso_efectivo")
            )
            credito_deposit = (
                get_value(fri_date, "ingreso_credito") +
                get_value(sat_date, "ingreso_credito") +
                get_value(sun_date, "ingreso_credito")
            )
            debito_deposit = (
                get_value(fri_date, "ingreso_debito") +
                get_value(sat_date, "ingreso_debito") +
                get_value(sun_date, "ingreso_debito")
            )
            
            if forecast_date_obj not in cash_flow:
                cash_flow[forecast_date_obj] = {"efectivo": 0.0, "credito": 0.0, "debito": 0.0}
            cash_flow[forecast_date_obj]["efectivo"] += cash_deposit
            cash_flow[forecast_date_obj]["credito"] += credito_deposit
            cash_flow[forecast_date_obj]["debito"] += debito_deposit
        
        # Tuesday deposits: Credit/Debit from Monday
        elif forecast_date_obj.weekday() == 1:  # Tuesday
            mon_date = forecast_date_obj - timedelta(days=1)
            
            credito_deposit = get_value(mon_date, "ingreso_credito")
            debito_deposit = get_value(mon_date, "ingreso_debito")
            
            if forecast_date_obj not in cash_flow:
                cash_flow[forecast_date_obj] = {"efectivo": 0.0, "credito": 0.0, "debito": 0.0}
            cash_flow[forecast_date_obj]["credito"] += credito_deposit
            cash_flow[forecast_date_obj]["debito"] += debito_deposit
        
        # Wednesday deposits: Cash from Mon+Tue, Credit/Debit from Tuesday
        elif forecast_date_obj.weekday() == 2:  # Wednesday
            mon_date = forecast_date_obj - timedelta(days=2)
            tue_date = forecast_date_obj - timedelta(days=1)
            
            cash_deposit = (
                get_value(mon_date, "ingreso_efectivo") +
                get_value(tue_date, "ingreso_efectivo")
            )
            credito_deposit = get_value(tue_date, "ingreso_credito")
            debito_deposit = get_value(tue_date, "ingreso_debito")
            
            if forecast_date_obj not in cash_flow:
                cash_flow[forecast_date_obj] = {"efectivo": 0.0, "credito": 0.0, "debito": 0.0}
            cash_flow[forecast_date_obj]["efectivo"] += cash_deposit
            cash_flow[forecast_date_obj]["credito"] += credito_deposit
            cash_flow[forecast_date_obj]["debito"] += debito_deposit
        
        # Thursday deposits: Credit/Debit from Wednesday
        elif forecast_date_obj.weekday() == 3:  # Thursday
            wed_date = forecast_date_obj - timedelta(days=1)
            
            credito_deposit = get_value(wed_date, "ingreso_credito")
            debito_deposit = get_value(wed_date, "ingreso_debito")
            
            if forecast_date_obj not in cash_flow:
                cash_flow[forecast_date_obj] = {"efectivo": 0.0, "credito": 0.0, "debito": 0.0}
            cash_flow[forecast_date_obj]["credito"] += credito_deposit
            cash_flow[forecast_date_obj]["debito"] += debito_deposit
        
        # Friday deposits: Cash from Wed+Thu, Credit/Debit from Thursday
        elif forecast_date_obj.weekday() == 4:  # Friday
            wed_date = forecast_date_obj - timedelta(days=2)
            thu_date = forecast_date_obj - timedelta(days=1)
            
            cash_deposit = (
                get_value(wed_date, "ingreso_efectivo") +
                get_value(thu_date, "ingreso_efectivo")
            )
            credito_deposit = get_value(thu_date, "ingreso_credito")
            debito_deposit = get_value(thu_date, "ingreso_debito")
            
            if forecast_date_obj not in cash_flow:
                cash_flow[forecast_date_obj] = {"efectivo": 0.0, "credito": 0.0, "debito": 0.0}
            cash_flow[forecast_date_obj]["efectivo"] += cash_deposit
            cash_flow[forecast_date_obj]["credito"] += credito_deposit
            cash_flow[forecast_date_obj]["debito"] += debito_deposit
    
    # Format cash flow section
    for deposit_date in sorted(cash_flow.keys()):
        day_name = days_es[deposit_date.weekday()]
        date_str = deposit_date.strftime("%Y-%m-%d")
        cf = cash_flow[deposit_date]
        
        lines.append(f"{day_name} {date_str}:")
        
        if cf["efectivo"] > 0:
            lines.append(f"  Efectivo: ${cf['efectivo']:,.2f}")
        if cf["credito"] > 0:
            lines.append(f"  Crédito: ${cf['credito']:,.2f}")
        if cf["debito"] > 0:
            lines.append(f"  Débito: ${cf['debito']:,.2f}")
        
        total_deposit = cf["efectivo"] + cf["credito"] + cf["debito"]
        lines.append(f"  <b>Total: ${total_deposit:,.2f}</b>\n")
    
    return "\n".join(lines)


def send_telegram_message(
    message: str,
    bot_token: str,
    chat_id: str,
) -> bool:
    """Send message via Telegram Bot API.
    
    Args:
        message: Message text (supports HTML formatting)
        bot_token: Telegram bot token
        chat_id: Telegram chat ID
        
    Returns:
        True if successful, False otherwise
    """
    import requests
    
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    
    # Telegram has a 4096 character limit per message
    MAX_MESSAGE_LENGTH = 4096
    
    # Split message if too long
    if len(message) > MAX_MESSAGE_LENGTH:
        # Try to split at branch boundaries
        parts = []
        current_part = []
        current_length = 0
        
        for line in message.split('\n'):
            line_length = len(line) + 1  # +1 for newline
            if current_length + line_length > MAX_MESSAGE_LENGTH - 100:  # Leave some buffer
                if current_part:
                    parts.append('\n'.join(current_part))
                current_part = [line]
                current_length = line_length
            else:
                current_part.append(line)
                current_length += line_length
        
        if current_part:
            parts.append('\n'.join(current_part))
    else:
        parts = [message]
    
    # Send each part
    for i, part in enumerate(parts):
        payload = {
            "chat_id": str(chat_id),  # Ensure chat_id is a string
            "text": part,
            "parse_mode": "HTML",  # Use HTML instead of Markdown (more forgiving)
        }
        
        try:
            response = requests.post(url, json=payload, timeout=30)
            response.raise_for_status()
            if len(parts) > 1:
                print(f"  Sent message part {i+1}/{len(parts)}")
        except requests.exceptions.HTTPError as e:
            # Get detailed error message from Telegram
            error_detail = "Unknown error"
            try:
                error_response = response.json()
                if "description" in error_response:
                    error_detail = error_response["description"]
                print(f"Error sending Telegram message (part {i+1}/{len(parts)}): {e}")
                print(f"  Telegram API error: {error_detail}")
                print(f"  Response: {error_response}")
            except:
                print(f"Error sending Telegram message (part {i+1}/{len(parts)}): {e}")
                print(f"  Response status: {response.status_code}")
                print(f"  Response text: {response.text[:500]}")
            return False
        except Exception as e:
            print(f"Error sending Telegram message (part {i+1}/{len(parts)}): {e}")
            return False
    
    return True


def main() -> None:
    """Main entry point for the forecasting pipeline.

    Orchestrates the complete forecasting workflow:
    1. Downloads latest payments data from POS (3 years back to yesterday)
    2. Generates 7-day forecasts for all branches and metrics using log ARIMA models
    3. Formats forecasts as Telegram message with HTML formatting
    4. Sends message to Telegram (if credentials are configured)

    The pipeline handles errors gracefully and attempts to send error notifications
    to Telegram if the main pipeline fails.

    Environment Variables:
        TELEGRAM_BOT_TOKEN: Telegram bot token for notifications (optional)
        TELEGRAM_CHAT_ID: Telegram chat ID for notifications (optional)

    Raises:
        FileNotFoundError: If payments data file is not found.
        ValueError: If no forecasts are generated or message is empty.
        Exception: Any other error during pipeline execution (also sent to Telegram).
    """
    print("=" * 60)
    print("Payments Forecasting Pipeline")
    print("=" * 60)
    
    # Get Telegram credentials from environment
    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    
    if not bot_token or not chat_id:
        print("Warning: TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID not set")
        print("Forecasts will be generated but not sent to Telegram")
    
    try:
        # Step 1: Download latest data
        print("\n[1/3] Downloading latest payments data...")
        today = date.today()
        yesterday = today - timedelta(days=1)
        # Download from a reasonable start date (e.g., 3 years ago) to yesterday
        # (today's data is usually incomplete)
        start_date = date(today.year - 3, 1, 1)
        # Check for verbose flag from command line
        verbose = "--verbose" in sys.argv or "-v" in sys.argv
        
        build_payments_dataset(
            global_start=start_date,
            global_end=yesterday,
            max_days_per_chunk=180,
            dry_run=False,
            verbose=verbose,
        )
        print("[OK] Data download complete")
        
        # Step 2: Generate forecasts
        print("\n[2/3] Generating forecasts...")
        forecasts, historical_df, last_historical_date = generate_forecasts()
        print(f"[OK] Generated forecasts for {len(forecasts)} branches")
        print(f"  Last historical date: {last_historical_date}")
        
        # Step 3: Format and send message
        print("\n[3/3] Formatting and sending Telegram message...")
        
        # Validate we have forecasts
        total_forecasts = sum(len(metrics) for metrics in forecasts.values())
        if total_forecasts == 0:
            raise ValueError("No forecasts generated. Cannot send message.")
        
        message = format_telegram_message(forecasts, historical_df, last_historical_date)
        
        # Validate message is not empty
        if not message or len(message.strip()) == 0:
            raise ValueError("Formatted message is empty")
        
        # Print to console as well (sanitize to avoid encoding errors on Windows)
        print("\n" + "=" * 60)
        print("Forecast Message:")
        print("=" * 60)
        console_message = sanitize_for_console(message)
        print(console_message)
        print("=" * 60)
        print(f"Message length: {len(message)} characters")
        
        # Send to Telegram if credentials are available
        if bot_token and chat_id:
            success = send_telegram_message(message, bot_token, chat_id)
            if success:
                print("[OK] Message sent to Telegram")
            else:
                print("[ERROR] Failed to send message to Telegram")
        else:
            print("[WARNING] Skipping Telegram send (credentials not set)")
        
        print("\n[OK] Pipeline completed successfully")
        
    except Exception as e:
        error_msg = f"Pipeline failed: {e}"
        print(f"\n[ERROR] {error_msg}")
        
        # Try to send error notification to Telegram
        if bot_token and chat_id:
            error_telegram = f"[ERROR] <b>Forecast Pipeline Error</b>\n\n{error_msg}"
            send_telegram_message(error_telegram, bot_token, chat_id)
        
        raise


if __name__ == "__main__":
    main()

