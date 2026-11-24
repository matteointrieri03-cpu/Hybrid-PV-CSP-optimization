# INPUTS: Design parameter ranges, weather, financial assumptions. We need also to import the functions from the different models
# OUPUTS: Automated results for multiple configurations


# it will generate combinations of design parameters, PV, CSP, TES, BESS, electrical heater PV --> TES, tracking, solar multiple, dc-ac ratio etc.

# it will run pv_model.py and csp_model.py for each configuration and store the outputs in a dataframe

# it will run dispatch_model.py for each configuration and store the outputs in a dataframe

# it will run financial_model.py for each configuration and store the outputs in a dataframe, to calculate minimum viable X

# it will generate plots and tables to visualize the results of the optimization

# code example/template:

# this code is generating 80 scenario configurations from parameter ranges. 
# 80 scenario configurations were selected from suggestions made by AI because otherwise testing all the combinations of parameters ranges what have led to a too high number of simulations
# Then for each scenario is running PV simulation and CSP simulation from the PySAM
# it runs then the dispatch optimization
# Finally it does financial evaluation using the model
# it compares scenarios and identify pareto-optimal solutions


import importlib.util
from functools import lru_cache
import sys
import json
import time
from pathlib import Path
import pandas as pd

# Project paths and tender requirement
ROOT = Path(__file__).resolve().parent.parent # __file__ is the location of this file so 3_scenario_runner.py
NOTEBOOKS = ROOT / "Notebooks"
INPUTS = ROOT / "Inputs"
OUTPUTS = ROOT / "Outputs"
CONSTRAINTS_FILE = INPUTS / "MJ2500_Tender_Constraints_Config.xlsx"
COST_FILE = INPUTS / "CAPEX OPEX model CSP-PV MJ2500.xlsx"
WEATHER_FILE = INPUTS / "tmy_29.000_-111.150_2005_2023.csv"
MIN_CSP_SHARE = 0.25   # CSP / PV_AC 
# Net grid export <= 50 MWe is handled by DispatchModel

# Reference design; each sensitivity test changes only one input.

BASE = dict(pv=40, csp=25, ratio=1.2, tracking="single_axis",
            sm=2.0, tes=8, bess=0, duration=0, heater=0)

# Eight PV/CSP archetypes, each tested with four BESS/heater choices.
# Columns: name, PV MWdc, CSP MWe, DC/AC, tracking, solar multiple, TES h.

PLANTS = [
    ("small_low_cost", 20, 10, 1.2, "fixed", 1.0, 4),
    ("pv_dominant", 60, 20, 1.2, "single_axis", 1.5, 8),
    ("high_pv_dc_ac", 80, 25, 1.4, "single_axis", 1.5, 8),
    ("csp_dominant", 30, 40, 1.1, "fixed", 2.5, 12),
    ("balanced_mid_size", 50, 30, 1.2, "single_axis", 2.0, 8),
    ("thermal_flexibility", 40, 30, 1.3, "two_axis", 2.5, 16),
    ("large_hybrid", 70, 35, 1.3, "single_axis", 2.0, 12),
    ("low_dc_ac_two_axis", 40, 20, 1.0, "two_axis", 1.5, 4),
]

# 14 deliberately varied designs to explore different regions of design space without only changing 1 variable at a time
# Columns: PV, CSP, ratio, tracking, SM, TES h, BESS MWh, BESS h, heater MW.

EXPLORATION = [
    (70, 45, 1.4, "two_axis", 1.0, 16, 40, 2, 10),
    (20, 15, 1.1, "two_axis", 2.0, 4, 10, 2, 10),
    (80, 45, 1.0, "fixed", 2.5, 8, 10, 2, 10),
    (50, 15, 1.4, "fixed", 1.5, 16, 10, 4, 10),
    (60, 35, 1.0, "fixed", 1.0, 12, 40, 2, 0),
    (20, 45, 1.0, "single_axis", 1.5, 12, 40, 4, 10),
    (50, 40, 1.0, "single_axis", 1.0, 16, 10, 2, 5),
    (50, 35, 1.3, "single_axis", 2.5, 4, 40, 2, 10),
    (60, 25, 1.3, "two_axis", 1.0, 12, 10, 4, 10),
    (50, 15, 1.4, "fixed", 1.0, 4, 40, 2, 5),
    (80, 45, 1.1, "two_axis", 2.5, 12, 40, 2, 5),
    (20, 10, 1.1, "fixed", 2.5, 16, 10, 2, 5),
    (30, 15, 1.1, "two_axis", 2.5, 16, 40, 4, 10),
    (70, 40, 1.0, "fixed", 1.5, 4, 40, 2, 10),
]

# Function to make the 80 unique configurations: 34 sensitivities + 32 pairs + 14 varied

