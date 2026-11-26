"""PV supply from the project EPW and a same-area comparison of JA Solar modules.

Run from the repository root with:
    python Notebooks/1.1_pv_model_REVISED.py

Edit COMPARISON_CONFIG to change the shared land area, layout or module prices.
"""
from csv import reader
from math import floor
from pathlib import Path

import numpy as np
import pandas as pd
import PySAM.Pvwattsv8 as pvwatts


ROOT = Path(__file__).resolve().parent.parent
WEATHER_FILE = ROOT / "Inputs" / "tmy_29.000_-111.150_2005_2023.epw"
HOURS = 8760
TRACKING_TYPES = {"fixed": 0, "single_axis": 3, "two_axis": 4}
MODULE_AREA_M2 = 1.960 * 0.991  # Both JA Solar modules use the same frame.

# JA Solar datasheets:
# Mono https://www.jasolar.com/uploadfile/2018/0807/20180807045422860.pdf
# Poly https://sisolar.mx/wp-content/uploads/2019/07/JSSPSOAB017_DocumentoTecnico.pdf
# Default prices are estimates from the project CAPEX workbook (CAPEX!F8:F9).
MODULES = {
    "mono": {
        "model": "JA Solar JAM72S01-375/PR",
        "power_wp": 375.0,
        "temperature_coefficient_pct_per_c": -0.38,
        "price_usd": 375.0 * 0.33,
    },
    "poly": {
        "model": "JA Solar JAP72S01-330/SC",
        "power_wp": 330.0,
        "temperature_coefficient_pct_per_c": -0.41,
        "price_usd": 330.0 * 0.28,
    },
}

# The draft estimates 2.2 ha/MWdc for single-axis tracking.
REFERENCE_CAPACITY_MWDC = 40.0
REFERENCE_LAND_M2 = REFERENCE_CAPACITY_MWDC * 2.2 * 10_000
REFERENCE_MODULE_AREA_M2 = REFERENCE_CAPACITY_MWDC * 1e6 / MODULES["mono"]["power_wp"] * MODULE_AREA_M2
COMPARISON_CONFIG = {
    "land_area_m2": REFERENCE_LAND_M2,
    "module_area_fraction": REFERENCE_MODULE_AREA_M2 / REFERENCE_LAND_M2,
    "tracking_mode": "single_axis",
    "dc_ac_ratio": 1.2,  # Sets the inverter rating from the mono case for both cases.
    "module_prices_usd": {},  # Optional USD/module overrides keyed by "mono" or "poly".
}


def get_epw_file(weather_file):
    """Resolve the EPW, including when the caller still passes its paired CSV."""
    path = Path(weather_file)
    epw = path if path.suffix.lower() == ".epw" else path.with_suffix(".epw")
    if not epw.is_file():
        raise FileNotFoundError(f"Missing EPW weather file: {epw}")
    return epw


def load_solar_resource(weather_file):
    """Read a complete EPW typical year in local time and keep every row in order."""
    epw = get_epw_file(weather_file)
    with epw.open(encoding="utf-8-sig", newline="") as stream:
        location = next(reader(stream))
    lat, lon, tz, elev = map(float, location[6:10])

    columns = {
        0: "year", 1: "month", 2: "day", 3: "hour",
        6: "tdry", 7: "tdew", 9: "pres",
        13: "gh", 14: "dn", 15: "df", 21: "wspd",
    }
    weather = pd.read_csv(epw, skiprows=8, header=None, usecols=list(columns))
    weather = weather.rename(columns=columns)
    calendar = pd.date_range("2001-01-01", periods=HOURS, freq="h")
    epw_dates = np.column_stack((calendar.month, calendar.day, calendar.hour + 1))
    if not np.array_equal(weather[["month", "day", "hour"]].to_numpy(), epw_dates):
        raise ValueError("Expected EPW hours 1–24 for every day of an ordered 8,760-hour year.")
    if not np.isfinite(weather.to_numpy()).all():
        raise ValueError("The EPW contains missing or non-finite weather values.")

    # EPW hour 1 describes 00:00–01:00. Use the midpoint for PV solar geometry.
    # Keep the measured values in their original rows and use the EPW time zone.
    weather["hour"] -= 1
    weather["minute"] = 30
    weather["pres"] /= 100  # EPW pressure in Pa to PySAM pressure in mbar.
    return {**weather.to_dict(orient="list"), "lat": lat, "lon": lon, "tz": tz, "elev": elev}


