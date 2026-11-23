# 1.2_csp_model.py  (file-based version)
#
# INPUTS : csp_cfg   {"capacity_mwe", "solar_multiple", "tes_hours"}   (scenario values, used to find the SAM run)
#          heater_cfg {"power_mwe", "efficiency"}
# OUTPUTS: {"hourly": DataFrame(t, local_hour, receiver_thermal_estimate_mwt),
#           "parameters": {...}}   -- same structure the dispatch model already expects.
#
# How it works
#   The solar field / receiver is simulated in the SAM desktop app ("resource" case, 50 h of storage so the
#   field is never curtailed). The hourly receiver thermal power is exported and converted with
#   sam_export_to_csp_output.py into
#       Inputs/csp_exports/hourly_<run>.csv
#       Inputs/csp_exports/params_<run>.json
#   This module only reads those files and adds the TES-dependent parameters, because the hourly receiver
#   heat does not depend on how many hours of storage the plant has.
#
# Run name convention:  CSP_P{MWe}n_SM{x}_{cooling}_res_{version}   e.g. CSP_P30n_SM1p5_dry_res_v1
# (scenario capacity is used for the name, the real net/gross values are stored in the params file)

import json
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
CSP_EXPORTS = ROOT / "Inputs" / "csp_exports"
COOLING = "dry"       # "dry", "wet" or "hyb": which cooling variant the scenarios use
VERSION = "v1"
HOURS = 8760

REQUIRED_PARAMS = [
    "csp_capacity_mwe", "csp_cycle_design_mwt", "cycle_efficiency_gross", "solar_multiple",
    "tes_charge_efficiency", "tes_discharge_efficiency", "tes_loss_fraction_per_hour",
]


def run_name(csp_mwe, sm, cooling=COOLING, version=VERSION):
    sm_txt = str(float(sm)).replace(".", "p")
    return f"CSP_P{int(round(csp_mwe))}n_SM{sm_txt}_{cooling}_res_{version}"


def load_field_run(csp_mwe, sm, cooling=COOLING, version=VERSION, folder=CSP_EXPORTS):
    name = run_name(csp_mwe, sm, cooling, version)
    hourly_path = Path(folder) / f"hourly_{name}.csv"
    params_path = Path(folder) / f"params_{name}.json"
    if not hourly_path.exists() or not params_path.exists():
        raise FileNotFoundError(
            f"No SAM export for this design. Expected:\n  {hourly_path}\n  {params_path}\n"
            f"Run the SAM resource case for CSP {csp_mwe} MWe, SM {sm}, '{cooling}' and convert it."
        )
    hourly = pd.read_csv(hourly_path)
    params = json.loads(params_path.read_text())
    missing = [k for k in REQUIRED_PARAMS if k not in params]
    if missing:
        raise ValueError(f"{params_path.name} is missing: {missing}")
    if len(hourly) != HOURS:
        raise ValueError(f"{hourly_path.name}: expected {HOURS} rows, found {len(hourly)}")
    if not (hourly["receiver_thermal_estimate_mwt"] >= 0).all():
        raise ValueError(f"{hourly_path.name}: negative receiver power")
    return hourly, params


def run_csp_simulation(csp_cfg, heater_cfg, weather_file=None, mode="resource"):
    """Same call the scenario runner already makes. weather_file is not used here
    (the SAM run already used the weather), it is kept so the signature does not change."""
    hourly, params = load_field_run(csp_cfg["capacity_mwe"], csp_cfg["solar_multiple"])
    tes_hours = float(csp_cfg["tes_hours"])

    q_pb = float(params["csp_cycle_design_mwt"])
    capacity = tes_hours * q_pb
    heater_thermal = float(heater_cfg.get("power_mwe", 0.0)) * float(heater_cfg.get("efficiency", 0.0))

    out = {k: v for k, v in params.items() if k not in ("notes", "tes_loss_fraction_per_hour")}
    out.update(
        solar_multiple=float(params["solar_multiple"]),
        tes_capacity_mwht=capacity,
        tes_discharge_max_mwt=q_pb,
        tes_charge_max_mwt=float(params["solar_multiple"]) * q_pb + heater_thermal,
        tes_initial_soc_mwht=0.5 * capacity,
        tes_design_thermal_loss_mwt=float(params["tes_loss_fraction_per_hour"]) * capacity,
    )
    return {"hourly": hourly[["t", "local_hour", "receiver_thermal_estimate_mwt"]].copy(),
            "parameters": out}
