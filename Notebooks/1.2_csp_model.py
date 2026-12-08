"""Molten-salt CSP model for the hybrid PV-CSP scenario runner.

Uses the EPW weather file and one SAM annual simulation. SolarPILOT designs
and simulates the heliostat field in the same run (field_model_type=0).

Public interface (unchanged):
    run_csp_simulation(csp_cfg, heater_cfg, weather_file, mode="resource")
    -> {"hourly": DataFrame, "parameters": dict}

Important: Q_thermal is heat actually delivered by SAM's receiver controller,
not necessarily the unconstrained solar-thermal resource. Check for curtailment
before using this profile in final dispatch and financial optimization.
"""

from pathlib import Path
import json

import numpy as np
import pandas as pd
import PySAM.TcsmoltenSalt as molten_salt


ROOT = Path(__file__).resolve().parent.parent
BASE_CSP_JSON = ROOT / "Inputs" / "csp_reference_tcsmolten_salt_v2.json"
HOURS = 8760
ACRE_TO_M2 = 4046.8564224
RESOURCE_TES_HOURS = 50.0   # Virtual TES used only by the SAM resource run
TES_ETA_CHARGE = 1.0        # Existing assumptions used by the Pyomo interface
TES_ETA_DISCHARGE = 1.0

# Power block design efficiency as a function of gross size (regression, see report)
PB_EFF_A = 0.163
PB_EFF_B = 0.195


def pb_design_efficiency(p_mwe):
    """eta_PB = 0.163 * P^0.195, with P the gross electric capacity in MWe."""
    return PB_EFF_A * float(p_mwe) ** PB_EFF_B


def _load_reference_model():
    """Load the SAM input JSON; reject unknown nonzero/unexpected settings."""
    if not BASE_CSP_JSON.is_file():
        raise FileNotFoundError(f"Missing reference CSP JSON: {BASE_CSP_JSON}")

    reference = json.loads(BASE_CSP_JSON.read_text(encoding="utf-8"))
    model = molten_salt.new()
    skipped = {}

    for name, value in reference.items():
        if name == "number_inputs":
            continue
        try:
            model.value(name, value)
        except AttributeError as exc:
            if "could not find attribute by that name" not in str(exc):
                raise
            skipped[name] = value

    allowed = {"is_hybrid", "is_control_target_elec"}
    if set(skipped) - allowed or any(float(v) != 0 for v in skipped.values()):
        raise ValueError(f"Unsupported non-default CSP JSON inputs: {skipped}")
    if skipped:
        print(f"CSP JSON: ignored {sorted(skipped)} (both zero)")
    return model


def _epw_path(weather_file):
    """The runner still supplies the PV CSV path; CSP uses its matching EPW."""
    path = Path(weather_file)
    epw = path if path.suffix.lower() == ".epw" else path.with_suffix(".epw")
    if not epw.is_file():
        raise FileNotFoundError(
            f"CSP requires an EPW file beside the PV CSV: {epw}"
        )
    return epw.resolve()


def _configure(model, csp_cfg, weather_file):
    """Apply the field design and the annual controls used in the successful test."""
    try:
        model.unassign("solar_resource_data")
    except (AttributeError, RuntimeError):
        pass
    epw = _epw_path(weather_file)
    model.SolarResource.solar_resource_file = str(epw)

    model.SystemDesign.P_ref = float(csp_cfg["capacity_mwe"])
    model.SystemDesign.solarm = float(csp_cfg["solar_multiple"])
    model.SystemDesign.design_eff = pb_design_efficiency(csp_cfg["capacity_mwe"])
    model.SystemDesign.tshours = RESOURCE_TES_HOURS

    # One-pass design + annual physical simulation; no optical-map import.
    model.HeliostatField.field_model_type = 0

    ctl = model.SystemControl
    ctl.sim_type = 1
    ctl.time_start = 0
    ctl.time_stop = HOURS * 3600
    ctl.time_steps_per_hour = 1
    ctl.is_dispatch = 0
    ctl.is_dispatch_targets = 0
    ctl.is_parallel_htr = 0  # PV-to-TES heater is controlled by Pyomo

    # Keep all periods physically available; economic scheduling is in Pyomo.
    ctl.f_turb_tou_periods = [1.0] * len(ctl.f_turb_tou_periods)
    ctl.weekday_schedule = [[1] * 24 for _ in range(12)]
    ctl.weekend_schedule = [[1] * 24 for _ in range(12)]
    return epw


