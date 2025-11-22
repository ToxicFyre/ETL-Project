"""Naive last week forecast based on banking deposit schedule.

This module generates a 14-day forecast by:
1. Checking if aggregated_payments_daily.csv is up to date
2. Finding equivalent weekdays from the past week (skipping holidays)
3. Calculating expected deposits based on banking schedule
4. Generating an Excel report similar to the provided template
"""

from __future__ import annotations

import argparse
from datetime import date, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pandas as pd
from openpyxl import Workbook
from openpyxl.utils import get_column_letter

from pos_etl import config
from pos_etl.build_payments_dataset import build_payments_dataset


def is_weekday(d: date) -> bool:
    """Check if a date is a weekday (Monday-Friday)."""
    return d.weekday() < 5


def get_next_weekdays(start_date: date, count: int = 14) -> List[date]:
    """Get the next N weekdays starting from start_date."""
    weekdays = []
    current = start_date
    while len(weekdays) < count:
        if is_weekday(current):
            weekdays.append(current)
        current += timedelta(days=1)
    return weekdays


def is_holiday_or_adjacent(d: date, holidays: set[date]) -> bool:
    """Check if a date is a holiday or adjacent to a holiday."""
    return (
        d in holidays
        or (d - timedelta(days=1)) in holidays
        or (d + timedelta(days=1)) in holidays
    )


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


def calculate_cash_deposits(
    forecast_date: date,
    historical_data: pd.DataFrame,
    historical_mapping: Dict[date, date],
    holidays: set[date],
) -> float:
    """Calculate cash deposits for a given forecast date.
    
    Cash deposits are batched:
      - Monday: deposits from Fri+Sat+Sun (weekend cash)
      - Wednesday: deposits from Mon+Tue
      - Friday: deposits from Wed+Thu
    
    Calculates which dates are needed based on the forecast date,
    then finds historical equivalents for those dates.
    
    Args:
        forecast_date: The forecast date when deposits are made
        historical_data: DataFrame with historical payment data
        historical_mapping: Mapping from forecast dates to historical dates
        holidays: Set of holiday dates
        
    Returns:
        Total cash deposit amount
    """
    weekday = forecast_date.weekday()  # 0=Monday, 4=Friday
    
    # First, determine which dates we need based on the forecast date
    if weekday == 0:  # Monday: Fri+Sat+Sun
        friday_before = forecast_date - timedelta(days=3)
        saturday = forecast_date - timedelta(days=2)
        sunday = forecast_date - timedelta(days=1)
        needed_dates = [friday_before, saturday, sunday]
    elif weekday == 2:  # Wednesday: Mon+Tue
        monday = forecast_date - timedelta(days=2)
        tuesday = forecast_date - timedelta(days=1)
        needed_dates = [monday, tuesday]
    elif weekday == 4:  # Friday: Wed+Thu
        wednesday = forecast_date - timedelta(days=2)
        thursday = forecast_date - timedelta(days=1)
        needed_dates = [wednesday, thursday]
    else:
        return 0.0  # No cash deposits on Tue/Thu
    
    # Now find historical equivalents for each needed date
    hist_dates = []
    for needed_date in needed_dates:
        # Check if this date is already in the mapping (it might be a forecast date)
        if needed_date in historical_mapping:
            hist_dates.append(historical_mapping[needed_date])
        else:
            # Find historical equivalent (same weekday, skipping holidays)
            hist_equiv = find_equivalent_historical_weekday(
                needed_date, holidays, max_weeks_back=10
            )
            if hist_equiv:
                hist_dates.append(hist_equiv)
    
    total = 0.0
    for hist_date in hist_dates:
        day_data = historical_data[
            historical_data["fecha"] == hist_date
        ]
        if not day_data.empty:
            total += day_data["ingreso_efectivo"].sum()
    return total


