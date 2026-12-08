#!/usr/bin/env python3
"""Restartable MJ2500 PV-CSP annual scenario runner (net-CSP version).

Place in Notebooks/3_run_net_92.py and run from project root:
  python -u Notebooks/3_run_net_92.py --mode test
  python -u Notebooks/3_run_net_92.py --mode full

Never deletes outputs. Full mode resumes finished, validated cases.
"""
import argparse
import importlib.util
import json
import sys
import time
import traceback
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
NOTEBOOKS = ROOT / "Notebooks"
OUTPUTS = ROOT / "Outputs"


def load_runner():
    p = NOTEBOOKS / "3.1_scenario_runner.py"
    spec = importlib.util.spec_from_file_location("scenario_runner_net", p)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def atomic_csv(df, dest, compression=None):
    tmp = dest.with_name(dest.name + ".tmp")
    df.to_csv(tmp, index=False, compression=compression)
    tmp.replace(dest)


def atomic_json(obj, dest):
    tmp = dest.with_name(dest.name + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, default=str), encoding="utf-8")
    tmp.replace(dest)


def valid_completed(folder):
    required = ("dispatch_hourly.csv.gz", "dispatch_soc.csv.gz", "config.json",
                "financial_summary.json", "capex_breakdown.csv", "opex_breakdown.csv",
                "annual_cashflows.csv")
    if not all((folder / p).is_file() and (folder / p).stat().st_size > 0
               for p in required):
        return False
    try:
        h = pd.read_csv(folder / "dispatch_hourly.csv.gz", usecols=["t"])
        soc = pd.read_csv(folder / "dispatch_soc.csv.gz", usecols=["t"])
        fin = json.loads((folder / "financial_summary.json").read_text())
        factor = float(fin["csp_parameters"]["csp_gross_to_net_factor"])
        return len(h) == 8760 and len(soc) == 8761 and 0 < factor <= 1
    except (OSError, ValueError, KeyError, TypeError):
        return False


def check_net_dispatch(result):
    p = result["csp_parameters"]
    if "csp_gross_to_net_factor" not in p:
        raise ValueError("CSP missing csp_gross_to_net_factor: inspect 1.2_csp_model.py")
    factor = float(p["csp_gross_to_net_factor"])
    eta = float(p["cycle_efficiency_gross"])
    if not (0 < factor <= 1 and 0 < eta <= 1):
        raise ValueError(f"Invalid factor/efficiency: factor={factor}, eta={eta}")
    h = result["hourly"]
    expected = h["cycle_thermal_input_mwt"].to_numpy(dtype=float) * eta * factor
    actual = h["csp_export"].to_numpy(dtype=float)
    maxerr = float(np.max(np.abs(actual - expected)))
    print(f"NET CHECK: factor={factor:.6f}, eta_gross={eta:.6f}, "
          f"maximum net-power mismatch={maxerr:.3g} MW", flush=True)
    if not np.all(np.isfinite(actual)) or maxerr > 1e-4:
        raise ValueError("Net CSP balance is inconsistent: dispatch may still use gross CSP")
    if h["grid_export"].max() > 50.0001:
        raise ValueError("Grid export exceeds 50 MW")
    if result["summary"]["evening_share"] < 0.30 - 1e-6:
        raise ValueError("Evening energy share below tender minimum")
    return factor