def run_pv_simulation(config, weather_file=WEATHER_FILE):
    """Return hourly available AC power in MW and design metrics for one module type.

    Set capacity_mwdc for the capacity-based scenario runner, or module_area_m2
    for sizing by available panel surface. Select module_technology (mono/poly)
    and optionally override module_price_usd (USD per panel).
    """
    technology = config.get("module_technology", "mono")
    tracking = config["tracking_mode"]
    if technology not in MODULES or tracking not in TRACKING_TYPES:
        raise ValueError(f"Unsupported PV module or tracking: {technology}, {tracking}")
    module = MODULES[technology]
    price_per_module = float(config.get("module_price_usd", module["price_usd"]))
    dc_ac_ratio = float(config["dc_ac_ratio"])
    if not np.isfinite([price_per_module, dc_ac_ratio]).all() or price_per_module < 0 or dc_ac_ratio <= 0:
        raise ValueError("Use a non-negative module price and a positive DC/AC ratio.")

    if "module_area_m2" in config:
        module_area = float(config["module_area_m2"])
        if not np.isfinite(module_area) or module_area < MODULE_AREA_M2:
            raise ValueError("The available module area must fit at least one panel.")
        module_count = floor(module_area / MODULE_AREA_M2)
        capacity_dc = module_count * module["power_wp"] / 1e6
    else:
        capacity_dc = float(config["capacity_mwdc"])
        if not np.isfinite(capacity_dc) or capacity_dc <= 0:
            raise ValueError("PV capacity must be finite and positive.")
        # Use an equivalent module count for scenarios specified by a DC rating.
        module_count = capacity_dc * 1e6 / module["power_wp"]
    capacity_ac = capacity_dc / dc_ac_ratio

    # PVWatts calculates tracker geometry, transmitted irradiance and cell temperature.
    resource = load_solar_resource(weather_file)
    model = pvwatts.default("PVWattsNone")
    model.SolarResource.solar_resource_data = resource
    design = model.SystemDesign
    design.system_capacity = capacity_dc * 1000  # MWdc to kWdc
    design.dc_ac_ratio = dc_ac_ratio
    design.array_type = TRACKING_TYPES[tracking]
    design.tilt = abs(resource["lat"]) if tracking == "fixed" else 0
    design.azimuth = 180
    model.execute()

    # Scale nameplate DC power by irradiance and the module's datasheet temperature coefficient.
    if tracking == "two_axis":
        irradiance = np.asarray(model.Outputs.poa)
    else:
        irradiance = np.asarray(model.Outputs.tpoa)
    cell_temperature = np.asarray(model.Outputs.tcell)
    gamma = module["temperature_coefficient_pct_per_c"] / 100
    dc_mw = capacity_dc * (irradiance / 1000) * (1 + gamma * (cell_temperature - 25))
    dc_mw *= 1 - design.losses / 100
    # Use the common PVWatts nominal inverter efficiency and clip at the AC rating.
    ac_mw = np.clip(dc_mw * (design.inv_eff / 100), 0, capacity_ac)
    if ac_mw.shape != (HOURS,) or not np.isfinite(ac_mw).all():
        raise ValueError("PV must produce 8,760 finite hourly values.")

    hourly = pd.DataFrame({
        "t": np.arange(HOURS),
        "local_hour": resource["hour"],
        "pv_available_mw": ac_mw,
    })
    parameters = {
        "module_technology": technology,
        "module_model": module["model"],
        "module_count": module_count,
        "module_area_m2": module_count * MODULE_AREA_M2,
        "pv_capacity_mwdc": capacity_dc,
        "pv_capacity_mwac": capacity_ac,
        "tracking_mode": tracking,
        "annual_ac_mwh": float(ac_mw.sum()),  # Each step is one hour.
        "module_price_usd": price_per_module,
        "module_price_usd_per_wp": price_per_module / module["power_wp"],
        "module_cost_usd": module_count * price_per_module,
    }
    return {"hourly": hourly, "parameters": parameters}


def compare_modules(config=None, weather_file=WEATHER_FILE):
    """Compare both technologies on the same land, layout and inverter rating."""
    config = {**COMPARISON_CONFIG, **(config or {})}
    land_m2 = float(config["land_area_m2"])
    coverage = float(config["module_area_fraction"])
    if not np.isfinite(land_m2) or land_m2 <= 0 or not 0 < coverage <= 1:
        raise ValueError("Use a positive PV land area and a module area fraction in (0, 1].")

    prices = config["module_prices_usd"]
    runs = {}
    for technology, module in MODULES.items():
        # All panels have the same area. Scale the DC/AC ratio to keep the inverter fixed.
        ratio = float(config["dc_ac_ratio"]) * (module["power_wp"] / MODULES["mono"]["power_wp"])
        runs[technology] = run_pv_simulation({
            "module_technology": technology,
            "module_area_m2": land_m2 * coverage,
            "tracking_mode": config["tracking_mode"],
            "dc_ac_ratio": ratio,
            "module_price_usd": prices.get(technology, module["price_usd"]),
        }, weather_file)

    hourly = runs["mono"]["hourly"][["t", "local_hour"]].copy()
    for technology, result in runs.items():
        hourly[f"pv_{technology}_ac_mw"] = result["hourly"]["pv_available_mw"]
    summary = pd.DataFrame([
        {"pv_land_area_m2": land_m2, **result["parameters"]} for result in runs.values()
    ])
    return {"hourly": hourly, "summary": summary}


if __name__ == "__main__":
    comparison = compare_modules()
    output_dir = ROOT / "Outputs" / "pv_module_comparison"
    output_dir.mkdir(parents=True, exist_ok=True)
    comparison["hourly"].to_csv(output_dir / "hourly.csv", index=False)
    comparison["summary"].to_csv(output_dir / "summary.csv", index=False)
    print(comparison["summary"].round(3).to_string(index=False))
    print(f"Saved hourly profiles and summary to {output_dir.relative_to(ROOT)}")