def _positive_output(outputs, name):
    if name not in outputs:
        raise ValueError(f"Missing CSP design output: {name}")
    value = float(outputs[name])
    if not np.isfinite(value) or value <= 0:
        raise ValueError(f"Invalid CSP design output: {name}={value}")
    return value


def _parameters(model, outputs, csp_cfg, heater_cfg):
    """Preserve the original dispatch and finance metadata names."""
    capacity = float(csp_cfg["capacity_mwe"])
    solar_multiple = float(csp_cfg["solar_multiple"])
    tes_hours = float(csp_cfg["tes_hours"])
    heater_power = float(heater_cfg.get("power_mwe", 0.0))
    heater_eff = float(heater_cfg.get("efficiency", 0.95))

    gross_eff = float(model.SystemDesign.design_eff)
    if not (0 < gross_eff <= 1):
        raise ValueError(f"Invalid gross design efficiency: {gross_eff}")
    cycle_thermal = capacity / gross_eff
    tes_capacity = tes_hours * cycle_thermal

    sam_tes_capacity = _positive_output(outputs, "Q_tes_des")
    sam_tes_loss = float(outputs["q_dot_loss_tes_des"])
    if not np.isfinite(sam_tes_loss) or sam_tes_loss < 0:
        raise ValueError("Invalid SAM TES heat loss")

    return {
        # Pyomo dispatch parameters: names unchanged
        "csp_capacity_mwe": capacity,  # gross, not grid-net
        "csp_cycle_design_mwt": cycle_thermal,
        "cycle_efficiency_gross": gross_eff,
        # Net electrical correction derived from SAM
        "csp_gross_to_net_factor": outputs["csp_gross_to_net_factor"],
        "csp_net_efficiency_approx": (
            gross_eff * outputs["csp_gross_to_net_factor"]
        ),
        "gross_to_net_reference_hours": (
            outputs["gross_to_net_reference_hours"]
        ),
        "solar_multiple": solar_multiple,
        "tes_capacity_mwht": tes_capacity,
        "tes_charge_max_mwt": solar_multiple * cycle_thermal + heater_power * heater_eff,
        "tes_discharge_max_mwt": cycle_thermal,
        "tes_charge_efficiency": TES_ETA_CHARGE,
        "tes_discharge_efficiency": TES_ETA_DISCHARGE,
        "tes_initial_soc_mwht": 0.5 * tes_capacity,
        "tes_design_thermal_loss_mwt": sam_tes_loss / sam_tes_capacity * tes_capacity,
        # Financial model parameters: names unchanged
        "solar_field_aperture_m2": _positive_output(outputs, "A_sf"),
        "receiver_design_mwt": _positive_output(outputs, "q_dot_rec_des"),
        "tower_height_m": _positive_output(outputs, "h_tower_calc"),
        "csp_land_area_m2": _positive_output(outputs, "total_land_area") * ACRE_TO_M2,
        "csp_gross_capacity_mwe": capacity,
        # Useful metadata
        "heliostat_count": int(round(_positive_output(outputs, "N_hel_calc"))),
        "receiver_thermal_source": "Q_thermal",
        "receiver_profile_dispatch_independent": False,
    }