def calculate_card_deposits(
    forecast_date: date,
    historical_data: pd.DataFrame,
    historical_mapping: Dict[date, date],
    holidays: set[date],
) -> Tuple[float, float]:
    """Calculate credit and debit deposits for a given forecast date.
    
    Credit/Debit deposits: 1-day lag (next business day)
      - Monday: deposits from previous Fri+Sat+Sun
      - Tuesday: deposits from Monday
      - Wednesday: deposits from Tuesday
      - Thursday: deposits from Wednesday
      - Friday: deposits from Thursday
    
    Calculates which dates are needed based on the forecast date,
    then finds historical equivalents for those dates.
    
    Args:
        forecast_date: The forecast date when deposits are made
        historical_data: DataFrame with historical payment data
        historical_mapping: Mapping from forecast dates to historical dates
        holidays: Set of holiday dates
    
    Returns:
        Tuple of (credit_deposit, debit_deposit)
    """
    weekday = forecast_date.weekday()  # 0=Monday, 4=Friday
    
    # First, determine which dates we need based on the forecast date
    if weekday == 0:  # Monday: previous Fri+Sat+Sun
        friday_before = forecast_date - timedelta(days=3)
        saturday = forecast_date - timedelta(days=2)
        sunday = forecast_date - timedelta(days=1)
        needed_dates = [friday_before, saturday, sunday]
    else:  # Tue-Fri: previous business day
        prev_business_day = forecast_date - timedelta(days=1)
        # Skip weekends
        while prev_business_day.weekday() >= 5:
            prev_business_day -= timedelta(days=1)
        needed_dates = [prev_business_day]
    
    # Now find historical equivalents for each needed date
    hist_dates = []
    for needed_date in needed_dates:
        # Check if this date is already in the mapping (it might be a forecast date)
        if needed_date in historical_mapping:
            hist_dates.append(historical_mapping[needed_date])
        else:
            # First check if the needed date itself is available and not a holiday
            # Check if date exists in historical data and is not a holiday
            date_exists = not historical_data[historical_data["fecha"] == needed_date].empty
            if date_exists and not is_holiday_or_adjacent(needed_date, holidays):
                # Use the date directly if it exists and is not a holiday
                hist_dates.append(needed_date)
            else:
                # Only go back a week if it's a holiday or doesn't exist
                hist_equiv = find_equivalent_historical_weekday(
                    needed_date, holidays, max_weeks_back=10
                )
                if hist_equiv:
                    hist_dates.append(hist_equiv)
    
    credit_total = 0.0
    debit_total = 0.0
    
    for hist_date in hist_dates:
        day_data = historical_data[
            historical_data["fecha"] == hist_date
        ]
        if not day_data.empty:
            credit_total += day_data["ingreso_credito"].sum()
            debit_total += day_data["ingreso_debito"].sum()
    
    return credit_total, debit_total


def format_date_spanish(d: date) -> str:
    """Format date in Spanish format like 'Jueves 20 de Noviembre'."""
    days = [
        "Lunes", "Martes", "Miércoles", "Jueves", "Viernes",
        "Sábado", "Domingo"
    ]
    months = [
        "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio",
        "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre"
    ]
    return f"{days[d.weekday()]} {d.day} de {months[d.month - 1]}"


