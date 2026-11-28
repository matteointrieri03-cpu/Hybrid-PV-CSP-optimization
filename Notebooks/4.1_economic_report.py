"""Final economic results for the report (Section 6).

Run from the project folder (or from Notebooks/) after the scenarios have been simulated:

    python Notebooks/4_economic_report.py

It recalculates the finances of every saved scenario with the current cost workbook in Inputs/
(no new SAM or dispatch run is needed) and writes to Outputs/report_economics/:
    scenarios_X.csv          minimum base price X and KPIs of all scenarios, sorted by X
    financial_results.xlsx   CAPEX, OPEX, cash flows and plant sizes of the selected design
    sensitivity.xlsx         sensitivity of X to the economic inputs
    figures/                 capex_breakdown, annual_cash_flow, sensitivity_tornado and
                             scenarios_pareto (.pdf for Overleaf, .png to look at)
"""
import importlib.util
from pathlib import Path

ROOT = next(p for p in [Path.cwd(), *Path.cwd().parents, Path(__file__).resolve().parents[1]]
            if (p / "Inputs").is_dir() and (p / "Notebooks").is_dir())

spec = importlib.util.spec_from_file_location("financial_model", ROOT / "Notebooks" / "2.2_financial_model.py")
financial_model = importlib.util.module_from_spec(spec)
spec.loader.exec_module(financial_model)

# Folders with the saved annual runs. If a scenario is in more than one folder, its most
# recent run is used, so old runs can stay in Outputs/.
RUN_FOLDERS = [ROOT / "Outputs" / "annual_92_scenarios",
               ROOT / "Outputs" / "annual_remaining_S032_S092"]
SELECTED = None          # None = the scenario with the lowest X, or e.g. "S047"

fin, sens, table = financial_model.report_outputs(
    [f for f in RUN_FOLDERS if f.is_dir()],
    ROOT / "Inputs" / "CAPEX OPEX model CSP-PV MJ2500.xlsx",
    ROOT / "Inputs" / "MJ2500_Tender_Constraints_Config.xlsx",
    out_dir=ROOT / "Outputs" / "report_economics",
    selected=SELECTED,
)

print("\nFive lowest bids:")
print(table[["scenario_id", "financial_minimum_X_usd_mwh", "financial_total_export_mwh",
             "financial_total_capex_usd"]].head().round(2).to_string(index=False))
print("\nSensitivity of the selected design:")
print(sens[["case", "X_usd_mwh", "min_dscr"]].round(2).to_string(index=False))
