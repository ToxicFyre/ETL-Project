"""Naive last week forecast based on banking deposit schedule.

This module generates a 5-day forecast by:
1. Checking if aggregated_payments_daily.csv is up to date
2. Finding equivalent weekdays from the past week (skipping holidays)
3. Calculating expected deposits based on banking schedule
4. Generating an Excel report similar to the provided template
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pandas as pd
from openpyxl import Workbook
from openpyxl.utils import get_column_letter

# Add src to path for imports
src_dir = Path(__file__).resolve().parent.parent / "src"
if str(src_dir) not in sys.path:
    sys.path.insert(0, str(src_dir))

from pos_etl import config
from pos_etl.build_payments_dataset import build_payments_dataset
from pos_forecasting.date_formatters import format_date_short, format_date_spanish
from pos_forecasting.deposit_schedule import (
    calculate_cash_deposit,
    calculate_card_deposits,
    get_dates_needed_for_cash_deposit,
    get_dates_needed_for_card_deposit,
    is_holiday_or_adjacent,
)


def is_weekday(d: date) -> bool:
    """Check if a date is a weekday (Monday-Friday)."""
    return d.weekday() < 5


def get_next_weekdays(start_date: date, count: int = 5) -> List[date]:
    """Get the next N weekdays starting from start_date."""
    weekdays = []
    current = start_date
    while len(weekdays) < count:
        if is_weekday(current):
            weekdays.append(current)
        current += timedelta(days=1)
    return weekdays


def find_equivalent_historical_weekday(
    target_date: date,
    holidays: set[date],
    max_weeks_back: int = 10,
) -> Optional[date]:
    """Find the equivalent weekday from the past, skipping holidays.
    
    Looks for the same weekday (e.g., Monday -> Monday) going back week by week.
    Skips any week where the target day or adjacent days are holidays.
    
    Args:
        target_date: The target date to find equivalent for
        holidays: Set of holiday dates
        max_weeks_back: Maximum number of weeks to look back
        
    Returns:
        Equivalent historical date, or None if not found
    """
    target_weekday = target_date.weekday()  # 0=Monday, 4=Friday
    
    for weeks_back in range(1, max_weeks_back + 1):
        candidate = target_date - timedelta(weeks=weeks_back)
        # Adjust to same weekday if needed
        days_diff = candidate.weekday() - target_weekday
        if days_diff != 0:
            candidate = candidate - timedelta(days=days_diff)
        
        if not is_holiday_or_adjacent(candidate, holidays):
            return candidate
    
    return None


def check_data_up_to_date(
    csv_path: Path,
    required_date: date,
) -> Tuple[bool, Optional[date]]:
    """Check if CSV has data up to required_date for any sucursal.
    
    Args:
        csv_path: Path to aggregated_payments_daily.csv
        required_date: Date that must be present in data
        
    Returns:
        Tuple of (is_up_to_date, last_date_in_data)
    """
    if not csv_path.exists():
        return False, None
    
    try:
        df = pd.read_csv(csv_path)
        df["fecha"] = pd.to_datetime(df["fecha"]).dt.date
        last_date = df["fecha"].max()
        return last_date >= required_date, last_date
    except (FileNotFoundError, ValueError, KeyError, pd.errors.EmptyDataError):
        return False, None


def get_historical_dates_for_forecast(
    historical_mapping: Dict[date, date],
    buffer_days: int = 3,
) -> set[date]:
    """Get all historical dates needed for forecast calculation.
    
    Args:
        historical_mapping: Mapping from forecast date to historical date
        buffer_days: Number of days before each historical date to include
        
    Returns:
        Set of all historical dates needed
    """
    historical_dates = set()
    for hist_date in historical_mapping.values():
        for i in range(buffer_days + 1):
            historical_dates.add(hist_date - timedelta(days=i))
    return historical_dates


def _resolve_to_historical_date(
    target_date: date,
    historical_data: pd.DataFrame,
    historical_mapping: Dict[date, date],
    holidays: set[date],
) -> Optional[date]:
    """Resolve a date to its actual historical equivalent.
    
    Helper function to resolve dates to their historical equivalents using
    the same logic as _get_value_from_historical_data.
    
    Args:
        target_date: Date to resolve
        historical_data: DataFrame with historical payment data
        historical_mapping: Mapping from forecast dates to historical dates
        holidays: Set of holiday dates
        
    Returns:
        Historical date equivalent, or None if not found
    """
    # Check if this date is already in the mapping (it might be a forecast date)
    if target_date in historical_mapping:
        return historical_mapping[target_date]
    
    # First check if the target date itself is available and not a holiday
    date_exists = not historical_data[historical_data["fecha"] == target_date].empty
    if date_exists and not is_holiday_or_adjacent(target_date, holidays):
        # Use the date directly if it exists and is not a holiday
        return target_date
    
    # Only go back a week if it's a holiday or doesn't exist
    return find_equivalent_historical_weekday(
        target_date, holidays, max_weeks_back=10
    )


def _get_value_from_historical_data(
    target_date: date,
    metric: str,
    historical_data: pd.DataFrame,
    historical_mapping: Dict[date, date],
    holidays: set[date],
) -> float:
    """Get value from historical data using historical mapping.
    
    Helper function to bridge between historical_mapping approach and
    the shared deposit calculation functions.
    
    Args:
        target_date: Date to get value for
        metric: Metric name (e.g., "ingreso_efectivo")
        historical_data: DataFrame with historical payment data
        historical_mapping: Mapping from forecast dates to historical dates
        holidays: Set of holiday dates
        
    Returns:
        Sum of metric values for the historical date(s) equivalent to target_date
    """
    hist_date = _resolve_to_historical_date(
        target_date, historical_data, historical_mapping, holidays
    )
    
    if not hist_date:
        return 0.0
    
    day_data = historical_data[historical_data["fecha"] == hist_date]
    if day_data.empty:
        return 0.0
    
    return day_data[metric].sum()


def get_all_historical_dates_used(
    forecast_dates: List[date],
    historical_mapping: Dict[date, date],
    full_df: pd.DataFrame,
    holidays: set[date],
    start_date: date,
) -> List[date]:
    """Get all unique historical dates actually used in the forecast.
    
    Collects all historical dates that are used across all forecast dates,
    including dates needed for cash and card deposits. Resolves each date
    to its actual historical equivalent.
    
    Args:
        forecast_dates: List of all forecast dates (typically 5 weekdays)
        historical_mapping: Mapping from forecast dates to historical dates
        full_df: Full DataFrame with all historical payment data (for resolution)
        holidays: Set of holiday dates
        start_date: Start date of forecast (only dates before this are valid)
        
    Returns:
        Sorted list of unique historical dates (oldest to newest)
    """
    historical_dates_set = set()
    
    for forecast_date in forecast_dates:
        # Get the historical date mapped to this forecast date
        hist_date = historical_mapping.get(forecast_date)
        if hist_date and hist_date < start_date:
            historical_dates_set.add(hist_date)
        
        # Get dates needed for cash deposits from the HISTORICAL date
        # (not from forecast_date, since forecast dates are after start_date)
        if hist_date:
            cash_needed_dates = get_dates_needed_for_cash_deposit(hist_date)
            for needed_date in cash_needed_dates:
                # Only process dates before start_date
                if needed_date < start_date:
                    resolved_date = _resolve_to_historical_date(
                        needed_date, full_df, historical_mapping, holidays
                    )
                    if resolved_date and resolved_date < start_date:
                        historical_dates_set.add(resolved_date)
        
        # Get dates needed for card deposits from the HISTORICAL date
        if hist_date:
            card_needed_dates = get_dates_needed_for_card_deposit(hist_date)
            for needed_date in card_needed_dates:
                # Only process dates before start_date
                if needed_date < start_date:
                    resolved_date = _resolve_to_historical_date(
                        needed_date, full_df, historical_mapping, holidays
                    )
                    if resolved_date and resolved_date < start_date:
                        historical_dates_set.add(resolved_date)
    
    # Return sorted list (oldest to newest)
    return sorted(historical_dates_set)


def generate_excel_report(
    forecast_dates: List[date],
    historical_mapping: Dict[date, date],
    forecast_data: pd.DataFrame,
    historical_data: pd.DataFrame,
    holidays: set[date],
    full_df: pd.DataFrame,
    start_date: date,
    output_path: Path,
) -> None:
    """Generate Excel report similar to the provided template.
    
    Creates three sections:
    1. Sales data (historical)
    2. Income summary (forecast)
    3. Income detailed breakdown (text descriptions)
    """
    wb = Workbook()
    ws = wb.active
    ws.title = "Forecast"
    
    # Get all historical dates actually used (sorted chronologically)
    # Use full_df for resolution to ensure we can find all dates (including weekends)
    historical_dates_used = get_all_historical_dates_used(
        forecast_dates, historical_mapping, full_df, holidays, start_date
    )
    
    # Define date columns (first 5 forecast dates for Sections 2 and 3)
    forecast_date_cols = forecast_dates[:5]
    
    # Section 1: Sales Data (Historical) - using actual historical dates
    row = 1
    ws.cell(row, 1, "Sales")
    for col_idx, hist_date in enumerate(historical_dates_used, start=2):
        ws.cell(row, col_idx, format_date_spanish(hist_date))
    
    row += 1
    ws.cell(row, 1, "Cash")
    for col_idx, hist_date in enumerate(historical_dates_used, start=2):
        day_data = historical_data[historical_data["fecha"] == hist_date]
        if not day_data.empty:
            val = day_data["ingreso_efectivo"].sum()
            ws.cell(row, col_idx, f"${val:,.2f}")
    
    row += 1
    ws.cell(row, 1, "Debit")
    for col_idx, hist_date in enumerate(historical_dates_used, start=2):
        day_data = historical_data[historical_data["fecha"] == hist_date]
        if not day_data.empty:
            val = day_data["ingreso_debito"].sum()
            ws.cell(row, col_idx, f"${val:,.2f}")
    
    row += 1
    ws.cell(row, 1, "Credit")
    for col_idx, hist_date in enumerate(historical_dates_used, start=2):
        day_data = historical_data[historical_data["fecha"] == hist_date]
        if not day_data.empty:
            val = day_data["ingreso_credito"].sum()
            ws.cell(row, col_idx, f"${val:,.2f}")
    
    row += 1
    ws.cell(row, 1, "Sum")
    for col_idx, hist_date in enumerate(historical_dates_used, start=2):
        day_data = historical_data[historical_data["fecha"] == hist_date]
        if not day_data.empty:
            val = (
                day_data["ingreso_efectivo"].sum() +
                day_data["ingreso_debito"].sum() +
                day_data["ingreso_credito"].sum()
            )
            ws.cell(row, col_idx, f"${val:,.2f}")
    
    # Section 2: Income Summary (Forecast)
    row += 2
    ws.cell(row, 1, "Income")
    for col_idx, d in enumerate(forecast_date_cols, start=2):
        ws.cell(row, col_idx, format_date_spanish(d))
    
    row += 1
    ws.cell(row, 1, "Cash")
    for col_idx, d in enumerate(forecast_date_cols, start=2):
        day_forecast = forecast_data[forecast_data["fecha"] == d]
        if not day_forecast.empty:
            val = day_forecast["cash_deposit"].iloc[0]
            if val > 0:
                ws.cell(row, col_idx, f"${val:,.2f}")
    
    row += 1
    ws.cell(row, 1, "Debit")
    for col_idx, d in enumerate(forecast_date_cols, start=2):
        day_forecast = forecast_data[forecast_data["fecha"] == d]
        if not day_forecast.empty:
            val = day_forecast["debit_deposit"].iloc[0]
            if val > 0:
                ws.cell(row, col_idx, f"${val:,.2f}")
    
    row += 1
    ws.cell(row, 1, "Credit")
    for col_idx, d in enumerate(forecast_date_cols, start=2):
        day_forecast = forecast_data[forecast_data["fecha"] == d]
        if not day_forecast.empty:
            val = day_forecast["credit_deposit"].iloc[0]
            if val > 0:
                ws.cell(row, col_idx, f"${val:,.2f}")
    
    row += 1
    ws.cell(row, 1, "Sum")
    for col_idx, d in enumerate(forecast_date_cols, start=2):
        day_forecast = forecast_data[forecast_data["fecha"] == d]
        if not day_forecast.empty:
            val = (
                day_forecast["cash_deposit"].iloc[0] +
                day_forecast["debit_deposit"].iloc[0] +
                day_forecast["credit_deposit"].iloc[0]
            )
            ws.cell(row, col_idx, f"${val:,.2f}")
    
    row += 1
    ws.cell(row, 1, "Minus Commissions")
    for col_idx, d in enumerate(forecast_date_cols, start=2):
        day_forecast = forecast_data[forecast_data["fecha"] == d]
        if not day_forecast.empty:
            val = day_forecast["total_commissions"].iloc[0]
            if val > 0:
                ws.cell(row, col_idx, f"${val:,.2f}")
    
    row += 1
    ws.cell(row, 1, "Total")
    for col_idx, d in enumerate(forecast_date_cols, start=2):
        day_forecast = forecast_data[forecast_data["fecha"] == d]
        if not day_forecast.empty:
            val = day_forecast["net_total"].iloc[0]
            ws.cell(row, col_idx, f"${val:,.2f}")
    
    # Section 3: Income Detailed Breakdown
    row += 2
    ws.cell(row, 1, "Income")
    for col_idx, d in enumerate(forecast_date_cols, start=2):
        ws.cell(row, col_idx, format_date_spanish(d))
    
    row += 1
    ws.cell(row, 1, "Cash")
    for col_idx, d in enumerate(forecast_date_cols, start=2):
        desc = _get_cash_description(d, historical_mapping, full_df, holidays, start_date)
        if desc:
            ws.cell(row, col_idx, desc)
    
    row += 1
    ws.cell(row, 1, "Debit")
    for col_idx, d in enumerate(forecast_date_cols, start=2):
        desc = _get_debit_description(d, historical_mapping, full_df, holidays, start_date)
        if desc:
            ws.cell(row, col_idx, desc)
    
    row += 1
    ws.cell(row, 1, "Credit")
    for col_idx, d in enumerate(forecast_date_cols, start=2):
        desc = _get_credit_description(d, historical_mapping, full_df, holidays, start_date)
        if desc:
            ws.cell(row, col_idx, desc)
    
    # Adjust column widths - use max of historical dates and forecast dates
    max_cols = max(len(historical_dates_used), len(forecast_date_cols)) + 1
    for col in range(1, max_cols + 1):
        ws.column_dimensions[get_column_letter(col)].width = 25
    
    wb.save(output_path)


def _get_cash_description(
    forecast_date: date,
    historical_mapping: Dict[date, date],
    full_df: pd.DataFrame,
    holidays: set[date],
    start_date: date,
) -> str:
    """Generate text description for cash deposits.
    
    Calculates needed dates from the historical equivalent of forecast_date,
    then resolves each to its historical equivalent.
    """
    # Get the historical date mapped to this forecast date
    hist_date = historical_mapping.get(forecast_date)
    if not hist_date:
        return ""
    
    # Get needed dates from the historical date (not forecast_date)
    needed_dates = get_dates_needed_for_cash_deposit(hist_date)
    
    if not needed_dates:
        return ""
    
    # Resolve each needed date to its historical equivalent
    # Use full_df to ensure we can find all dates (including weekends)
    dates = []
    for needed_date in needed_dates:
        # Only include dates before start_date
        if needed_date < start_date:
            resolved_date = _resolve_to_historical_date(
                needed_date, full_df, historical_mapping, holidays
            )
            if resolved_date and resolved_date < start_date:
                dates.append(format_date_spanish(resolved_date))
    
    if dates:
        return f"Cash from {', '.join(dates)}"
    
    return ""


def _get_debit_description(
    forecast_date: date,
    historical_mapping: Dict[date, date],
    full_df: pd.DataFrame,
    holidays: set[date],
    start_date: date,
) -> str:
    """Generate text description for debit deposits.
    
    Calculates needed dates from the historical equivalent of forecast_date,
    then resolves each to its historical equivalent.
    """
    # Get the historical date mapped to this forecast date
    hist_date = historical_mapping.get(forecast_date)
    if not hist_date:
        return ""
    
    # Get needed dates from the historical date (not forecast_date)
    needed_dates = get_dates_needed_for_card_deposit(hist_date)
    
    if not needed_dates:
        return ""
    
    # Resolve each needed date to its historical equivalent
    # Use full_df to ensure we can find all dates (including weekends)
    dates = []
    for needed_date in needed_dates:
        # Only include dates before start_date
        if needed_date < start_date:
            resolved_date = _resolve_to_historical_date(
                needed_date, full_df, historical_mapping, holidays
            )
            if resolved_date and resolved_date < start_date:
                dates.append(format_date_spanish(resolved_date))
    
    if dates:
        weekday = forecast_date.weekday()
        if weekday == 0:  # Monday: multiple dates
            return f"Debit from {', '.join(dates)}"
        else:  # Tue-Fri: single date
            return f"Debit from {dates[0]}"
    
    return ""


def _get_credit_description(
    forecast_date: date,
    historical_mapping: Dict[date, date],
    full_df: pd.DataFrame,
    holidays: set[date],
    start_date: date,
) -> str:
    """Generate text description for credit deposits.
    
    Calculates needed dates from the historical equivalent of forecast_date,
    then resolves each to its historical equivalent.
    """
    # Get the historical date mapped to this forecast date
    hist_date = historical_mapping.get(forecast_date)
    if not hist_date:
        return ""
    
    # Get needed dates from the historical date (not forecast_date)
    needed_dates = get_dates_needed_for_card_deposit(hist_date)
    
    if not needed_dates:
        return ""
    
    # Resolve each needed date to its historical equivalent
    # Use full_df to ensure we can find all dates (including weekends)
    dates = []
    for needed_date in needed_dates:
        # Only include dates before start_date
        if needed_date < start_date:
            resolved_date = _resolve_to_historical_date(
                needed_date, full_df, historical_mapping, holidays
            )
            if resolved_date and resolved_date < start_date:
                dates.append(format_date_spanish(resolved_date))
    
    if dates:
        weekday = forecast_date.weekday()
        if weekday == 0:  # Monday: multiple dates
            return f"Credit from {', '.join(dates)}"
        else:  # Tue-Fri: single date
            return f"Credit from {dates[0]}"
    
    return ""


def format_date_full(d: date) -> str:
    """Format date in full format like 'Wednesday 19th' or 'Thursday 20th'."""
    days = [
        "Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
        "Saturday", "Sunday"
    ]
    # Add ordinal suffix (st, nd, rd, th)
    day = d.day
    if 10 <= day % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(day % 10, "th")
    return f"{days[d.weekday()]} {day}{suffix}"


def get_cash_deposit_info(
    forecast_date: date,
    historical_mapping: Dict[date, date],
    holidays: set[date],
    full_df: pd.DataFrame,
) -> str:
    """Get text description of which historical dates are used for cash deposits.
    
    Gets needed dates from forecast_date, then resolves each to its historical equivalent.
    This shows what dates are actually being used in the calculation.
    """
    # Get needed dates from the forecast date
    needed_dates = get_dates_needed_for_cash_deposit(forecast_date)
    
    if not needed_dates:
        return ""
    
    # Resolve each needed date to its historical equivalent
    # This shows what historical dates are actually being used
    dates = []
    for needed_date in needed_dates:
        resolved_hist_date = _resolve_to_historical_date(
            needed_date, full_df, historical_mapping, holidays
        )
        if resolved_hist_date:
            dates.append(format_date_short(resolved_hist_date))
    
    if dates:
        return " + ".join(dates)
    return ""


def get_card_deposit_info(
    forecast_date: date,
    historical_mapping: Dict[date, date],
    holidays: set[date],
    full_df: pd.DataFrame,
) -> str:
    """Get text description of which historical dates are used for card deposits.
    
    Gets needed dates from forecast_date, then resolves each to its historical equivalent.
    This shows what dates are actually being used in the calculation.
    """
    weekday = forecast_date.weekday()
    # Get needed dates from the forecast date
    needed_dates = get_dates_needed_for_card_deposit(forecast_date)
    
    if not needed_dates:
        return ""
    
    # Resolve each needed date to its historical equivalent
    # This shows what historical dates are actually being used
    dates = []
    for needed_date in needed_dates:
        resolved_hist_date = _resolve_to_historical_date(
            needed_date, full_df, historical_mapping, holidays
        )
        if resolved_hist_date:
            if weekday == 0:
                dates.append(format_date_short(resolved_hist_date))
            else:
                dates.append(format_date_full(resolved_hist_date))
    
    if dates:
        if weekday == 0:
            return " + ".join(dates)
        else:
            return dates[0] if dates else ""
    return ""


def main() -> None:
    """Main entry point for naive last week forecast."""
    parser = argparse.ArgumentParser(
        description="Generate naive forecast based on last week's data"
    )
    parser.add_argument(
        "--output",
        type=str,
        default=None,
        help="Output Excel file path (default: forecast_YYYY-MM-DD.xlsx in project root)",
    )
    parser.add_argument(
        "--start-date",
        type=str,
        default=None,
        help="Start date for forecast (YYYY-MM-DD, default: tomorrow)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Don't update data or generate file, just show what would be done",
    )
    
    args = parser.parse_args()
    
    # Determine start date
    if args.start_date:
        start_date = date.fromisoformat(args.start_date)
    else:
        start_date = date.today() + timedelta(days=1)
    
    # Check if data is up to date (need yesterday's data)
    yesterday = date.today() - timedelta(days=1)
    csv_path = config.PROC_PAYMENTS_DIR / "aggregated_payments_daily.csv"
    
    is_up_to_date, last_date = check_data_up_to_date(csv_path, yesterday)
    
    if not is_up_to_date:
        print(f"Data is not up to date. Last date: {last_date}, Required: {yesterday}")
        if not args.dry_run:
            print("Updating payments dataset...")
            build_payments_dataset(
                global_start=date(2022, 11, 1),
                global_end=yesterday,
                max_days_per_chunk=180,
                dry_run=False,
                verbose=False,
            )
        else:
            print("(dry-run: would update payments dataset)")
    else:
        print(f"Data is up to date. Last date: {last_date}")
    
    # Load data
    if not csv_path.exists():
        raise FileNotFoundError(f"Payments data not found at {csv_path}")
    
    df = pd.read_csv(csv_path)
    df["fecha"] = pd.to_datetime(df["fecha"]).dt.date
    
    # Get holidays
    holidays = set(df[df["is_national_holiday"] == True]["fecha"].unique())
    
    # Get next 5 weekdays
    forecast_dates = get_next_weekdays(start_date, count=5)
    
    # Map each forecast date to equivalent historical weekday
    historical_mapping: Dict[date, date] = {}
    for forecast_date in forecast_dates:
        hist_date = find_equivalent_historical_weekday(
            forecast_date, holidays, max_weeks_back=10
        )
        if hist_date:
            historical_mapping[forecast_date] = hist_date
    
    # Get all historical dates needed (including buffer)
    needed_historical_dates = get_historical_dates_for_forecast(
        historical_mapping
    )
    
    # For each forecast date, get needed dates from its HISTORICAL equivalent
    # (not from the forecast date itself, since forecast dates are after start_date)
    # This ensures we only use dates before start_date
    for forecast_date in forecast_dates:
        hist_date = historical_mapping.get(forecast_date)
        if not hist_date:
            continue
        
        # Get dates needed for cash deposits from the historical date
        cash_needed_dates = get_dates_needed_for_cash_deposit(hist_date)
        for needed_date in cash_needed_dates:
            # Only include dates before start_date
            if needed_date < start_date:
                needed_historical_dates.add(needed_date)
        
        # Get dates needed for card deposits from the historical date
        card_needed_dates = get_dates_needed_for_card_deposit(hist_date)
        for needed_date in card_needed_dates:
            # Only include dates before start_date
            if needed_date < start_date:
                needed_historical_dates.add(needed_date)
        
        # Also add the historical date itself (if before start_date)
        if hist_date < start_date:
            needed_historical_dates.add(hist_date)
    
    # Filter historical data - only dates before start_date
    historical_data = df[
        (df["fecha"].isin(needed_historical_dates)) & (df["fecha"] < start_date)
    ].copy()
    
    # Calculate forecasts
    forecast_rows = []
    for forecast_date in forecast_dates:
        hist_date = historical_mapping.get(forecast_date)
        if not hist_date:
            continue
        
        # Get detailed information about which dates are used
        # Pass full_df to ensure we can resolve all dates (historical_data might be filtered)
        cash_info = get_cash_deposit_info(forecast_date, historical_mapping, holidays, df)
        card_info = get_card_deposit_info(forecast_date, historical_mapping, holidays, df)
        
        # Create wrapper function for value retrieval using historical mapping
        def get_value(target_date: date, metric: str) -> float:
            # Only use dates before start_date
            if target_date >= start_date:
                return 0.0
            return _get_value_from_historical_data(
                target_date, metric, historical_data, historical_mapping, holidays
            )
        
        # Use historical date for deposit calculations (not forecast_date)
        # This ensures we only use dates before start_date
        cash_deposit = calculate_cash_deposit(hist_date, get_value)
        credit_deposit, debit_deposit = calculate_card_deposits(hist_date, get_value)
        
        # Calculate commissions
        credit_commission = credit_deposit * 0.033658
        debit_commission = debit_deposit * 0.027838
        total_commissions = credit_commission + debit_commission
        net_total = cash_deposit + debit_deposit + credit_deposit - total_commissions
        
        forecast_rows.append({
            "fecha": forecast_date,
            "historical_date": hist_date,
            "cash_deposit": cash_deposit,
            "credit_deposit": credit_deposit,
            "debit_deposit": debit_deposit,
            "credit_commission": credit_commission,
            "debit_commission": debit_commission,
            "total_commissions": total_commissions,
            "net_total": net_total,
            "cash_info": cash_info,
            "card_info": card_info,
        })
        
        # Print detailed output
        # Format forecast date as "Thursday 20th" style
        forecast_date_str = format_date_full(forecast_date)
        output_parts = []
        if cash_info:
            output_parts.append(f"cash deposits from {cash_info}")
        if card_info:
            output_parts.append(f"card deposits from {card_info}")
        
        if output_parts:
            print(f"- {forecast_date_str}: {'. '.join(output_parts)}.")
        else:
            print(f"- {forecast_date_str}: (no deposits)")
    
    forecast_df = pd.DataFrame(forecast_rows)
    
    # Generate Excel report
    if args.output:
        output_path = Path(args.output)
    else:
        output_path = config.ROOT / f"forecast_{date.today().isoformat()}.xlsx"
    
    if not args.dry_run:
        generate_excel_report(
            forecast_dates,
            historical_mapping,
            forecast_df,
            historical_data,
            holidays,
            df,  # Pass full DataFrame for date resolution
            start_date,  # Pass start_date to filter dates
            output_path,
        )
        print(f"\nForecast report saved to: {output_path}")
    else:
        print(f"\n(dry-run: would save forecast to {output_path})")
        print(f"Forecast dates: {forecast_dates[:5]}")
        print(f"Historical mapping sample: {dict(list(historical_mapping.items())[:3])}")


if __name__ == "__main__":
    main()

