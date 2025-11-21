#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
POS report exporter (Detail / Consolidated)

Usage examples:
  python HTTP_Extraction_Test.py --report Detail --sucursal "CEDIS" \
      --start 2025-08-01 --end 2025-08-31 --outdir ./downloads

  # Pass ID directly:
  python HTTP_Extraction_Test.py --report Consolidated --sucursal-id 5392 \
      --start 2025-08-01 --end 2025-08-31

Environment (optional):
  WS_BASE=https://www.pos.net/POS.Web
  WS_USER=your_user
  WS_PASS=your_password
  WS_SUCURSALES=/path/to/sucursales.json   # {"CEDIS": "5392", "CrediClub": "10075", ...}

Notes:
- If login is required in your tenant, populate WS_USER/WS_PASS.
- CSRF token is auto-detected from the report page.
"""

from __future__ import annotations
import argparse, base64, dataclasses, json, logging, os, re, sys
from datetime import date, datetime
from pathlib import Path
from typing import Dict, Optional, Tuple

import requests
from bs4 import BeautifulSoup

# ------------------------- Config -------------------------
DEFAULT_BASE = os.environ.get("WS_BASE", "https://www.pos.net/POS.Web")

REPORT_ENDPOINTS = {
    "Detail": "ExportSalesDetailReport",
    "Consolidated": "Export",
}

REPORT_PAGE_PATH = "/Reports/ConsolidatedSalesMasterReport"

# Fallback in-code map; override via WS_SUCURSALES JSON if present.
SUCURSAL_DICT_FALLBACK = {
    # Example IDs you mentioned. Extend via WS_SUCURSALES.
    "CrediClub": "10075",
    "CEDIS": "5392",
}

# ------------------------- Helpers -------------------------
def load_sucursal_map() -> Dict[str, str]:
    path = os.environ.get("WS_SUCURSALES")
    if path and Path(path).exists():
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError("WS_SUCURSALES must be a JSON object mapping name->id")
            return {str(k): str(v) for k, v in data.items()}
        except Exception as e:
            logging.warning("Failed to load WS_SUCURSALES (%s): %s", path, e)
    return SUCURSAL_DICT_FALLBACK.copy()

def parse_date(s: str) -> date:
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError:
        raise SystemExit(f"Invalid date '{s}'. Expected YYYY-MM-DD.")

def slugify(value: str) -> str:
    value = re.sub(r"[^\w\s-]", "", value, flags=re.U)
    value = re.sub(r"[-\s]+", "-", value, flags=re.U).strip("-_")
    return value or "unknown"

def ensure_ok(resp: requests.Response, msg: str):
    if not resp.ok:
        snippet = (resp.text or "")[:500].replace("\n", " ")
        raise SystemExit(f"{msg}. HTTP {resp.status_code}. Body: {snippet}")

def get_csrf_from_html(html: str) -> Optional[str]:
    soup = BeautifulSoup(html, "html.parser")
    # Try common patterns
    for name in ["__RequestVerificationToken", "__RequestVerificationTokenWith":=""]:
        # name attribute
        tag = soup.find("input", attrs={"name": "__RequestVerificationToken"})
        if tag and tag.get("value"):
            return tag.get("value")
    # Some pages put it in a meta tag or data attr:
    m = soup.find("meta", attrs={"name": "__RequestVerificationToken"})
    if m and m.get("content"):
        return m.get("content")
    # Look for any hidden input containing 'VerificationToken'
    tag = soup.find("input", attrs={"type": "hidden"}, string=None)
    if tag and "VerificationToken" in (tag.get("name") or "") and tag.get("value"):
        return tag.get("value")
    return None

def login_if_needed(s: requests.Session, base_url: str, user: Optional[str], pwd: Optional[str]) -> None:
    """Attempt a best-effort form login when credentials are provided.
    Adjust field names to match your tenant if they differ."""
    if not user or not pwd:
        return
    login_url = f"{base_url}/Account/Login"
    r = s.get(login_url)
    ensure_ok(r, "Failed to open login page")
    token = get_csrf_from_html(r.text)

    # Try a couple of common field sets
    candidates = [
        {"UserName": user, "Password": pwd},
        {"Email": user, "Password": pwd},
        {"Username": user, "Password": pwd},
    ]
    for fields in candidates:
        data = fields.copy()
        if token:
            data["__RequestVerificationToken"] = token
        r2 = s.post(login_url, data=data, allow_redirects=True)
        if r2.status_code in (200, 302):
            # Heuristic: after login the report page should be reachable
            test = s.get(f"{base_url}{REPORT_PAGE_PATH}")
            if test.status_code in (200, 302):
                logging.info("Login likely succeeded with fields %s", list(fields.keys()))
                return
    raise SystemExit("Login failed. Check WS_USER/WS_PASS and adjust field names if needed.")

def export_report(
    s: requests.Session,
    base_url: str,
    report: str,
    subsidiary_id: str,
    start: date,
    end: date,
) -> Tuple[str, bytes]:
    """Calls the export endpoint and returns (suggested_filename, xlsx_bytes)."""
    report = report.capitalize()
    endpoint = REPORT_ENDPOINTS.get(report)
    if not endpoint:
        raise SystemExit(f"Unknown report '{report}'. Choose from: {', '.join(REPORT_ENDPOINTS)}")

    # Load report page to obtain CSRF token
    report_page = f"{base_url}{REPORT_PAGE_PATH}"
    r = s.get(report_page)
    ensure_ok(r, "Failed to open report page")
    token = get_csrf_from_html(r.text)
    if not token:
        logging.warning("CSRF token not detected; proceeding without it (may fail)")

    url = f"{report_page}/{endpoint}"

    # Payload keys here are based on typical POS exports; adjust if your tenant differs.
    payload = {
        "StartDate": start.strftime("%Y-%m-%d"),
        "EndDate": end.strftime("%Y-%m-%d"),
        "SubsidiaryId": str(subsidiary_id),
        # Some tenants require these extras; harmless if ignored:
        "ReportBy": "Date",
        "IncludeSubsidaries": False,
    }

    headers = {"X-Requested-With": "XMLHttpRequest"}
    if token:
        # Different tenants expect the token in header or form; try header first.
        headers["RequestVerificationToken"] = token

    r = s.post(url, json=payload, headers=headers)
    if r.status_code == 400 and token:
        # Some expect the token in the body instead
        payload["__RequestVerificationToken"] = token
        r = s.post(url, json=payload, headers={"X-Requested-With": "XMLHttpRequest"})
    ensure_ok(r, f"Export failed for {report} {subsidiary_id} {start}..{end}")

    try:
        j = r.json()
    except Exception:
        raise SystemExit(f"Export response is not JSON. Status {r.status_code}. Body starts: {(r.text or '')[:300]}")

    if "fileBase64" not in j:
        raise SystemExit(f"Export missing 'fileBase64'. Keys present: {list(j.keys())}")

    fname = j.get("fileName") or f"{report}.xlsx"
    content = base64.b64decode(j["fileBase64"])
    return fname, content

def choose_sucursal_id(suc_map: Dict[str, str], name: Optional[str], explicit_id: Optional[str]) -> Tuple[str, str]:
    if explicit_id:
        return explicit_id, explicit_id
    if not name:
        raise SystemExit("Provide --sucursal or --sucursal-id.")
    # Exact match first, then case-insensitive
    if name in suc_map:
        return suc_map[name], name
    for k, v in suc_map.items():
        if k.lower() == name.lower():
            return v, k
    # Allow passing the name actually being an ID
    if name.isdigit():
        return name, name
    raise SystemExit(f"Sucursal '{name}' not found. Known: {', '.join(sorted(suc_map))}")

def build_out_name(report: str, sucursal_name: str, start: date, end: date, suggested: str) -> str:
    base = f"{report}_{slugify(sucursal_name)}_{start.isoformat()}_{end.isoformat()}"
    # Keep .xlsx extension even if suggested is weird
    return base + ".xlsx"

# ------------------------- CLI -------------------------
@dataclasses.dataclass
class Args:
    report: str
    sucursal: Optional[str]
    sucursal_id: Optional[str]
    start: date
    end: date
    outdir: Path
    base: str
    user: Optional[str]
    password: Optional[str]
    verbose: bool

def parse_args() -> Args:
    p = argparse.ArgumentParser(description="Download POS reports (Detail/Consolidated)")
    p.add_argument("--report", choices=["Detail", "Consolidated"], required=True)
    p.add_argument("--sucursal", help="Sucursal name (as in your map)")
    p.add_argument("--sucursal-id", help="Sucursal ID (overrides --sucursal)")
    p.add_argument("--start", required=True, type=parse_date)
    p.add_argument("--end", required=True, type=parse_date)
    p.add_argument("--outdir", type=Path, default=Path.cwd())
    p.add_argument("--base", default=DEFAULT_BASE, help=f"Base URL (default {DEFAULT_BASE})")
    p.add_argument("--user", default=os.environ.get("WS_USER"))
    p.add_argument("--password", default=os.environ.get("WS_PASS"))
    p.add_argument("-v", "--verbose", action="store_true")
    a = p.parse_args()

    if a.end < a.start:
        raise SystemExit("--end must be >= --start")

    return Args(
        report=a.report,
        sucursal=a.sucursal,
        sucursal_id=a.sucursal_id,
        start=a.start,
        end=a.end,
        outdir=a.outdir,
        base=a.base.rstrip("/"),
        user=a.user,
        password=a.password,
        verbose=a.verbose,
    )

def main():
    args = parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s: %(message)s",
    )
    suc_map = load_sucursal_map()
    suc_id, suc_name = choose_sucursal_id(suc_map, args.sucursal, args.sucursal_id)

    s = requests.Session()
    s.headers.update({"User-Agent": "Mozilla/5.0"})

    login_if_needed(s, args.base, args.user, args.password)

    suggested, blob = export_report(
        s=s,
        base_url=args.base,
        report=args.report,
        subsidiary_id=suc_id,
        start=args.start,
        end=args.end,
    )

    args.outdir.mkdir(parents=True, exist_ok=True)
    out_name = build_out_name(args.report, suc_name, args.start, args.end, suggested)
    out_path = args.outdir / out_name
    out_path.write_bytes(blob)
    logging.info("Saved %s (%d bytes)", out_path, len(blob))

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