def generate_excel_report(
    forecast_dates: List[date],
    historical_mapping: Dict[date, date],
    forecast_data: pd.DataFrame,
    historical_data: pd.DataFrame,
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
    
    # Define date columns (first 5 forecast dates)
    date_cols = forecast_dates[:5]
    
    # Section 1: Sales Data (Historical)
    row = 1
    ws.cell(row, 1, "Sales")
    for col_idx, d in enumerate(date_cols, start=2):
        ws.cell(row, col_idx, format_date_spanish(d))
    
    row += 1
    ws.cell(row, 1, "Cash")
    for col_idx, d in enumerate(date_cols, start=2):
        hist_date = historical_mapping.get(d)
        if hist_date:
            day_data = historical_data[
                historical_data["fecha"] == hist_date
            ]
            if not day_data.empty:
                val = day_data["ingreso_efectivo"].sum()
                ws.cell(row, col_idx, f"${val:,.2f}")
    
    row += 1
    ws.cell(row, 1, "Debit")
    for col_idx, d in enumerate(date_cols, start=2):
        hist_date = historical_mapping.get(d)
        if hist_date:
            day_data = historical_data[
                historical_data["fecha"] == hist_date
            ]
            if not day_data.empty:
                val = day_data["ingreso_debito"].sum()
                ws.cell(row, col_idx, f"${val:,.2f}")
    
    row += 1
    ws.cell(row, 1, "Credit")
    for col_idx, d in enumerate(date_cols, start=2):
        hist_date = historical_mapping.get(d)
        if hist_date:
            day_data = historical_data[
                historical_data["fecha"] == hist_date
            ]
            if not day_data.empty:
                val = day_data["ingreso_credito"].sum()
                ws.cell(row, col_idx, f"${val:,.2f}")
    
    row += 1
    ws.cell(row, 1, "Sum")
    for col_idx, d in enumerate(date_cols, start=2):
        hist_date = historical_mapping.get(d)
        if hist_date:
            day_data = historical_data[
                historical_data["fecha"] == hist_date
            ]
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
    for col_idx, d in enumerate(date_cols, start=2):
        ws.cell(row, col_idx, format_date_spanish(d))
    
    row += 1
    ws.cell(row, 1, "Cash")
    for col_idx, d in enumerate(date_cols, start=2):
        day_forecast = forecast_data[forecast_data["fecha"] == d]
        if not day_forecast.empty:
            val = day_forecast["cash_deposit"].iloc[0]
            if val > 0:
                ws.cell(row, col_idx, f"${val:,.2f}")
    
    row += 1
    ws.cell(row, 1, "Debit")
    for col_idx, d in enumerate(date_cols, start=2):
        day_forecast = forecast_data[forecast_data["fecha"] == d]
        if not day_forecast.empty:
            val = day_forecast["debit_deposit"].iloc[0]
            if val > 0:
                ws.cell(row, col_idx, f"${val:,.2f}")
    
    row += 1
    ws.cell(row, 1, "Credit")
    for col_idx, d in enumerate(date_cols, start=2):
        day_forecast = forecast_data[forecast_data["fecha"] == d]
        if not day_forecast.empty:
            val = day_forecast["credit_deposit"].iloc[0]
            if val > 0:
                ws.cell(row, col_idx, f"${val:,.2f}")
    
    row += 1
    ws.cell(row, 1, "Sum")
    for col_idx, d in enumerate(date_cols, start=2):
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
    for col_idx, d in enumerate(date_cols, start=2):
        day_forecast = forecast_data[forecast_data["fecha"] == d]
        if not day_forecast.empty:
            val = day_forecast["total_commissions"].iloc[0]
            if val > 0:
                ws.cell(row, col_idx, f"${val:,.2f}")
    
    row += 1
    ws.cell(row, 1, "Total")
    for col_idx, d in enumerate(date_cols, start=2):
        day_forecast = forecast_data[forecast_data["fecha"] == d]
        if not day_forecast.empty:
            val = day_forecast["net_total"].iloc[0]
            ws.cell(row, col_idx, f"${val:,.2f}")
    
    # Section 3: Income Detailed Breakdown
    row += 2
    ws.cell(row, 1, "Income")
    for col_idx, d in enumerate(date_cols, start=2):
        ws.cell(row, col_idx, format_date_spanish(d))
    
    row += 1
    ws.cell(row, 1, "Cash")
    for col_idx, d in enumerate(date_cols, start=2):
        desc = _get_cash_description(d, historical_mapping)
        if desc:
            ws.cell(row, col_idx, desc)
    
    row += 1
    ws.cell(row, 1, "Debit")
    for col_idx, d in enumerate(date_cols, start=2):
        desc = _get_debit_description(d, historical_mapping)
        if desc:
            ws.cell(row, col_idx, desc)
    
    row += 1
    ws.cell(row, 1, "Credit")
    for col_idx, d in enumerate(date_cols, start=2):
        desc = _get_credit_description(d, historical_mapping)
        if desc:
            ws.cell(row, col_idx, desc)
    
    # Adjust column widths
    for col in range(1, len(date_cols) + 2):
        ws.column_dimensions[get_column_letter(col)].width = 25
    
    wb.save(output_path)


def _get_cash_description(
    forecast_date: date,
    historical_mapping: Dict[date, date],
) -> str:
    """Generate text description for cash deposits."""
    hist_deposit_date = historical_mapping.get(forecast_date)
    if not hist_deposit_date:
        return ""
    
    weekday = forecast_date.weekday()
    
    if weekday == 0:  # Monday: Fri+Sat+Sun
        hist_friday_before = hist_deposit_date - timedelta(days=3)
        hist_saturday = hist_deposit_date - timedelta(days=2)
        hist_sunday = hist_deposit_date - timedelta(days=1)
        
        dates = []
        for hist_date in [hist_friday_before, hist_saturday, hist_sunday]:
            dates.append(format_date_spanish(hist_date))
        
        if dates:
            return f"Cash from {', '.join(dates)}"
    
    elif weekday == 2:  # Wednesday: Mon+Tue
        hist_monday = hist_deposit_date - timedelta(days=2)
        hist_tuesday = hist_deposit_date - timedelta(days=1)
        
        dates = []
        for hist_date in [hist_monday, hist_tuesday]:
            dates.append(format_date_spanish(hist_date))
        
        if dates:
            return f"Cash from {', '.join(dates)}"
    
    elif weekday == 4:  # Friday: Wed+Thu
        hist_wednesday = hist_deposit_date - timedelta(days=2)
        hist_thursday = hist_deposit_date - timedelta(days=1)
        
        dates = []
        for hist_date in [hist_wednesday, hist_thursday]:
            dates.append(format_date_spanish(hist_date))
        
        if dates:
            return f"Cash from {', '.join(dates)}"
    
    return ""


def _get_debit_description(
    forecast_date: date,
    historical_mapping: Dict[date, date],
) -> str:
    """Generate text description for debit deposits."""
    hist_deposit_date = historical_mapping.get(forecast_date)
    if not hist_deposit_date:
        return ""
    
    weekday = forecast_date.weekday()
    
    if weekday == 0:  # Monday: previous Fri+Sat+Sun
        hist_friday_before = hist_deposit_date - timedelta(days=3)
        hist_saturday = hist_deposit_date - timedelta(days=2)
        hist_sunday = hist_deposit_date - timedelta(days=1)
        
        dates = []
        for hist_date in [hist_friday_before, hist_saturday, hist_sunday]:
            dates.append(format_date_spanish(hist_date))
        
        if dates:
            return f"Debit from {', '.join(dates)}"
    else:  # Tue-Fri: previous business day
        hist_prev_business_day = hist_deposit_date - timedelta(days=1)
        while hist_prev_business_day.weekday() >= 5:
            hist_prev_business_day -= timedelta(days=1)
        
        return f"Debit from {format_date_spanish(hist_prev_business_day)}"
    
    return ""


def _get_credit_description(
    forecast_date: date,
    historical_mapping: Dict[date, date],
) -> str:
    """Generate text description for credit deposits."""
    hist_deposit_date = historical_mapping.get(forecast_date)
    if not hist_deposit_date:
        return ""
    
    weekday = forecast_date.weekday()
    
    if weekday == 0:  # Monday: previous Fri+Sat+Sun
        hist_friday_before = hist_deposit_date - timedelta(days=3)
        hist_saturday = hist_deposit_date - timedelta(days=2)
        hist_sunday = hist_deposit_date - timedelta(days=1)
        
        dates = []
        for hist_date in [hist_friday_before, hist_saturday, hist_sunday]:
            dates.append(format_date_spanish(hist_date))
        
        if dates:
            return f"Credit from {', '.join(dates)}"
    else:  # Tue-Fri: previous business day
        hist_prev_business_day = hist_deposit_date - timedelta(days=1)
        while hist_prev_business_day.weekday() >= 5:
            hist_prev_business_day -= timedelta(days=1)
        
        return f"Credit from {format_date_spanish(hist_prev_business_day)}"
    
    return ""


def format_date_short(d: date) -> str:
    """Format date in short Spanish format like 'Wed 19' or 'Jue 20'."""
    day_abbrev = ["Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom"][d.weekday()]
    return f"{day_abbrev} {d.day}"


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
) -> str:
    """Get text description of which historical dates are used for cash deposits."""
    weekday = forecast_date.weekday()
    
    # First, determine which dates we need based on the forecast date
    if weekday == 0:  # Monday: Fri+Sat+Sun
        friday_before = forecast_date - timedelta(days=3)
        saturday = forecast_date - timedelta(days=2)
        sunday = forecast_date - timedelta(days=1)
        needed_dates = [friday_before, saturday, sunday]
    elif weekday == 2:  # Wednesday: Mon+Tue
        monday = forecast_date - timedelta(days=2)
        tuesday = forecast_date - timedelta(days=1)
        needed_dates = [monday, tuesday]
    elif weekday == 4:  # Friday: Wed+Thu
        wednesday = forecast_date - timedelta(days=2)
        thursday = forecast_date - timedelta(days=1)
        needed_dates = [wednesday, thursday]
    else:
        return ""
    
    # Now find historical equivalents for each needed date
    dates = []
    for needed_date in needed_dates:
        if needed_date in historical_mapping:
            hist_date = historical_mapping[needed_date]
        else:
            # First check if the needed date itself is available and not a holiday
            # We need to check if it would be in historical_data, but we don't have access here
            # So we'll use the date if it's not a holiday (assuming it exists)
            if not is_holiday_or_adjacent(needed_date, holidays):
                hist_date = needed_date
            else:
                # Only go back a week if it's a holiday
                hist_date = find_equivalent_historical_weekday(
                    needed_date, holidays, max_weeks_back=10
                )
        if hist_date:
            dates.append(format_date_short(hist_date))
    
    if dates:
        return " + ".join(dates)
    return ""


