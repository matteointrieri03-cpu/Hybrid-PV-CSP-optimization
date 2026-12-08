# 4.1_economic_report.py  -  economic results for the report (Maria)
#
# Run it after the scenarios:   python Notebooks/4.1_economic_report.py
# It redoes the finances of all saved scenarios with the cost Excel in Inputs/ (no need to
# run SAM or the dispatch again) and saves in Outputs/report_economics/:
#   scenarios_X.csv         X of all scenarios (sorted)
#   financial_results.xlsx  CAPEX, OPEX, cash flows of the best scenario
#   sensitivity.xlsx        sensitivity of X
#   figures/                the 4 figures for the report (pdf + png)

import importlib.util
from pathlib import Path

ROOT = next(p for p in [Path.cwd(), *Path.cwd().parents, Path(__file__).resolve().parents[1]]
            if (p / "Inputs").is_dir() and (p / "Notebooks").is_dir())

spec = importlib.util.spec_from_file_location("financial_model", ROOT / "Notebooks" / "2.2_financial_model.py")
financial_model = importlib.util.module_from_spec(spec)
spec.loader.exec_module(financial_model)

# folders with the annual runs (if a scenario is in two folders the newest one is used)
RUN_FOLDERS = [ROOT / "Outputs" / "annual_92_scenarios",
               ROOT / "Outputs" / "annual_resume_S004_S092"]
SELECTED = None          # None = lowest X, or write e.g. "S047"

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
