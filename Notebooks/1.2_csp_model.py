# this code creates the model to run a csp simulation and return all the dispatch and design parameters
# needed for the other models
# Since it CSP design in SAM is complex and needs a lot of input parameters we use a model
# created in SAM, import it and use it to build the model here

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

# getting the weather file

# SAME function as in the original 1.1_pv_model.py

def load_solar_resource(weather_file):
    """Return one typical year in site standard time, starting at local midnight."""
    path = Path(weather_file)
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    header = next(i for i, line in enumerate(lines) if line.startswith("time(UTC),"))
    metadata = dict(line.split(": ", 1) for line in lines[:header] if ": " in line)
    end = lines.index("", header + 1)
    data = pd.read_csv(path, skiprows=header, nrows=end - header - 1)
    # Each TMY month can come from a different year. Use a common non-leap calendar.
    utc = pd.to_datetime("2001" + data["time(UTC)"].str[4:], format="%Y%m%d:%H%M")
    expected = pd.date_range("2001-01-01", periods=8760, freq="h")
    if not pd.DatetimeIndex(utc).equals(expected):
        raise ValueError("Expected a complete, ordered hourly PVGIS typical year.")

    timezone = -7  # Site standard time, as specified in the project EPW header.
    local = utc + pd.Timedelta(hours=timezone)
    data.index = local.dt.strftime("%m%d%H")
    data = data.sort_index()
    offset = float(metadata["Irradiance Time Offset (h)"])
    solar_time = expected + pd.Timedelta(hours=offset)
    resource = dict(lat=float(metadata["Latitude (decimal degrees)"]),
                    lon=float(metadata["Longitude (decimal degrees)"]),
                    elev=float(metadata["Elevation (m)"]), tz=timezone)
    for key in ("year", "month", "day", "hour", "minute"):
        resource[key] = getattr(solar_time, key).tolist()
    columns = {"gh": "G(h)", "dn": "Gb(n)", "df": "Gd(h)",
               "tdry": "T2m", "wspd": "WS10m"}
    for key, column in columns.items():
        if not np.isfinite(data[column]).all():
            raise ValueError(f"Missing or invalid weather value in {column}")
        resource[key] = data[column].tolist()
    return resource

# Return approximate receiver thermal potential and the design parameters