def save_case(case, result, folder, runner):
    folder.mkdir(parents=True, exist_ok=True)
    fin = result["financial"]
    if fin is None:
        raise ValueError("Financial analysis was not enabled")
    atomic_csv(result["hourly"], folder / "dispatch_hourly.csv.gz", "gzip")
    atomic_csv(result["soc"], folder / "dispatch_soc.csv.gz", "gzip")
    atomic_csv(fin["capex_breakdown"], folder / "capex_breakdown.csv")
    atomic_csv(fin["opex_breakdown"], folder / "opex_breakdown.csv")
    atomic_csv(fin["annual_cashflows"], folder / "annual_cashflows.csv")
    atomic_json(case, folder / "config.json")
    atomic_json({
        "numerical_kpis": {k: v for k, v in fin.items()
                          if isinstance(v, (int, float, np.integer, np.floating))},
        "assumptions": fin["assumptions"],
        "plant_sizes": fin["plant_sizes"],
        "pv_parameters": result["pv_parameters"],
        "csp_parameters": result["csp_parameters"],
    }, folder / "financial_summary.json")
    row = runner.scenario_manifest([case]).iloc[0].to_dict()
    row.update({k: v for k, v in result["summary"].items()
                if isinstance(v, (int, float, np.integer, np.floating))})
    row.update({"financial_" + k: v for k, v in fin.items()
                if isinstance(v, (int, float, np.integer, np.floating))})
    row["bidding_price_x"] = fin["bidding_price_x"]
    row["full_year_dispatch"] = True
    row["status"] = "optimal"
    return row


def load_saved_row(case, folder, runner):
    fin = json.loads((folder / "financial_summary.json").read_text())
    row = runner.scenario_manifest([case]).iloc[0].to_dict()
    row.update({"financial_" + k: v for k, v in fin["numerical_kpis"].items()})
    row["bidding_price_x"] = fin["numerical_kpis"]["bidding_price_x"]
    row["full_year_dispatch"] = True
    row["status"] = "optimal"
    return row


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("test", "full"), required=True)
    parser.add_argument("--run-name", default=None)
    args = parser.parse_args()

    runner = load_runner()
    all_scenarios = runner.generate_scenarios()
    if [s["scenario_id"] for s in all_scenarios] != [f"S{i:03d}" for i in range(1,93)]:
        raise ValueError("Expected exactly S001-S092 in order")
    cases = [all_scenarios[1]] if args.mode == "test" else all_scenarios
    run_name = args.run_name or ("net_test_S002" if args.mode == "test"
                                 else "net_annual_92_scenarios")
    base = OUTPUTS / run_name
    base.mkdir(parents=True, exist_ok=True)
    manifest_path = base / "scenario_manifest.csv"
    atomic_csv(runner.scenario_manifest(cases), manifest_path)
    comparison_path = base / "comparison.csv"
    rows = {}

    # Recover completed cases directly from individual folders even if a run was interrupted
    # before the master comparison CSV could be updated.
    for case in cases:
        sid = case["scenario_id"]
        folder = base / sid
        if valid_completed(folder):
            rows[sid] = load_saved_row(case, folder, runner)
    if rows:
        atomic_csv(pd.DataFrame([rows[c["scenario_id"]] for c in cases
                                 if c["scenario_id"] in rows]), comparison_path)

    for n, case in enumerate(cases, 1):
        sid = case["scenario_id"]
        if sid in rows:
            print(f"[{n}/{len(cases)}] SKIP {sid}: previous complete result", flush=True)
            continue
        start = time.monotonic()
        print(f"[{n}/{len(cases)}] START {sid}", flush=True)
        try:
            result = runner.run_scenario(case, test_hours=None,
                                         finances=True, solver_name="gurobi_direct")
            factor = check_net_dispatch(result)
            row = save_case(case, result, base / sid, runner)
            row["seconds"] = round(time.monotonic()-start, 2)
            row["net_factor"] = factor
            rows[sid] = row
            atomic_csv(pd.DataFrame([rows[c["scenario_id"]] for c in cases
                                     if c["scenario_id"] in rows]), comparison_path)
            print(f"[{n}/{len(cases)}] DONE {sid} "
                  f"X={row['bidding_price_x']:.3f} USD/MWh, "
                  f"factor={factor:.5f}, duration={row['seconds']}s", flush=True)
        except Exception as exc:
            print(f"[{n}/{len(cases)}] FAILED {sid}: {exc}", flush=True)
            traceback.print_exc()
            (base / f"FAILED_{sid}.txt").write_text(traceback.format_exc())
            raise SystemExit(1)
    print(f"SUCCESS: all {len(cases)} cases completed in {base}", flush=True)


if __name__ == "__main__":
    main()