def generate_scenarios():

    designs = [] # list where we store the configurations
    seen = set() # set to prevent duplicates

    def add(group, family, variant, **changes):
        d = {**BASE, **changes}   # Copy BASE and replace specified parameters.
        if d["bess"] == 0:
            d["duration"] = 0     # No duplicate 0-MWh battery durations.
        pv_ac = d["pv"] / d["ratio"]
        share = d["csp"] / pv_ac
        if share < MIN_CSP_SHARE - 1e-10: # we verify the rule of minimum CSP share
            raise ValueError(f"CSP share too low: {group}/{family}/{variant}")
        key = tuple(d.values())
        if key not in seen:
            seen.add(key)
            designs.append((d, group, family, variant))

    # first scenarios subset: Change one variable at a time (34 distinct configurations). this is to understand how each
    # individual parameter affects the results

    add("sensitivity", "baseline", "reference")
    for x in [20, 30, 40, 50, 60, 70, 80]:
        add("sensitivity", "PV_capacity_at_CSP25", str(x), pv=x)
    for x in [10, 15, 20, 25, 30, 35, 40, 45]:
        add("sensitivity", "CSP_capacity_at_PV30", str(x), pv=30, csp=x)
    for x in [1.0, 1.1, 1.2, 1.3, 1.4]:
        add("sensitivity", "DC_AC_ratio", str(x), ratio=x)
    for x in ["fixed", "single_axis", "two_axis"]:
        add("sensitivity", "PV_tracking", x, tracking=x)
    for x in [1.0, 1.5, 2.0, 2.5]:
        add("sensitivity", "solar_multiple", str(x), sm=x)
    for x in [4, 8, 12, 16]:
        add("sensitivity", "TES_duration", str(x), tes=x)
    for energy in [0, 10, 20, 40]:
        for hours in ([0] if energy == 0 else [2, 4]):
            add("sensitivity", "BESS_capacity_duration", f"{energy}MWh_{hours}h",
                bess=energy, duration=hours)
    for x in [0, 5, 10]:
        add("sensitivity", "heater_power", str(x), heater=x)

    # Same plant, four technology choices (32 configurations). here we compare BESS, heater and their combination across eight plants

    choices = [("none", 0, 0), ("bess_only", 20, 0),
               ("heater_only", 0, 5), ("bess_and_heater", 20, 5)]
    for name, pv, csp, ratio, tracking, sm, tes in PLANTS:
        for variant, bess, heater in choices:
            add("technology_pairs", name, variant, pv=pv, csp=csp,
                ratio=ratio, tracking=tracking, sm=sm, tes=tes,
                bess=bess, duration=4 if bess else 0, heater=heater)

    # Diverse combinations to broaden the Pareto search: the 14 varied scenarios

    for i, (pv, csp, ratio, tracking, sm, tes, bess, duration, heater) in enumerate(EXPLORATION, 1):
        add("exploration", "diverse_designs", f"E{i:02d}", pv=pv, csp=csp,
            ratio=ratio, tracking=tracking, sm=sm, tes=tes,
            bess=bess, duration=duration, heater=heater)

    assert len(designs) == 80, f"Expected 80 designs, found {len(designs)}"
    scenarios = []
    for number, (d, group, family, variant) in enumerate(designs, 1):
        battery_power = d["bess"] / d["duration"] if d["bess"] else 0
        scenarios.append({
            "scenario_id": f"S{number:03d}",
            "study_group": group,
            "comparison_family": family,
            "variant": variant,
            "pv": {"capacity_mwdc": d["pv"], "dc_ac_ratio": d["ratio"],
                   "tracking_mode": d["tracking"]},
            "csp": {"capacity_mwe": d["csp"], "solar_multiple": d["sm"],
                    "tes_hours": d["tes"]},
            "bess": {"capacity_mwh": d["bess"], "power_mw": battery_power,
                     "c_rate": 1 / d["duration"] if d["bess"] else 0},
            "electric_heater": {"power_mwe": d["heater"], "efficiency": 0.95},
        })
    return scenarios

# function to transform list of configuration in panda dataframe

def scenario_manifest(scenarios):
    """A flat table so we can see the inputs for every scenario."""
    rows = []
    for s in scenarios:
        rows.append({
            "scenario_id": s["scenario_id"], "group": s["study_group"],
            "family": s["comparison_family"], "variant": s["variant"],
            "pv_mwdc": s["pv"]["capacity_mwdc"],
            "dc_ac_ratio": s["pv"]["dc_ac_ratio"],
            "tracking": s["pv"]["tracking_mode"],
            "csp_mwe": s["csp"]["capacity_mwe"],
            "solar_multiple": s["csp"]["solar_multiple"],
            "tes_hours": s["csp"]["tes_hours"],
            "bess_mwh": s["bess"]["capacity_mwh"],
            "bess_mw": s["bess"]["power_mw"],
            "heater_mwe": s["electric_heater"]["power_mwe"],
        })
    return pd.DataFrame(rows)


# Load numbered Python files, e.g. '1.1_pv_model.py'.

@lru_cache(maxsize=None)
def load_module(name, filename):
    path = NOTEBOOKS / filename
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module

# used for testing

def first_hours(output, n):
    """Limit output to first n hours for quick tests; preserve design parameters."""
    if n is None:
        return output
    hourly = output["hourly"].iloc[:n].copy().reset_index(drop=True)
    hourly["t"] = range(len(hourly))
    return {**output, "hourly": hourly}