def run_csp_simulation(csp_cfg, heater_cfg, weather_file, mode="resource"):

    if mode != "resource":
        raise ValueError("Only 'resource' mode is supported in this adapter.")

    # checking if the base csp json file exists or not

    if not BASE_CSP_JSON.is_file():
        raise FileNotFoundError(
            f"Missing SAM reference case: {BASE_CSP_JSON}. "
            "Export a TcsmoltenSalt PySAM JSON from SAM and place it there."
        )

    # Scenario inputs

    capacity_mwe = float(csp_cfg["capacity_mwe"])
    solar_multiple = float(csp_cfg["solar_multiple"])
    tes_hours = float(csp_cfg["tes_hours"])
    heater_mwe = float(heater_cfg["power_mwe"])
    heater_eta = float(heater_cfg["efficiency"])
    if min(capacity_mwe, solar_multiple, tes_hours) <= 0:
        raise ValueError("CSP power, solar multiple and TES hours must be positive.")
    if heater_mwe < 0 or not (0 < heater_eta <= 1):
        raise ValueError("Invalid heater capacity/efficiency.")

    # Recreate the physical CSP reference plant from the json SAM input.

    model = molten_salt.new()
    reference_inputs = json.loads(BASE_CSP_JSON.read_text())

    # Store parameters that this PySAM version does not recognize
    skipped_parameters = []
    loaded_parameters = []

    for key, value in reference_inputs.items():

        # Metadata, not a physical model input
        if key == "number_inputs":
            continue

        try:
            model.value(key, value)
            loaded_parameters.append(key)

        except AttributeError as e:

            # Skip only attributes that PySAM does not recognize
            if "could not find attribute by that name" in str(e):
                skipped_parameters.append(key)
            else:
                raise

    # Print loading summary
    print("\n--- CSP JSON IMPORT SUMMARY ---")
    print(f"Parameters loaded: {len(loaded_parameters)}")
    print(f"Parameters not recognized: {len(skipped_parameters)}")

    if skipped_parameters:
        print("\nSkipped parameters:")
        for key in skipped_parameters:
            print(f"  - {key}")

    print("--------------------------------\n")


    # Override only the variables that define this design scenario

    # Use the same PVGIS CSV loader as the original PV model, not EPW.
    # Clear the resource-file input from the SAM JSON, if present.
    if "solar_resource_file" in model.SolarResource.export():
        model.unassign("solar_resource_file")
    model.SolarResource.solar_resource_data = load_solar_resource(weather_file)
    model.SystemDesign.P_ref = capacity_mwe  # SAM power-block gross reference MWe
    model.SystemDesign.solarm = solar_multiple
    model.SystemDesign.tshours = RESOURCE_TES_HOURS

    # Optimize the heliostat field and tower/receiver geometry
    model.HeliostatField.field_model_type = 0

    # Execute CSP plant; check whether the changed size/SM actually
    # rebuilds/reoptimizes the solar field in the SAM reference configuration.

    model.execute()

    # Extract the CSP design parameters from the PySAM simulation

    ACRE_TO_M2 = 4046.8564224

    # Total reflective area of the heliostat field (m2)
    solar_field_aperture_m2 = float(model.Outputs.A_sf)

    # Receiver thermal power at design conditions (MWt)
    receiver_design_mwt = float(model.Outputs.q_dot_rec_des)

    # Optimized tower height (m)
    tower_height_m = float(model.Outputs.h_tower_calc)

    # Total CSP plant land area (acres converted to m2)
    csp_land_area_m2 = (
        float(model.Outputs.total_land_area) * ACRE_TO_M2
    )

    # Gross electrical capacity (MWe), from scenario configuration
    csp_gross_capacity_mwe = float(model.SystemDesign.P_ref)

    # Validate design results before sending them to finance
    design_values = {
        "solar_field_aperture_m2": solar_field_aperture_m2,
        "receiver_design_mwt": receiver_design_mwt,
        "tower_height_m": tower_height_m,
        "csp_land_area_m2": csp_land_area_m2,
        "csp_gross_capacity_mwe": csp_gross_capacity_mwe,
    }

    for name, value in design_values.items():
        if not np.isfinite(value) or value <= 0:
            raise ValueError(f"Invalid CSP design output: {name} = {value}")

    # Export the STEADY-STATE receiver-to-HTF heat estimate.

    
    # Export the receiver thermal power for the dispatch model.

    # Get all outputs actually assigned by the SAM simulation
    outputs = model.Outputs.export()


    # -------- CSP DIAGNOSTIC CHECK --------

    print("\n========== CSP DIAGNOSTICS ==========")

    # 1. Check whether the weather contains solar radiation
    resource = load_solar_resource(weather_file)
    dni = np.asarray(resource["dn"], dtype=float)

    print("\n1. WEATHER DATA")
    print(f"Maximum DNI: {dni.max():.2f} W/m2")
    print(f"Hours with DNI > 100 W/m2: {np.sum(dni > 100)}")

    # 2. Check the physical field design
    print("\n2. SOLAR FIELD DESIGN")
    print(f"Field aperture: {float(model.Outputs.A_sf):,.2f} m2")
    print(f"Receiver design power: {float(model.Outputs.q_dot_rec_des):,.2f} MWt")

    if "N_hel_calc" in outputs:
        print(f"Number of heliostats: {float(outputs['N_hel_calc']):,.0f}")

    # 3. Check all important hourly thermal outputs
    print("\n3. HOURLY THERMAL OUTPUTS")

    variables_to_check = [
        "q_sf_inc",
        "q_dot_rec_inc",
        "q_dot_est_cr_on",
        "Q_thermal",
        "Q_thermal_ss",
        "q_thermal_loss",
        "q_piping_losses",
        "rec_op_mode_final",
        "P_cycle",
        "P_out_net"
    ]

    for name in variables_to_check:

        if name not in outputs:
            print(f"{name:25s}: NOT AVAILABLE")
            continue

        values = np.asarray(outputs[name], dtype=float)

        if values.ndim != 1 or values.size != 8760:
            print(f"{name:25s}: shape = {values.shape}")
            continue

        print(
            f"{name:25s}: "
            f"max = {np.nanmax(values):10.2f}, "
            f"positive hours = {np.sum(values > 1e-6):5d}"
        )

    # 4. Inspect relevant control inputs from the JSON
    print("\n4. REFERENCE JSON CONTROL SETTINGS")

    for key in [
        "is_dispatch_targets",
        "is_control_target_elec",
        "is_parallel_htr"
    ]:
        print(f"{key}: {reference_inputs.get(key, 'not specified')}")

    print("\n====================================")


    # Check the available receiver-related outputs
    candidate_outputs = [
        "Q_thermal_ss",
        "q_dot_est_cr_on",
        "Q_thermal",
        "q_dot_rec_inc"
    ]

    print("\n--- CSP RECEIVER OUTPUTS ---")

    for name in candidate_outputs:

        if name in outputs:
            values = np.asarray(outputs[name], dtype=float)

            print(
                f"{name}: available, "
                f"{values.size} values, "
                f"max = {np.max(values):.2f} MWt"
            )
        else:
            print(f"{name}: NOT AVAILABLE")

    # Use estimated receiver thermal power for the external dispatch
    source = "q_dot_est_cr_on"

    if source not in outputs:
        raise ValueError(
            "Estimated receiver thermal power is unavailable. "
            "Inspect the available SAM outputs before continuing."
        )

    receiver = np.asarray(outputs[source], dtype=float)

    # Validate the thermal series
    if receiver.shape != (8760,):
        raise ValueError(
            f"Expected 8760 receiver values, got {receiver.shape}"
        )

    if not np.isfinite(receiver).all():
        raise ValueError("Receiver output contains invalid values.")

    if receiver.min() < -1e-6:
        raise ValueError("Receiver thermal output contains negative values.")

    if receiver.max() <= 0:
        raise ValueError("Receiver thermal output is zero for the entire year.")

    receiver = np.maximum(receiver, 0.0)

    print(f"\nSelected receiver output: {source}")
    print(f"Maximum receiver power: {receiver.max():.2f} MWt")
    print(f"Annual receiver energy: {receiver.sum():,.2f} MWht")

    # Power-block and TES sizing (MWt, MWht).
    gross_eta = float(model.SystemDesign.design_eff)
    if not 0 < gross_eta <= 1:
        raise ValueError("Invalid CSP cycle design efficiency.")
    q_pb_mwt = capacity_mwe / gross_eta
    tes_capacity_mwht = tes_hours * q_pb_mwt

    # Thermal-loss coefficient: approximate from the SAM reference TES.
    ref_tes_mwht = float(model.Outputs.Q_tes_des)
    ref_loss_mwt = float(model.Outputs.q_dot_loss_tes_des)
    if ref_tes_mwht <= 0 or ref_loss_mwt < 0:
        raise ValueError("Invalid TES loss reference in CSP run.")
    loss_fraction_per_hour = ref_loss_mwt / ref_tes_mwht

    # Parameters used by dispatch and financial calculations.

    parameters = {

        # dispatch parameters

        "csp_capacity_mwe": capacity_mwe,
        "csp_cycle_design_mwt": q_pb_mwt,
        "cycle_efficiency_gross": gross_eta,
        "solar_multiple": solar_multiple,

        # TES
        "tes_capacity_mwht": tes_capacity_mwht,
        "tes_charge_max_mwt": (
            solar_multiple * q_pb_mwt
            + heater_mwe * heater_eta
        ),
        "tes_discharge_max_mwt": q_pb_mwt,
        "tes_charge_efficiency": TES_ETA_CHARGE,
        "tes_discharge_efficiency": TES_ETA_DISCHARGE,
        "tes_initial_soc_mwht": 0.5 * tes_capacity_mwht,
        "tes_design_thermal_loss_mwt": (
            loss_fraction_per_hour * tes_capacity_mwht
        ),

        # Parameters needed for financial model

        "solar_field_aperture_m2": solar_field_aperture_m2,
        "receiver_design_mwt": receiver_design_mwt,
        "tower_height_m": tower_height_m,
        "csp_land_area_m2": csp_land_area_m2,
        "csp_gross_capacity_mwe": csp_gross_capacity_mwe,
    }

    hourly = pd.DataFrame({
        "t": np.arange(8760, dtype=int),
        "local_hour": np.arange(8760, dtype=int) % 24,
        "receiver_thermal_estimate_mwt": np.maximum(receiver, 0.0),
    })
    return {"hourly": hourly, "parameters": parameters}
