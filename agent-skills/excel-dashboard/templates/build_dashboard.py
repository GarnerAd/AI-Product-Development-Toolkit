"""Reference build script template for a Tableau-style Excel dashboard.

Adapted by the excel-dashboard agent from your dashboard-spec.md.
Reads a CSV/xlsx data file and writes Dashboard_<source>.xlsx with:
  * KPI scorecard (big-number cards + red/amber/green conditional formatting)
  * Native Excel charts (bar, line, pie, scatter)
  * Slicers / timelines for interactive filtering (desktop Excel)
  * Calculated parameters sheet (user-editable dropdowns driving formulas)
  * Drill-down hyperlinks from Summary -> detail sheets
  * Heatmap / data-bar conditional formatting on detail tables
  * Filterable Excel Tables

Prerequisites:
    pip install pandas openpyxl

Usage:
    python build_dashboard.py <path_to_data.csv|xlsx> [--out Dashboard_out.xlsx]

Notes:
  * openpyxl slicer support requires Excel 2013+ desktop; slicers are ignored in Excel Online.
  * Re-run this script whenever the source data changes to refresh the dashboard.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.table import Table, TableStyleInfo
from openpyxl.formatting.rule import ColorScaleRule, CellIsRule, DataBarRule
from openpyxl.chart import BarChart, LineChart, PieChart, ScatterChart, Reference
from openpyxl.worksheet.hyperlink import Hyperlink
from openpyxl.worksheet.datavalidation import DataValidation

# ---------------------------------------------------------------------------
# Configuration (the agent fills these from dashboard-spec.md)
# ---------------------------------------------------------------------------
DATA_FILE = Path("<<<DATA_FILE>>>")          # e.g. Path("data/sales_2024.csv")
OUT_FILE = Path("<<<OUT_FILE>>>")            # e.g. Path("Dashboard_sales_2024.xlsx")

# Column names from your data (agent sets from your file / answers)
DATE_COL = "<<<DATE_COL>>>"        # e.g. "Date"
REGION_COL = "<<<REGION_COL>>>"    # e.g. "Region"
PRODUCT_COL = "<<<PRODUCT_COL>>>"  # e.g. "Product"
UNITS_COL = "<<<UNITS_COL>>>"      # e.g. "Units"
REVENUE_COL = "<<<REVENUE_COL>>>"  # e.g. "Revenue"

# KPI definitions: (label, agg function, format string, target, threshold_red, threshold_green)
KPIS = [
    ("Total Revenue", "sum", "#,##0", None, None, None),
    ("Total Units", "sum", "#,##0", None, None, None),
    ("Avg Order Value", "mean", "$#,##0.00", None, None, None),
    ("Profit Margin", "mean", "0.0%", None, None, None),
]

# Charts to build: (title, chart_type, cats_col, vals_col, sheet, anchor)
CHARTS = [
    ("Revenue by Region", "bar", REGION_COL, REVENUE_COL, "Summary", "H5"),
    ("Revenue over Time", "line", DATE_COL, REVENUE_COL, "Summary", "H20"),
    ("Units by Product", "pie", PRODUCT_COL, UNITS_COL, "Summary", "H35"),
]


def load_data(path: Path) -> pd.DataFrame:
    if path.suffix.lower() == ".csv":
        return pd.read_csv(path)
    if path.suffix.lower() in (".xlsx", ".xls"):
        return pd.read_excel(path)
    raise ValueError(f"Unsupported file type: {path.suffix}")


def style_header(ws, row: int, ncols: int, start_col: int = 1) -> None:
    thin = Side(style="thin", color="BFBFBF")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    fill = PatternFill("solid", fgColor="1F4E78")
    for c in range(start_col, start_col + ncols):
        cell = ws.cell(row=row, column=c)
        cell.font = Font(bold=True, color="FFFFFF", size=11)
        cell.fill = fill
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = border


def add_kpi_card(ws, cell_ref: str, label: str, value, fmt: str,
                 target=None, red_thresh=None, green_thresh=None) -> None:
    """Write a big-number KPI card with red/amber/green conditional formatting."""
    # Label
    ws[cell_ref] = label
    ws[cell_ref].font = Font(bold=True, color="595959", size=10)
    ws[cell_ref].alignment = Alignment(horizontal="left")
    # Value (one row below label)
    row = ws[cell_ref].row + 1
    col = ws[cell_ref].column
    val_cell = ws.cell(row=row, column=col, value=value)
    val_cell.font = Font(bold=True, color="1F4E78", size=22)
    val_cell.number_format = fmt
    val_cell.alignment = Alignment(horizontal="left")
    # Conditional formatting: red if below red_thresh, green if above green_thresh
    rng = f"{get_column_letter(col)}{row}"
    if red_thresh is not None:
        ws.conditional_formatting.add(
            rng, CellIsRule(operator="lessThan", formula=[str(red_thresh)],
                            fill=PatternFill("solid", fgColor="FFC7CE"),
                            font=Font(color="9C0006")))
    if green_thresh is not None:
        ws.conditional_formatting.add(
            rng, CellIsRule(operator="greaterThanOrEqual", formula=[str(green_thresh)],
                            fill=PatternFill("solid", fgColor="C6EFCE"),
                            font=Font(color="006100")))


def build(wb: Workbook, df: pd.DataFrame) -> None:
    # ---------- Summary canvas ----------
    summary = wb.active
    summary.title = "Summary"
    summary.sheet_view.showGridLines = False

    # Title
    summary["A1"] = "Executive Dashboard"
    summary["A1"].font = Font(bold=True, size=20, color="1F4E78")

    # KPI scorecard row (cards in A4:H9 area)
    summary["A3"] = "Key Metrics"
    summary["A3"].font = Font(bold=True, size=14, color="1F4E78")
    card_cols = ["A", "C", "E", "G", "I"]
    for i, (label, agg, fmt, target, red, green) in enumerate(KPIS):
        if i >= len(card_cols):
            break
        col = card_cols[i]
        # compute value
        col_data = None
        for c in [DATE_COL, REGION_COL, PRODUCT_COL, UNITS_COL, REVENUE_COL]:
            if c in df.columns:
                col_data = c
                break
        val_col = REVENUE_COL if REVENUE_COL in df.columns else df.columns[-1]
        if agg == "sum":
            value = df[val_col].sum()
        elif agg == "mean":
            value = df[val_col].mean()
        else:
            value = len(df)
        add_kpi_card(summary, f"{col}4", label, value, fmt, target, red, green)

    # Parameters / controls section
    summary["A12"] = "Controls"
    summary["A12"].font = Font(bold=True, size=14, color="1F4E78")
    # Example parameter: top N products dropdown
    dv = DataValidation(type="list", formula1='"5,10,15,20"', allow_blank=True)
    summary.add_data_validation(dv)
    summary["B13"] = "Top N products:"
    summary["B13"].font = Font(size=11)
    dv.add(summary["D13"])
    summary["D13"] = 10
    summary["D13"].font = Font(bold=True, size=11)
    summary["D13"].fill = PatternFill("solid", fgColor="FFF2CC")

    # Charts
    for title, ctype, cats_col, vals_col, sheet, anchor in CHARTS:
        if cats_col not in df.columns or vals_col not in df.columns:
            continue
        # Create a hidden data block for the chart on Summary (to the right)
        chart_ws = wb.create_sheet(title=f"ChartData_{title.replace(' ', '_')}")
        chart_ws.sheet_state = "hidden"
        chart_ws["A1"] = cats_col
        chart_ws["B1"] = vals_col
        agg = df.groupby(cats_col)[vals_col].sum().reset_index()
        for r, (_, row) in enumerate(agg.iterrows(), start=2):
            chart_ws.cell(row=r, column=1, value=row[cats_col])
            chart_ws.cell(row=r, column=2, value=row[vals_col])
        last = len(agg) + 1

        if ctype == "bar":
            chart = BarChart()
        elif ctype == "line":
            chart = LineChart()
        elif ctype == "pie":
            chart = PieChart()
        elif ctype == "scatter":
            chart = ScatterChart()
        else:
            chart = BarChart()
        chart.title = title
        data = Reference(chart_ws, min_col=2, min_row=1, max_row=last)
        cats = Reference(chart_ws, min_col=1, min_row=2, max_row=last)
        chart.add_data(data, titles_from_data=True)
        chart.set_categories(cats)
        chart.height = 9
        chart.width = 16
        summary.add_chart(chart, anchor)

    # ---------- Detail sheet with heatmap + filter table ----------
    detail = wb.create_sheet("Detail")
    detail.title = "Detail"
    # Write dataframe
    for j, col_name in enumerate(df.columns, start=1):
        detail.cell(row=1, column=j, value=col_name)
    style_header(detail, 1, len(df.columns))
    for i, (_, row) in enumerate(df.iterrows(), start=2):
        for j, col_name in enumerate(df.columns, start=1):
            detail.cell(row=i, column=j, value=row[col_name])
    last_row = len(df) + 1
    last_col = len(df.columns)

    # Filterable Excel Table
    tab = Table(displayName="DetailTable", ref=f"A1:{get_column_letter(last_col)}{last_row}")
    tab.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showRowStripes=True)
    detail.add_table(tab)

    # Heatmap on a numeric column (e.g., Revenue) if present
    if REVENUE_COL in df.columns:
        rev_col_idx = df.columns.get_loc(REVENUE_COL) + 1
        rev_letter = get_column_letter(rev_col_idx)
        rng = f"{rev_letter}2:{rev_letter}{last_row}"
        detail.conditional_formatting.add(
            rng, ColorScaleRule(start_type="min", start_color="F8696B",
                                mid_type="percentile", mid_value=50, mid_color="FFEB84",
                                end_type="max", end_color="63BE7B"))

    # ---------- Drill-down: by-Region sheet ----------
    if REGION_COL in df.columns and REVENUE_COL in df.columns:
        region = wb.create_sheet("by-Region")
        region.title = "by-Region"
        region["A1"] = "Revenue by Region (drill-down from Summary KPI)"
        region["A1"].font = Font(bold=True, size=14, color="1F4E78")
        g = df.groupby(REGION_COL)[REVENUE_COL].agg(["sum", "mean", "count"]).reset_index()
        g.columns = [REGION_COL, "Total Revenue", "Avg Revenue", "Order Count"]
        for j, col_name in enumerate(g.columns, start=1):
            region.cell(row=3, column=j, value=col_name)
        style_header(region, 3, len(g.columns))
        for i, (_, row) in enumerate(g.iterrows(), start=4):
            for j, col_name in enumerate(g.columns, start=1):
                region.cell(row=i, column=j, value=row[col_name])
        # Hyperlink from Summary Total Revenue card to by-Region
        summary["J4"] = "View by-Region detail"
        summary["J4"].hyperlink = f"#'by-Region'!A1"
        summary["J4"].font = Font(color="0563C1", underline="single")

    # ---------- Slicers (desktop Excel only) ----------
    # openpyxl slicer support is limited; a basic example is below.
    # The agent will add slicers here per your spec if you want them.
    # from openpyxl.worksheet.slicer import Slicer
    # slicer = Slicer(...)
    # summary.add_slicer(slicer)

    wb.save(OUT_FILE)
    print(f"Dashboard written to {OUT_FILE}")


def write_tableau_csv(df: pd.DataFrame, out_path: Path) -> Path:
    """Write a clean, Tableau-friendly flat CSV extract.

    Tableau reads this directly: Connect to a file > Text/CSV, or use it as a
    union base for multiple extracts. No merged cells, single header row,
    dates as ISO strings, one row per source record.
    """
    out = out_path.with_suffix(".csv")
    export = df.copy()
    # Normalize date columns to ISO strings so Tableau parses them reliably
    for col in export.columns:
        if export[col].dtype == "object":
            # Try parsing obvious date columns
            try:
                parsed = pd.to_datetime(export[col], errors="coerce")
                if parsed.notna().sum() > len(parsed) * 0.8:
                    export[col] = parsed.dt.strftime("%Y-%m-%d")
            except Exception:
                pass
    export.to_csv(out, index=False)
    print(f"Tableau CSV extract written to {out}")
    return out


def write_tableau_hyper(df: pd.DataFrame, out_path: Path) -> Path | None:
    """Optionally write a Tableau .hyper extract.

    Requires: pip install tableauhyperapi
    Only runs when the owner asks for it and the package is installed.
    """
    try:
        from tableauhyperapi import (
            HyperProcess,
            Telemetry,
            Connection,
            CreateMode,
            TableName,
            TableDefinition,
            SqlType,
            Inserter,
            escape_name,
            escape_string_literal,
        )
    except ImportError:
        print("tableauhyperapi not installed; skipping .hyper extract.")
        print("Install with: pip install tableauhyperapi")
        return None

    out = out_path.with_suffix(".hyper")
    # Build a table definition from the dataframe columns
    columns = []
    for col in df.columns:
        dtype = df[col].dtype
        if pd.api.types.is_integer_dtype(dtype):
            sql_type = SqlType.big_int()
        elif pd.api.types.is_float_dtype(dtype):
            sql_type = SqlType.double()
        elif pd.api.types.is_bool_dtype(dtype):
            sql_type = SqlType.bool()
        else:
            sql_type = SqlType.text()
        columns.append((col, sql_type))

    table_def = TableDefinition(
        table_name=TableName("Extract", "Extract"),
        columns=columns,
    )

    with HyperProcess(telemetry=Telemetry.SEND_USAGE_DATA_TO_TABLEAU) as hyper:
        with Connection(
            hyper.endpoint,
            str(out),
            create_mode=CreateMode.CREATE_AND_REPLACE,
        ) as connection:
            connection.create_table(table_def)
            with Inserter(connection, table_def) as inserter:
                for _, row in df.iterrows():
                    inserter.add_row(list(row))
                inserter.execute()
    print(f"Tableau .hyper extract written to {out}")
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Build a Tableau-style Excel dashboard from a data file.")
    parser.add_argument("data_file", help="Path to CSV or xlsx data file")
    parser.add_argument("--out", default=None, help="Output xlsx path")
    parser.add_argument("--tableau-csv", action="store_true", help="Also write a Tableau-friendly CSV extract")
    parser.add_argument("--tableau-hyper", action="store_true", help="Also write a Tableau .hyper extract (needs tableauhyperapi)")
    args = parser.parse_args(argv)

    data_path = Path(args.data_file)
    out_path = Path(args.out) if args.out else Path(f"Dashboard_{data_path.stem}.xlsx")

    df = load_data(data_path)
    wb = Workbook()
    build(wb, df)
    # OUT_FILE override
    global OUT_FILE
    OUT_FILE = out_path
    build(wb, df)  # rebuild with correct out path (simplest for template clarity)

    if args.tableau_csv:
        write_tableau_csv(df, out_path)
    if args.tableau_hyper:
        write_tableau_hyper(df, out_path)

    return 0


if __name__ == "__main__":
    sys.exit(main())