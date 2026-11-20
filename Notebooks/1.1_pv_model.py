# INPUTS: Weather, PV capacity, ac-dc ratio, tracking, tilt, modules, inverter, and other parameters needed
# OUTPUTS: Hourly available PV AC power and PV design parameters

# strcuture of output: # return all this output with this names since I use them in the dispatch optimization

"""PV availability for the project PVGIS TMY CSV. Requires NREL-PySAM and pandas."""
from pathlib import Path

import numpy as np
import pandas as pd
import PySAM.Pvwattsv8 as pvwatts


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


def run_pv_simulation(config, weather_file):
    """Return available AC power before hybrid dispatch or grid curtailment."""
    capacity = float(config["capacity_mwdc"])
    ratio = float(config["dc_ac_ratio"])
    tracking = config["tracking_mode"]
    if min(capacity, ratio) <= 0 or not np.isfinite([capacity, ratio]).all():
        raise ValueError("PV capacity and DC/AC ratio must be finite and positive.")
    resource = load_solar_resource(weather_file)
    model = pvwatts.default("PVWattsNone")
    model.SolarResource.solar_resource_data = resource
    design = model.SystemDesign
    design.system_capacity = capacity * 1000  # MWdc to kWdc
    design.dc_ac_ratio = ratio
    design.array_type = {"fixed": 0, "single_axis": 3, "two_axis": 4}[tracking]
    design.tilt = abs(resource["lat"]) if tracking == "fixed" else 0
    design.azimuth = 180
    model.execute()
    # PVWatts ac is inverter output in watts. The dispatch model expects MW.
    available = np.asarray(model.Outputs.ac) / 1e6
    t = np.arange(len(available))
    hourly = pd.DataFrame(dict(t=t, local_hour=t % 24, pv_available_mw=available))
    return {"hourly": hourly, "parameters": {
        "pv_capacity_mwdc": capacity, "pv_capacity_mwac": capacity / ratio,
        "tracking_mode": tracking}}