def run_csp_simulation(csp_cfg, heater_cfg, weather_file, mode="resource"):
    """Run one 8760-hour SAM simulation and return receiver heat plus design data."""
    if mode != "resource":
        raise ValueError("Only mode='resource' is supported")
    if any(float(csp_cfg[k]) <= 0 for k in
           ("capacity_mwe", "solar_multiple", "tes_hours")):
        raise ValueError("CSP capacity, solar multiple, and TES hours must be positive")
    heater_power = float(heater_cfg.get("power_mwe", 0.0))
    heater_eff = float(heater_cfg.get("efficiency", 0.95))
    if heater_power < 0 or not (0 < heater_eff <= 1):
        raise ValueError("Invalid heater power or efficiency")

    model = _load_reference_model()
    epw = _configure(model, csp_cfg, weather_file)
    print(f"CSP: annual SolarPILOT + SAM simulation using {epw.name}")
    model.execute()
    outputs = model.Outputs.export()


    # Design-point parasitic powers from SAM (MWe)
    design_outputs = [
        "W_dot_cycle_cooling_des",
        "W_dot_cycle_pump_des",
        "W_dot_rec_pump_des",
        "W_dot_bop_design",
        "W_dot_fixed",
        "W_dot_col_tracking_des",
    ]

    print("\nSAM design parasitic loads:")
    for name in design_outputs:
        print(f"{name}: {outputs.get(name, 'not available')}")

    # Hourly simulated electricity, MWe
    gross = np.asarray(outputs["P_cycle"], dtype=float)
    net = np.asarray(outputs["P_out_net"], dtype=float)

    # Diagnose gross-to-net relationship during substantial generation
    rated = float(csp_cfg["capacity_mwe"])
    mask = gross >= 0.5 * rated


    # Validate SAM electrical outputs
    if gross.shape != (HOURS,) or net.shape != (HOURS,):
        raise ValueError("Invalid SAM electrical output dimensions.")

    if not np.isfinite(gross).all() or not np.isfinite(net).all():
        raise ValueError("SAM electrical outputs contain invalid values.")

    if not np.any(mask):
        raise ValueError(
            "No hours above 50% rated gross output. "
            "Cannot calculate the gross-to-net factor."
        )

    # Gross-to-net factor weighted by actual gross generation
    gross_to_net = float(net[mask].sum() / gross[mask].sum())

    if not (0 < gross_to_net <= 1):
        raise ValueError(
            f"Invalid gross-to-net factor: {gross_to_net:.4f}"
        )

    # Save the factor for the dispatch model
    outputs["csp_gross_to_net_factor"] = gross_to_net
    outputs["gross_to_net_reference_hours"] = int(mask.sum())

    print(
        f"CSP gross-to-net factor: {gross_to_net:.4f} "
        f"({gross_to_net * 100:.2f}%)"
    )
    print(f"Reference operating hours: {int(mask.sum())}")
    print(
        f"Equivalent net cycle efficiency: "
        f"{float(model.SystemDesign.design_eff) * gross_to_net:.4f}"
    )


    if mask.any():
        factor = net[mask].sum() / gross[mask].sum()
        print(f"\nObserved gross-to-net factor: {factor:.4f}")
        print(f"Equivalent gross-to-net percentage: {factor*100:.2f}%")


    heat = np.asarray(outputs.get("Q_thermal", []), dtype=float)
    if (heat.shape != (HOURS,) or not np.isfinite(heat).all()
            or heat.min() < -1e-6 or heat.max() <= 0):
        raise ValueError("CSP produced no valid positive receiver heat (Q_thermal)")

    for name in ("beam", "eta_field", "is_field_tracking_final", "Q_thermal"):
        series = np.asarray(outputs.get(name, []), dtype=float)
        if series.shape == (HOURS,):
            print(f"  {name:25s}: {np.count_nonzero(series > 1e-6):4d} positive hours")

    hourly = pd.DataFrame({
        "t": np.arange(HOURS, dtype=int),
        "local_hour": np.arange(HOURS, dtype=int) % 24,
        "receiver_thermal_estimate_mwt": np.maximum(heat, 0.0),
    })
    return {
        "hourly": hourly,
        "parameters": _parameters(model, outputs, csp_cfg, heater_cfg),
    }
