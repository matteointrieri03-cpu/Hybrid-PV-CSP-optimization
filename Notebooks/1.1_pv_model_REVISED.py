"""PV performance model: compatible with 3.1_scenario_runner.py and DispatchModel."""
from pathlib import Path

import numpy as np
import pandas as pd
import PySAM.Pvwattsv8 as pvwatts


def get_epw_file(weather_file):
    """Use the matching EPW to keep PV and CSP on the same LOCAL time axis."""
    path = Path(weather_file)
    epw = path if path.suffix.lower() == ".epw" else path.with_suffix(".epw")
    if not epw.is_file():
        raise FileNotFoundError(f"Missing EPW weather file: {epw}")
    return epw


def run_pv_simulation(config, weather_file):
    """Return potential AC generation, before hybrid dispatch and grid curtailment."""
    # 1. Inputs set by generate_scenarios() in 3.1_scenario_runner.py.
    capacity_dc = float(config["capacity_mwdc"])  # MWdc
    dc_ac_ratio = float(config["dc_ac_ratio"])
    tracking = config["tracking_mode"]
    tracking_options = {"fixed": 0, "single_axis": 3, "two_axis": 4}

    if capacity_dc <= 0 or dc_ac_ratio <= 0:
        raise ValueError("PV capacity and DC/AC ratio must be positive.")
    if tracking not in tracking_options:
        raise ValueError(f"Invalid PV tracking mode: {tracking}")

    # 2. Create PVWatts model with its physical-performance defaults.
    pv = pvwatts.default("PVWattsNone")
    pv.SolarResource.solar_resource_file = str(get_epw_file(weather_file))

    # 3. Pass the scenario design variables to PVWatts.
    pv.SystemDesign.system_capacity = capacity_dc * 1000  # MWdc -> kWdc
    pv.SystemDesign.dc_ac_ratio = dc_ac_ratio
    pv.SystemDesign.array_type = tracking_options[tracking]
    if tracking == "fixed":
        pv.SystemDesign.tilt = 29.0  # degrees; simple site-latitude assumption
        pv.SystemDesign.azimuth = 180  # degrees; south-facing
    elif tracking == "single_axis":
        pv.SystemDesign.tilt = 0  # horizontal N-S tracking axis
        pv.SystemDesign.azimuth = 180
    # For two-axis tracking, PVWatts determines orientation automatically.

    # 4. Simulate the PV plant for the weather year.
    pv.execute()
    available_mw = np.asarray(pv.Outputs.ac, dtype=float) / 1e6  # W -> MW
    if len(available_mw) != 8760 or not np.isfinite(available_mw).all():
        raise ValueError("PV output must have 8,760 finite hourly values.")
    if np.min(available_mw) < -1e-6:
        raise ValueError("PV output has negative power; inspect the weather/model.")

    # 5. Return EXACT names expected by DispatchModel.
    hourly = pd.DataFrame({
        "t": np.arange(8760, dtype=int),
        "local_hour": np.arange(8760, dtype=int) % 24,
        "pv_available_mw": np.maximum(available_mw, 0.0),
    })
    parameters = {
        "pv_capacity_mwdc": capacity_dc,
        "pv_capacity_mwac": capacity_dc / dc_ac_ratio,
        "tracking_mode": tracking,
    }
    return {"hourly": hourly, "parameters": parameters}