# function to execute one scenario

def run_scenario(config, test_hours=None, finances=False, solver_name="gurobi"):

    # load PV,CSP, and dispatch modules

    pv_module = load_module("pv_model", "1.1_pv_model.py")
    csp_module = load_module("csp_model", "1.2_csp_model.py")
    dispatch_module = load_module("dispatch_model", "2.1_dispatch_model.py")

    ##### ADAPT THESE CALLS TO THE ACTUAL FUNCTION USED IN THE FILES PV MODEL AND CSP MODEL

    pv_output = pv_module.run_pv_simulation(config["pv"], WEATHER_FILE)
    csp_output = csp_module.run_csp_simulation(
        config["csp"], config["electric_heater"], WEATHER_FILE, mode="resource"
    )

    # limit hours for preliminary tests

    pv_output = first_hours(pv_output, test_hours)
    csp_output = first_hours(csp_output, test_hours)

    dispatch = dispatch_module.DispatchModel()
    dispatch.collect_inputs(CONSTRAINTS_FILE, pv_output, csp_output, config)
    dispatch.populate_parameters()
    dispatch.define_model()
    dispatch.run_model(solver_name=solver_name, tee=False)

    # extracting results

    hourly, soc, summary = dispatch.extract_results(
        bess_disabled=(
            config["bess"]["capacity_mwh"] == 0
            and config["bess"]["power_mw"] == 0
        )
    )

    financial = None
    if finances:
        ### ADAPT THIS CALL WITH THE FUNCTION ACTUALLY CODED IN THE FINANCIAL MODEL PYTHON FILE
        finance_module = load_module("financial_model", "2.2_financial_model.py")
        financial = finance_module.evaluate_finances(
            config, {"hourly": hourly, "soc": soc, "summary": summary},
            csp_output, COST_FILE, CONSTRAINTS_FILE
        )

    return {"hourly": hourly, "soc": soc, "summary": summary,
            "financial": financial}


# Function to repeat function to run one scenario for tge multiple configurations. Continue if one design fails.

def run_batch(scenarios, test_hours=48, finances=False,
              solver_name="gurobi", run_name="test"):
    
    folder = OUTPUTS / run_name # putting results in the folder outputs
    folder.mkdir(parents=True, exist_ok=True)
    rows = []

    # looping in each scenario

    for config in scenarios:
        sid = config["scenario_id"]
        start = time.perf_counter() # to record execution time
        row = scenario_manifest([config]).iloc[0].to_dict()
        try:
            print(f"Running {sid} ...")
            result = run_scenario(config, test_hours, finances, solver_name)
            case_folder = folder / sid
            case_folder.mkdir(exist_ok=True)
            result["hourly"].to_csv(case_folder / "dispatch_hourly.csv", index=False)
            result["soc"].to_csv(case_folder / "dispatch_soc.csv", index=False)
            (case_folder / "config.json").write_text(json.dumps(config, indent=2))

            row.update({k: v for k, v in result["summary"].items()
                        if isinstance(v, (int, float))})
            if isinstance(result["financial"], dict):
                row.update({f"financial_{k}": v
                            for k, v in result["financial"].items()
                            if isinstance(v, (int, float))})
            row["status"] = "optimal"
        except Exception as exc:
            row["status"] = "failed"
            row["error"] = str(exc)
            print(f"{sid} failed: {exc}")
        row["seconds"] = round(time.perf_counter() - start, 2)
        rows.append(row)
        pd.DataFrame(rows).to_csv(folder / "comparison.csv", index=False)
    return pd.DataFrame(rows)


# Building pareto front supposing the objective is to minimize the minimum feasible bidding price X
# and maximize the annual exported electricity
# so a scenario is better than another if it has an equal or lower bidding price and equal or higher electricity production


def pareto_front(comparison, minimize, maximize): # minimize is the name of the column to minimize (bidding price X) and maximize the name of the column to maximize (total export)
    df = comparison.loc[comparison["status"] == "optimal"].dropna(
        subset=[minimize, maximize] # comparison is a dataframe containing the results of all the simulations, we filter the results keeping the ones that found an optimal solutionand removing rows with missing values
    ).copy()
    is_dominated = [] # list to see whether each scenario is dominated (there is a better scenario following the logic explained while introducing the function)
    for _, a in df.iterrows():
        dominated = any(
            (b[minimize] <= a[minimize] and b[maximize] >= a[maximize])
            and (b[minimize] < a[minimize] or b[maximize] > a[maximize])
            for _, b in df.iterrows()
        )
        is_dominated.append(dominated)
    return df.loc[[not value for value in is_dominated]]


if __name__ == "__main__":
    
    # Safe default: create only the scenario list, do not start optimization.

    OUTPUTS.mkdir(parents=True, exist_ok=True)
    manifest = scenario_manifest(generate_scenarios())
    manifest.to_csv(OUTPUTS / "scenario_manifest_80.csv", index=False)
    print(f"Saved {len(manifest)} designs to Outputs/scenario_manifest_80.csv")

