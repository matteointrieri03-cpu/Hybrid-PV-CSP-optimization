"""Final economic results for the report (Section 6).

"""
import importlib.util
from pathlib import Path

ROOT = next(p for p in [Path.cwd(), *Path.cwd().parents, Path(__file__).resolve().parents[1]]
            if (p / "Inputs").is_dir() and (p / "Notebooks").is_dir())

spec = importlib.util.spec_from_file_location("financial_model", ROOT / "Notebooks" / "2.2_financial_model.py")
financial_model = importlib.util.module_from_spec(spec)
spec.loader.exec_module(financial_model)

# Folders with the saved annual runs (a scenario found in both: the last folder wins)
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