def get_card_deposit_info(
    forecast_date: date,
    historical_mapping: Dict[date, date],
    holidays: set[date],
) -> str:
    """Get text description of which historical dates are used for card deposits."""
    weekday = forecast_date.weekday()
    
    # First, determine which dates we need based on the forecast date
    if weekday == 0:  # Monday: previous Fri+Sat+Sun
        friday_before = forecast_date - timedelta(days=3)
        saturday = forecast_date - timedelta(days=2)
        sunday = forecast_date - timedelta(days=1)
        needed_dates = [friday_before, saturday, sunday]
    else:  # Tue-Fri: previous business day
        prev_business_day = forecast_date - timedelta(days=1)
        while prev_business_day.weekday() >= 5:
            prev_business_day -= timedelta(days=1)
        needed_dates = [prev_business_day]
    
    # Now find historical equivalents for each needed date
    dates = []
    for needed_date in needed_dates:
        if needed_date in historical_mapping:
            hist_date = historical_mapping[needed_date]
        else:
            # First check if the needed date itself is available and not a holiday
            if not is_holiday_or_adjacent(needed_date, holidays):
                hist_date = needed_date
            else:
                # Only go back a week if it's a holiday
                hist_date = find_equivalent_historical_weekday(
                    needed_date, holidays, max_weeks_back=10
                )
        if hist_date:
            if weekday == 0:
                dates.append(format_date_short(hist_date))
            else:
                dates.append(format_date_full(hist_date))
    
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
    
    # Get next 14 weekdays
    forecast_dates = get_next_weekdays(start_date, count=14)
    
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
    
    # Also add all forecast dates and their needed dates (for deposit calculations)
    # to ensure we have data for dates like Wednesday 19th when forecasting Thursday 20th
    for forecast_date in forecast_dates:
        needed_historical_dates.add(forecast_date)
        # Add dates needed for cash deposits
        weekday = forecast_date.weekday()
        if weekday == 0:  # Monday: Fri+Sat+Sun
            needed_historical_dates.add(forecast_date - timedelta(days=3))
            needed_historical_dates.add(forecast_date - timedelta(days=2))
            needed_historical_dates.add(forecast_date - timedelta(days=1))
        elif weekday == 2:  # Wednesday: Mon+Tue
            needed_historical_dates.add(forecast_date - timedelta(days=2))
            needed_historical_dates.add(forecast_date - timedelta(days=1))
        elif weekday == 4:  # Friday: Wed+Thu
            needed_historical_dates.add(forecast_date - timedelta(days=2))
            needed_historical_dates.add(forecast_date - timedelta(days=1))
        # Add dates needed for card deposits
        if weekday == 0:  # Monday: previous Fri+Sat+Sun
            needed_historical_dates.add(forecast_date - timedelta(days=3))
            needed_historical_dates.add(forecast_date - timedelta(days=2))
            needed_historical_dates.add(forecast_date - timedelta(days=1))
        else:  # Tue-Fri: previous business day
            prev_business_day = forecast_date - timedelta(days=1)
            while prev_business_day.weekday() >= 5:
                prev_business_day -= timedelta(days=1)
            needed_historical_dates.add(prev_business_day)
    
    # Filter historical data
    historical_data = df[df["fecha"].isin(needed_historical_dates)].copy()
    
    # Calculate forecasts
    forecast_rows = []
    for forecast_date in forecast_dates:
        hist_date = historical_mapping.get(forecast_date)
        if not hist_date:
            continue
        
        # Get detailed information about which dates are used
        cash_info = get_cash_deposit_info(forecast_date, historical_mapping, holidays)
        card_info = get_card_deposit_info(forecast_date, historical_mapping, holidays)
        
        cash_deposit = calculate_cash_deposits(
            forecast_date, historical_data, historical_mapping, holidays
        )
        credit_deposit, debit_deposit = calculate_card_deposits(
            forecast_date, historical_data, historical_mapping, holidays
        )
        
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
            output_path,
        )
        print(f"\nForecast report saved to: {output_path}")
    else:
        print(f"\n(dry-run: would save forecast to {output_path})")
        print(f"Forecast dates: {forecast_dates[:5]}")
        print(f"Historical mapping sample: {dict(list(historical_mapping.items())[:3])}")


if __name__ == "__main__":
    main()

