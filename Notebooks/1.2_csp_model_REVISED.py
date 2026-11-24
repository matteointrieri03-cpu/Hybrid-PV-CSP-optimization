"""CSP molten-salt tower resource case for the existing dispatch interface.

REQUIRES an audited input JSON exported from a valid SAM molten-salt tower case
via SAM -> Generate code -> PySAM JSON (the TcsmoltenSalt module JSON).
This reference case carries the many design parameters not in scenario_config.
The resulting receiver potential is an APPROXIMATION: see notes below.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd
import PySAM.TcsmoltenSalt as molten_salt

ROOT = Path(__file__).resolve().parent.parent
BASE_CSP_JSON = ROOT / "Inputs" / "csp_reference_tcsmolten_salt.json"
RESOURCE_TES_HOURS = 50.0  # Large reference store to reduce SAM curtailment
TES_ETA_CHARGE = 1.0        # Explicit temporary approximation, not a PySAM output
TES_ETA_DISCHARGE = 1.0     # Thermal standing loss is treated separately


def get_epw_file(weather_file):
    path = Path(weather_file)
    epw = path if path.suffix.lower() == ".epw" else path.with_suffix(".epw")
    if not epw.is_file():
        raise FileNotFoundError(f"Missing CSP weather EPW: {epw}")
    return epw


def run_csp_simulation(csp_cfg, heater_cfg, weather_file, mode="resource"):
    """Return approximate receiver thermal potential, plus design parameters."""
    if mode != "resource":
        raise ValueError("Only 'resource' mode is supported in this adapter.")
    if not BASE_CSP_JSON.is_file():
        raise FileNotFoundError(
            f"Missing SAM reference case: {BASE_CSP_JSON}. "
            "Export a TcsmoltenSalt PySAM JSON from SAM and place it there."
        )

    # 1. Scenario inputs (do not assume any additional scenario keys).
    capacity_mwe = float(csp_cfg["capacity_mwe"])
    solar_multiple = float(csp_cfg["solar_multiple"])
    tes_hours = float(csp_cfg["tes_hours"])
    heater_mwe = float(heater_cfg["power_mwe"])
    heater_eta = float(heater_cfg["efficiency"])
    if min(capacity_mwe, solar_multiple, tes_hours) <= 0:
        raise ValueError("CSP power, solar multiple and TES hours must be positive.")
    if heater_mwe < 0 or not (0 < heater_eta <= 1):
        raise ValueError("Invalid heater capacity/efficiency.")

    # 2. Recreate a COMPLETE physical CSP reference plant from SAM inputs.
    model = molten_salt.new()
    reference_inputs = json.loads(BASE_CSP_JSON.read_text())
    for key, value in reference_inputs.items():
        if key != "number_inputs":
            model.value(key, value)

    # 3. Override only the variables that define this design scenario.
    model.SolarResource.solar_resource_file = str(get_epw_file(weather_file))
    model.SystemDesign.P_ref = capacity_mwe  # SAM power-block gross reference MWe
    model.SystemDesign.solarm = solar_multiple
    model.SystemDesign.tshours = RESOURCE_TES_HOURS

    # 4. Execute CSP plant; check whether the changed size/SM actually
    #    rebuilds/reoptimizes the solar field in the SAM reference configuration.
    model.execute()

    # 5. Export the STEADY-STATE receiver-to-HTF heat estimate.
    #    This is not guaranteed to be an unconstrained solar-field potential.
    receiver = np.asarray(model.Outputs.Q_thermal_ss, dtype=float)
    if len(receiver) != 8760 or not np.isfinite(receiver).all():
        raise ValueError("CSP receiver output must contain 8,760 finite hours.")
    if np.min(receiver) < -1e-6:
        raise ValueError("Receiver thermal output is negative; inspect the SAM run.")

    # 6. Power-block and TES sizing (MWt, MWht).
    gross_eta = float(model.SystemDesign.design_eff)
    if not 0 < gross_eta <= 1:
        raise ValueError("Invalid CSP cycle design efficiency.")
    q_pb_mwt = capacity_mwe / gross_eta
    tes_capacity_mwht = tes_hours * q_pb_mwt

    # 7. Thermal-loss coefficient: approximate from the SAM reference TES.
    ref_tes_mwht = float(model.Outputs.Q_tes_des)
    ref_loss_mwt = float(model.Outputs.q_dot_loss_tes_des)
    if ref_tes_mwht <= 0 or ref_loss_mwt < 0:
        raise ValueError("Invalid TES loss reference in CSP run.")
    loss_fraction_per_hour = ref_loss_mwt / ref_tes_mwht

    # 8. Parameters used by dispatch and financial calculations.
    parameters = {
        "csp_capacity_mwe": capacity_mwe,   # NOTE: currently GROSS design rating
        "csp_gross_capacity_mwe": capacity_mwe,
        "csp_cycle_design_mwt": q_pb_mwt,
        "cycle_efficiency_gross": gross_eta,
        "solar_multiple": solar_multiple,
        "tes_capacity_mwht": tes_capacity_mwht,
        "tes_charge_max_mwt": solar_multiple * q_pb_mwt + heater_mwe * heater_eta,
        "tes_discharge_max_mwt": q_pb_mwt,
        "tes_charge_efficiency": TES_ETA_CHARGE,
        "tes_discharge_efficiency": TES_ETA_DISCHARGE,
        "tes_initial_soc_mwht": 0.5 * tes_capacity_mwht,
        "tes_design_thermal_loss_mwt": loss_fraction_per_hour * tes_capacity_mwht,
        "solar_field_aperture_m2": float(model.Outputs.A_sf),
        "receiver_design_mwt": float(model.Outputs.q_dot_rec_des),
        "tower_height_m": float(model.TowerAndReceiver.h_tower),
    }

    hourly = pd.DataFrame({
        "t": np.arange(8760, dtype=int),
        "local_hour": np.arange(8760, dtype=int) % 24,
        "receiver_thermal_estimate_mwt": np.maximum(receiver, 0.0),
    })
    return {"hourly": hourly, "parameters": parameters}
