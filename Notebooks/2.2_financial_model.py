# 2.2_financial_model.py
#
# INPUTS : scenario config, hourly dispatch results, CSP design parameters,
#          course CAPEX/OPEX workbook ("CAPEX OPEX model CSP-PV MJ2500.xlsx"),
#          tender constraints workbook ("MJ2500_Tender_Constraints_Config.xlsx")
# OUTPUTS: CAPEX/OPEX breakdown, LCOE, lifetime equity cash flows, minimum base price X
#          that gives the 8 % target equity IRR (equity NPV = 0), KPIs for the bid table.
#
# How it works
#   1. Plant sizes are taken from the scenario + PySAM/SAM outputs (PV Wdc, power block kW,
#      TES MWh-th, receiver MW-th, BESS, heater ...).
#   2. CAPEX and OPEX are computed with EXACTLY the scaling equations of the course workbook:
#          cost = reference_cost * (size / reference_size) ^ coefficient
#      All reference costs, reference sizes, coefficients, contingency and indirect %, are READ
#      from the workbook, so the fixed course cells stay the single source of truth.
#      Only the cells the course says can be changed (technology choices, distances) are
#      set here (see SETTINGS below).
#   3. Revenue. The base price X is one constant for the whole lifetime. Each hour is paid
#          price_h = X * (alpha_h + 0.2 * firm_h)      alpha = 0.5 night / 1 day / 2 evening
#      so annual revenue = X * E_w, where E_w is the tariff-weighted exported energy (MWh):
#          E_w = sum_h ( grid_export_h * alpha_h + 0.2 * firm_bonus_power_h ) * dt
#   4. Cash flows follow the NPV formula of the "Project Development" lecture (slide 46/49),
#      but for the EQUITY holder, because the tender asks for an 8 % EQUITY IRR:
#          t = 0 .. n_con-1            : - equity share of CAPEX
#          t = n_con .. n_con+n_op-1   : X*E_w - OPEX - debt service
#      Debt = 80 % of CAPEX, 5 % interest, interest during construction capitalised,
#      repaid as a constant annuity. No taxes, no depreciation (tender rules).
#   5. Because revenue is linear in X, equity NPV(X) = 0 has a closed-form solution:
#          X = [ PV(equity CAPEX) + PV(OPEX + debt service + decommissioning) ] / PV(E_w)
#      All discounting at the 8 % target equity IRR. The IRR is then recomputed from the
#      cash flows as a check (it must come out as 8 %).

import json
import re
from pathlib import Path

import numpy as np
import pandas as pd
import openpyxl

HOURS_PER_YEAR = 8760

# ---------------------------------------------------------------------------------------------
# SETTINGS: the "changeable" choices. Everything else comes from the two Excel files.
# ---------------------------------------------------------------------------------------------

SETTINGS = {
    # CSP technology. The workbook notes say:
    #   tower  -> BOP reference 74.8 MUSD, solar field reference 125 MUSD
    #   trough -> BOP reference 90.2 MUSD, solar field reference 115 MUSD, receiver and tower = 0
    "csp_technology": "tower",

    # PV module technology (workbook note, USD/Wdc): poly 0.28, mono 0.33, thin_film 0.30
    "pv_module_tech": "mono",

    # PV tracking: extra rack cost (USD/Wdc) and fixed O&M (% of PV direct CAPEX).
    # fixed and single_axis come from the workbook (row 44 and OPEX G5/G6).
    # two_axis is NOT in the workbook -> our assumption (lecture: +50 % cost vs fixed).
    "two_axis_tracking_usd_per_wdc": 0.35,
    "two_axis_opex_pct_of_pv_capex": 2.5,

    # Construction: share of CAPEX spent in each construction year (must sum to 1)
    "capex_split": None,            # None -> equal split over the construction years

    # Debt repayment period in years after COD. None -> whole operating lifetime.
    # NOT given in the tender -> to confirm with the supervisor.
    "debt_tenor_years": None,

    # Annual insurance as a fraction of CAPEX, only used in the LCOE annualisation factor
    "insurance_fraction": 0.0,

    # PV degradation per year applied to the PV part of the revenue (0 = not modelled)
    "pv_degradation_per_year": 0.0,

    # Fallback size estimates, only used when the CSP params file does not give the value.
    # Ask the CSP team to add the SAM values to params_<run>.json instead (see README in reply).
    "aperture_m2_per_mwt_receiver": 1900.0,   # SAM default tower: ~1.27 Mm2 for ~670 MWt
    "tower_height_ref_m": 193.0,               # SAM default tower height ...
    "tower_height_ref_aperture_m2": 1.27e6,    # ... for this heliostat area, h ~ sqrt(area)
    "csp_land_per_aperture": 5.0,              # site report: heliostat field ~5 x mirror area
    # Same values as PV_LAND_M2_PER_MWDC in 3.1_scenario_runner.py (keep them equal, so mono and
    # poly scenario pairs get the same PV land). Change both files together if needed.
    "pv_land_m2_per_mwdc": {"fixed": 15000.0, "single_axis": 20000.0, "two_axis": 30000.0},

    # Use the same input for the road distance as the other distances. In the course file the
    # road scaling cell CAPEX!C59 is hard-coded to 2 km instead of linking to the input C18.
    "road_uses_input_distance": True,

    # Sensitivity analysis switches (base case = these defaults). Used by sensitivity_analysis().
    "capex_factor": 1.0,            # multiplies total CAPEX
    "opex_factor": 1.0,             # multiplies annual OPEX
    "energy_factor": 1.0,           # multiplies all exported energy (and so the revenue)
    "firm_bonus": True,             # False = the firm-power bonus is never earned
    "grid_km": None,                # overrides the grid distance of the workbook INPUTS sheet
    "target_equity_irr": None,      # overrides the 8 % target of the tender
}

MODULE_COST_USD_PER_WDC = {"poly": 0.28, "mono": 0.33, "thin_film": 0.30}
CSP_TECH_REFERENCES = {               # (BOP ref MUSD, solar field ref MUSD)
    "tower": (74.8, 125.0),
    "trough": (90.2, 115.0),
}


# ---------------------------------------------------------------------------------------------
# 1. Read the two Excel files
# ---------------------------------------------------------------------------------------------

def _check_label(ws, cell, expected):
    """Stop if the workbook layout changed, so we never read the wrong cell silently."""
    text = str(ws[cell].value or "").strip().lower()
    if expected.lower() not in text:
        raise ValueError(f"{ws.title}!{cell} should contain '{expected}', found '{ws[cell].value}'")


# CAPEX items: key -> (reference row, cost-model row, label to check)
CAPEX_ITEMS = {
    "csp_power_block":   (26, 50, "ST Installed Capacity"),
    "csp_bop":           (27, 51, "Balance of Plant"),
    "csp_solar_field":   (28, 53, "Solar Field Aperture"),
    "csp_tes":           (29, 52, "Thermal Energy Storage"),
    "csp_receiver":      (30, 54, "Receiver Power"),
    "csp_tower":         (31, 55, "Tower Height"),
    "csp_land":          (32, 56, "Land Area"),
    "electric_heater":   (33, 57, "Electric Heater"),
    "grid_connection":   (34, 58, "Grid Connection"),
    "road":              (35, 59, "Road"),
    "gas_pipeline":      (36, 60, "Gas Pipeline"),
    "water_pipeline":    (37, 61, "Water Pipeline"),
    "bess_power":        (38, 62, "Battery Pack Power"),
    "bess_capacity":     (39, 63, "Battery Pack Capacity"),
    "other":             (40, 64, "Other Component"),
    "pv_modules":        (41, 65, "PV Modules"),
    "pv_inverters":      (42, 66, "PV Inverters"),
    "pv_bos":            (43, 67, "PV BOS"),
    "pv_tracking":       (44, 68, "PV SA Tracking"),
    "pv_land":           (45, 69, "Land Area"),
}
# which plant size scales each CAPEX item
CAPEX_SCALING = {
    "csp_power_block": "pb_gross_kw", "csp_bop": "pb_gross_kw", "csp_solar_field": "aperture_m2",
    "csp_tes": "tes_mwht", "csp_receiver": "receiver_mwt", "csp_tower": "tower_height_m",
    "csp_land": "csp_land_m2", "electric_heater": "heater_kwth", "grid_connection": "grid_km",
    "road": "road_km", "gas_pipeline": "gas_km", "water_pipeline": "water_km",
    "bess_power": "bess_mw", "bess_capacity": "bess_mwh", "other": "other_size",
    "pv_modules": "pv_wdc", "pv_inverters": "pv_wdc", "pv_bos": "pv_wdc", "pv_tracking": "pv_wdc",
    "pv_land": "pv_land_m2",
}
PV_CAPEX_ITEMS = ["pv_modules", "pv_inverters", "pv_bos", "pv_tracking", "pv_land"]

# OPEX items: key -> (reference row, cost-model row, scaling size)
OPEX_ITEMS = {
    "csp_admin":            (27, 50, "pb_gross_kw"),
    "csp_operations_labor": (28, 51, "pb_gross_kw"),
    "csp_maintenance_labor": (29, 52, "pb_gross_kw"),
    "csp_sf_maintenance":   (30, 53, "aperture_m2"),
    "csp_subcontracted":    (33, 54, "csp_generation_gwh"),
    "csp_electricity":      (38, 55, "pb_gross_kw"),
    "csp_water":            (39, 56, "pb_gross_kw"),
    "csp_machinery":        (43, 57, "pb_gross_kw"),
    "csp_spare_parts":      (44, 58, "csp_generation_gwh"),
    "bess_fixed":           (34, 59, "bess_mw"),
    "bess_variable":        (35, 60, "bess_generation_gwh"),
    "other":                (42, 61, "other_size"),
}


_ARITHMETIC = re.compile(r"^=[0-9.+\-*/() ]+$")


class _Sheet:
    """Cell values of one sheet. If a formula has no saved result (file written by a tool that
    does not recalculate, e.g. openpyxl), simple arithmetic formulas such as '=0.209*1.45' or
    '=1/1000' are evaluated here, so the model never reads an empty reference value."""

    def __init__(self, values_ws, formulas_ws):
        self.v, self.f = values_ws, formulas_ws
        self.title = values_ws.title

    def __getitem__(self, cell):
        c = self.v[cell]
        if c.value is None:
            formula = self.f[cell].value
            if isinstance(formula, str) and _ARITHMETIC.match(formula):
                return _Value(eval(formula[1:], {"__builtins__": {}}, {}))
            if isinstance(formula, str) and formula.startswith("="):
                raise ValueError(f"{self.title}!{cell} has no saved value ({formula}). "
                                 "Open and save the workbook in Excel/LibreOffice to recalculate it.")
        return c


class _Value:
    def __init__(self, value):
        self.value = value


def read_cost_workbook(cost_file):
    """Read every reference value of the course CAPEX/OPEX workbook (values, not formulas)."""
    values = openpyxl.load_workbook(cost_file, data_only=True)
    formulas = openpyxl.load_workbook(cost_file)
    cap, opx, inp = (_Sheet(values[s], formulas[s]) for s in ("CAPEX", "OPEX", "INPUTS - SUMMARY"))

    capex = {}
    for key, (ref_row, model_row, label) in CAPEX_ITEMS.items():
        _check_label(cap, f"A{ref_row}", label)
        capex[key] = dict(ref_size=float(cap[f"C{ref_row}"].value),
                          ref_cost_musd=float(cap[f"D{ref_row}"].value),
                          coeff=float(cap[f"B{model_row}"].value))
    _check_label(cap, "A71", "Contingencies")
    _check_label(cap, "A74", "Developer")
    _check_label(cap, "A76", "Engineering")

    opex = {}
    for key, (ref_row, model_row, _) in OPEX_ITEMS.items():
        opex[key] = dict(ref_size=float(opx[f"C{ref_row}"].value),
                         ref_cost_usd=float(opx[f"D{ref_row}"].value),
                         coeff=float(opx[f"B{model_row}"].value))
    _check_label(opx, "A62", "Fixed PV OPEX")

    _check_label(inp, "G7", "Lifetime")
    _check_label(inp, "A17", "Distance to Grid")
    return {
        "capex": capex,
        "opex": opex,
        "contingency": float(cap["C71"].value),
        "developer": float(cap["C74"].value),
        "financial": float(cap["C75"].value),
        "engineering": float(cap["C76"].value),
        "pv_opex_pct_fixed": float(opx["G5"].value),
        "pv_opex_pct_single_axis": float(opx["G6"].value),
        "lifetime_years": int(inp["I7"].value),
        "construction_years_wb": int(inp["I8"].value),
        "decommissioning_musd": float(inp["I9"].value or 0),
        "decommissioning_years": int(inp["I10"].value or 0),
        # site distances are typed in the workbook INPUTS sheet by the site team
        "site": {"grid_km": float(inp["C17"].value), "road_km": float(inp["C18"].value),
                 "gas_km": float(inp["C19"].value), "water_km": float(inp["C20"].value),
                 "other_size": float(inp["C21"].value or 0)},
        # raw INPUTS sheet sizes, used only to validate this script against the workbook
        "workbook_inputs": {
            "pb_gross_kw": inp["C4"].value, "aperture_m2": inp["C5"].value,
            "tes_mwht": inp["C6"].value, "receiver_mwt": inp["C7"].value,
            "tower_height_m": inp["C8"].value, "heater_kwth": inp["C9"].value,
            "csp_land_m2": inp["C10"].value, "pv_wdc": inp["C11"].value,
            "bess_mw": inp["C12"].value, "bess_mwh": inp["C13"].value,
            "bess_generation_gwh": inp["C14"].value, "pv_land_m2": inp["C15"].value,
            "csp_generation_gwh": inp["C16"].value,
        },
        # results saved in the file (None if it was never recalculated); only used for validation
        "workbook_results_musd": {"direct": inp.v["B24"].value, "indirect": inp.v["B25"].value,
                                  "total": inp.v["B26"].value, "opex": inp.v["K24"].value},
    }


def module_tech_from_config(pv_cfg):
    """Module technology of a scenario, if the scenario gives one (mono / poly / thin_film)."""
    for key in ("module_tech", "module_type", "module", "pv_module", "module_technology"):
        value = str(pv_cfg.get(key, "")).lower()
        if "poly" in value:
            return "poly"
        if "mono" in value:
            return "mono"
        if "thin" in value:
            return "thin_film"
    return None


def read_constraints(constraints_file):
    df = pd.read_excel(constraints_file, sheet_name="Constraints", header=4, usecols="A:B")
    df = df.dropna(subset=["parameter_key"])
    return dict(zip(df["parameter_key"], df["value"]))


# ---------------------------------------------------------------------------------------------
# 2. Plant sizes for the cost model
# ---------------------------------------------------------------------------------------------

def plant_sizes(config, dispatch, csp_output, site, settings=SETTINGS):
    """Translate the scenario + model outputs into the size parameters of the cost workbook."""
    notes = []
    p = csp_output["parameters"]
    hourly = dispatch["hourly"]
    scale = HOURS_PER_YEAR / len(hourly)          # annualise short test runs

    q_pb = float(p["csp_cycle_design_mwt"])
    pb_gross_mwe = float(p.get("csp_gross_capacity_mwe", q_pb * float(p["cycle_efficiency_gross"])))
    receiver_mwt = float(p.get("receiver_design_mwt", float(p["solar_multiple"]) * q_pb))

    if "solar_field_aperture_m2" in p:
        aperture = float(p["solar_field_aperture_m2"])
    else:
        aperture = settings["aperture_m2_per_mwt_receiver"] * receiver_mwt
        notes.append("Solar field aperture ESTIMATED from receiver power (add SAM value to params json).")

    tech = settings["csp_technology"]
    if tech == "trough":
        tower_h, receiver_for_cost = 0.0, 0.0       # workbook: set to 0 for parabolic trough
    else:
        receiver_for_cost = receiver_mwt
        if "tower_height_m" in p:
            tower_h = float(p["tower_height_m"])
        else:
            tower_h = settings["tower_height_ref_m"] * np.sqrt(
                aperture / settings["tower_height_ref_aperture_m2"])
            notes.append("Tower height ESTIMATED from aperture area (add SAM value to params json).")

    if "csp_land_area_m2" in p:
        csp_land = float(p["csp_land_area_m2"])
    else:
        csp_land = settings["csp_land_per_aperture"] * aperture
        notes.append("CSP land area ESTIMATED as 3.94 x aperture (add SAM value to params json).")

    tracking = config["pv"]["tracking_mode"]
    pv_mwdc = float(config["pv"]["capacity_mwdc"])
    pv_land = float(config["pv"].get("land_area_m2",
                                     settings["pv_land_m2_per_mwdc"][tracking] * pv_mwdc))

    heater = config.get("electric_heater", {})
    bess = config.get("bess", {})
    bess_mwh = float(bess.get("capacity_mwh", 0) or 0)
    bess_mw = float(bess.get("power_mw", 0) or 0)

    sizes = {
        "pb_gross_kw": pb_gross_mwe * 1000,
        "aperture_m2": aperture,
        "tes_mwht": float(p.get("tes_capacity_mwht", 0.0)),
        "receiver_mwt": receiver_for_cost,
        "tower_height_m": tower_h,
        "csp_land_m2": csp_land,
        "heater_kwth": float(heater.get("power_mwe", 0) or 0) * float(heater.get("efficiency", 0) or 0) * 1000,
        "pv_wdc": pv_mwdc * 1e6,
        "pv_land_m2": pv_land,
        "bess_mw": bess_mw,
        "bess_mwh": bess_mwh,
        "csp_generation_gwh": hourly["csp_export"].sum() * scale / 1000,
        "bess_generation_gwh": (hourly["bess_discharge"].sum() * scale / 1000
                                if "bess_discharge" in hourly else 0.0),
        **site,
    }
    return sizes, notes


# ---------------------------------------------------------------------------------------------
# 3. CAPEX and OPEX (same equations as the workbook)
# ---------------------------------------------------------------------------------------------

def _scaled(ref_cost, size, ref_size, coeff):
    if size <= 0:
        return 0.0
    return ref_cost * (size / ref_size) ** coeff


def compute_capex(sizes, wb, tracking, settings=SETTINGS, apply_technology=True):
    """Returns (DataFrame breakdown in USD, totals dict). Mirrors sheet CAPEX rows 50-78."""
    refs = {k: dict(v) for k, v in wb["capex"].items()}

    if apply_technology:
        bop_ref, sf_ref = CSP_TECH_REFERENCES[settings["csp_technology"]]
        refs["csp_bop"]["ref_cost_musd"] = bop_ref
        refs["csp_solar_field"]["ref_cost_musd"] = sf_ref
        refs["pv_modules"]["ref_cost_musd"] = (MODULE_COST_USD_PER_WDC[settings["pv_module_tech"]]
                                               * refs["pv_modules"]["ref_size"] / 1e6)
        track_usd_wdc = {"fixed": 0.0,
                         "single_axis": wb["capex"]["pv_tracking"]["ref_cost_musd"] * 1e6
                         / wb["capex"]["pv_tracking"]["ref_size"],
                         "two_axis": settings["two_axis_tracking_usd_per_wdc"]}[tracking]
        refs["pv_tracking"]["ref_cost_musd"] = track_usd_wdc * refs["pv_tracking"]["ref_size"] / 1e6

    rows = []
    for key, r in refs.items():
        size = sizes[CAPEX_SCALING[key]]
        if key == "road" and not settings["road_uses_input_distance"]:
            size = 2.0                                      # reproduce the workbook hard-coded cell
        cost = _scaled(r["ref_cost_musd"], size, r["ref_size"], r["coeff"]) * 1e6
        rows.append(dict(item=key, size=size, scaling=CAPEX_SCALING[key], coeff=r["coeff"],
                         cost_usd=cost))
    df = pd.DataFrame(rows)

    subtotal = df["cost_usd"].sum()
    contingency = wb["contingency"] * subtotal
    direct = subtotal + contingency
    developer = wb["developer"] * direct
    financial = wb["financial"] * direct
    engineering = wb["engineering"] * direct
    indirect = developer + financial + engineering
    extra = pd.DataFrame([
        dict(item="contingencies", cost_usd=contingency),
        dict(item="developer_costs", cost_usd=developer),
        dict(item="financial_costs", cost_usd=financial),
        dict(item="engineering_costs", cost_usd=engineering),
    ])
    totals = dict(direct_subtotal_usd=subtotal, direct_capex_usd=direct,
                  indirect_capex_usd=indirect, total_capex_usd=direct + indirect,
                  pv_direct_capex_usd=df.loc[df["item"].isin(PV_CAPEX_ITEMS), "cost_usd"].sum())
    return pd.concat([df, extra], ignore_index=True), totals


def compute_opex(sizes, wb, tracking, pv_direct_capex_usd, settings=SETTINGS):
    """Annual OPEX in USD. Mirrors sheet OPEX rows 50-63."""
    rows = []
    for key, (_, _, scaling) in OPEX_ITEMS.items():
        r = wb["opex"][key]
        cost = _scaled(r["ref_cost_usd"], sizes[scaling], r["ref_size"], r["coeff"])
        rows.append(dict(item=key, size=sizes[scaling], scaling=scaling, coeff=r["coeff"],
                         cost_usd=cost))
    pct = {"fixed": wb["pv_opex_pct_fixed"],
           "single_axis": wb["pv_opex_pct_single_axis"],
           "two_axis": settings["two_axis_opex_pct_of_pv_capex"]}[tracking]
    rows.append(dict(item="pv_fixed_om", size=pv_direct_capex_usd, scaling="pv_direct_capex_usd",
                     coeff=pct / 100, cost_usd=pv_direct_capex_usd * pct / 100))
    df = pd.DataFrame(rows)
    return df, df["cost_usd"].sum()


# ---------------------------------------------------------------------------------------------
# 4. Revenue basis from the dispatch
# ---------------------------------------------------------------------------------------------

def tariff_factors(local_hour, c):
    periods = [("night", c["night_start_hour"], c["night_end_hour"], c["night_price_factor"]),
               ("day", c["day_start_hour"], c["day_end_hour"], c["day_price_factor"]),
               ("evening", c["evening_start_hour"], c["evening_end_hour"], c["evening_price_factor"])]
    factor = np.zeros(len(local_hour))
    name = np.empty(len(local_hour), dtype=object)
    for p, start, end, f in periods:
        mask = (local_hour >= start) & (local_hour < end)
        factor[mask], name[mask] = f, p
    return factor, name


def energy_basis(hourly, c, dt=1.0):
    """Annual exported and tariff-weighted energy, plus the shares needed for the bid table."""
    scale = HOURS_PER_YEAR / len(hourly)
    alpha, period = tariff_factors(hourly["local_hour"].to_numpy(), c)
    grid = hourly["grid_export"].to_numpy() * dt
    firm = (hourly["firm_bonus_power"].to_numpy() * dt
            if "firm_bonus_power" in hourly else np.zeros_like(grid))
    bonus = float(c["firm_bonus_of_base_X"])
    pv = hourly["pv_export"].to_numpy() * dt if "pv_export" in hourly else np.zeros_like(grid)
    csp = hourly["csp_export"].to_numpy() * dt if "csp_export" in hourly else np.zeros_like(grid)
    bess = hourly["bess_discharge"].to_numpy() * dt if "bess_discharge" in hourly else np.zeros_like(grid)

    weighted_h = grid * alpha + bonus * firm              # "X-units" earned each hour
    pv_frac = np.divide(pv, grid, out=np.zeros_like(grid), where=grid > 1e-9)

    out = {
        "total_export_mwh": grid.sum() * scale,
        "weighted_energy_mwh": weighted_h.sum() * scale,
        "weighted_energy_pv_mwh": (weighted_h * pv_frac).sum() * scale,
        "firm_bonus_eligible_mwh": firm.sum() * scale,
        "pv_export_mwh": pv.sum() * scale,
        "csp_export_mwh": csp.sum() * scale,
        "bess_discharge_mwh": bess.sum() * scale,
    }
    total = grid.sum()
    w_total = weighted_h.sum()
    for p in ("night", "day", "evening"):
        m = period == p
        out[f"energy_share_{p}"] = grid[m].sum() / total if total else 0.0
        out[f"revenue_share_{p}"] = (grid[m] * alpha[m]).sum() / w_total if w_total else 0.0
    out["revenue_share_firm_bonus"] = bonus * firm.sum() / w_total if w_total else 0.0
    out["evening_share"] = out["energy_share_evening"]
    out["pv_energy_share"] = pv.sum() / total if total else 0.0
    out["csp_energy_share"] = csp.sum() / total if total else 0.0
    out["average_price_factor"] = w_total / total if total else 0.0   # E_w / E
    return out


# ---------------------------------------------------------------------------------------------
# 5. Financing, cash flows and X
# ---------------------------------------------------------------------------------------------

def irr(cashflows, lo=-0.99, hi=1.0, tol=1e-10):
    """IRR by bisection (no extra package needed)."""
    cf = np.asarray(cashflows, dtype=float)
    t = np.arange(len(cf))
    npv = lambda r: np.sum(cf / (1 + r) ** t)
    f_lo, f_hi = npv(lo), npv(hi)
    if f_lo * f_hi > 0:
        return float("nan")
    for _ in range(300):
        mid = 0.5 * (lo + hi)
        f_mid = npv(mid)
        if abs(f_mid) < tol:
            break
        if f_lo * f_mid < 0:
            hi = mid
        else:
            lo, f_lo = mid, f_mid
    return mid


def cash_flows(X, capex, opex, energy, fin, settings=SETTINGS):
    """Year-by-year table. t = 0 is the first construction year (lecture convention)."""
    n_con, n_op = fin["construction_years"], fin["lifetime_years"]
    n_dec = fin["decommissioning_years"]
    split = settings["capex_split"] or [1.0 / n_con] * n_con
    if abs(sum(split) - 1) > 1e-9 or len(split) != n_con:
        raise ValueError("capex_split must have one share per construction year and sum to 1")

    i = fin["debt_rate"]
    tenor = settings["debt_tenor_years"] or n_op
    years = n_con + n_op + n_dec
    t = np.arange(years)
    phase = np.array(["construction"] * n_con + ["operation"] * n_op + ["decommissioning"] * n_dec)

    capex_t = np.zeros(years); capex_t[:n_con] = np.array(split) * capex
    debt_draw = fin["debt_share"] * capex_t
    equity_in = fin["equity_share"] * capex_t

    # debt balance at the end of construction, interest during construction capitalised
    balance_cod = sum(debt_draw[k] * (1 + i) ** (n_con - 1 - k) for k in range(n_con))
    annuity = balance_cod * i / (1 - (1 + i) ** -tenor)

    interest = np.zeros(years); principal = np.zeros(years); balance = np.zeros(years)
    b = balance_cod
    for k in range(n_con, min(n_con + tenor, n_con + n_op)):
        interest[k] = b * i
        principal[k] = annuity - interest[k]
        b -= principal[k]
        balance[k] = b
    b_con = 0.0
    for k in range(n_con):                                  # balance during construction
        b_con = b_con * (1 + i) + debt_draw[k]
        balance[k] = b_con
    debt_service = interest + principal

    op_year = np.where(phase == "operation", t - n_con + 1, 0)
    deg = settings["pv_degradation_per_year"]
    e_w = np.where(phase == "operation",
                   energy["weighted_energy_mwh"]
                   - energy["weighted_energy_pv_mwh"] * (1 - (1 - deg) ** (op_year - 1)), 0.0)
    e_net = np.where(phase == "operation", energy["total_export_mwh"], 0.0)
    revenue = X * e_w
    opex_t = np.where(phase == "operation", opex, 0.0)
    decom_t = np.zeros(years)
    if n_dec:
        decom_t[n_con + n_op:] = fin["decommissioning_usd"] / n_dec
    elif fin["decommissioning_usd"]:
        decom_t[-1] = fin["decommissioning_usd"]

    cfads = revenue - opex_t                                # cash available for debt service
    equity_cf = -equity_in + cfads - debt_service - decom_t
    project_cf = -capex_t + cfads - decom_t
    dscr = np.divide(cfads, debt_service, out=np.full(years, np.nan), where=debt_service > 0)

    return pd.DataFrame(dict(
        t=t, phase=phase, operating_year=op_year, capex_usd=capex_t,
        debt_drawdown_usd=debt_draw, equity_investment_usd=equity_in,
        weighted_energy_mwh=e_w, exported_energy_mwh=e_net, revenue_usd=revenue,
        opex_usd=opex_t, decommissioning_usd=decom_t, cfads_usd=cfads,
        interest_usd=interest, principal_usd=principal, debt_service_usd=debt_service,
        debt_balance_end_usd=balance, dscr=dscr,
        equity_cashflow_usd=equity_cf, project_cashflow_usd=project_cf,
    )), dict(debt_at_cod_usd=balance_cod, annual_debt_service_usd=annuity, debt_tenor_years=tenor)


def solve_minimum_X(capex, opex, energy, fin, settings=SETTINGS):
    """Closed form: equity NPV at the target IRR is linear in X -> X = -NPV(X=0) / PV(E_w)."""
    r = fin["target_equity_irr"]
    cf0, _ = cash_flows(0.0, capex, opex, energy, fin, settings)
    disc = (1 + r) ** -cf0["t"].to_numpy()
    npv_without_revenue = np.sum(cf0["equity_cashflow_usd"].to_numpy() * disc)
    pv_weighted_energy = np.sum(cf0["weighted_energy_mwh"].to_numpy() * disc)
    return -npv_without_revenue / pv_weighted_energy


def lcoe(capex, opex, annual_mwh, rate, n, insurance=0.0, decom=0.0):
    """Lecture slide 48: LCOE = (alpha*CAPEX + OPEX + beta*C_dec) / E_net."""
    alpha = rate * (1 + rate) ** n / ((1 + rate) ** n - 1) + insurance
    beta = rate / ((1 + rate) ** n - 1)
    return (alpha * capex + opex + beta * decom) / annual_mwh


# ---------------------------------------------------------------------------------------------
# 6. Main entry point used by 3.1_scenario_runner.py
# ---------------------------------------------------------------------------------------------

def financing_assumptions(c, wb):
    fin = dict(
        debt_share=float(c["debt_financing_share"]),
        equity_share=float(c["equity_financing_share"]),
        debt_rate=float(c["debt_annual_interest_rate"]),
        target_equity_irr=float(c["target_equity_irr"]),
        construction_years=int(c["construction_period_years"]),
        lifetime_years=wb["lifetime_years"],
        decommissioning_usd=wb["decommissioning_musd"] * 1e6,
        decommissioning_years=wb["decommissioning_years"],
    )
    if fin["construction_years"] != wb["construction_years_wb"]:
        raise ValueError("Construction period differs between constraints file and cost workbook")
    return fin


def evaluate_finances(config, dispatch, csp_output, cost_file, constraints_file,
                      settings=None):
    """Called by run_scenario(). Returns numeric KPIs (kept by run_batch) + detailed tables."""
    settings = {**SETTINGS, **(settings or {})}
    module = module_tech_from_config(config["pv"])
    if module:                                   # mono/poly comparison scenarios
        settings["pv_module_tech"] = module
    wb = read_cost_workbook(cost_file)
    c = read_constraints(constraints_file)
    fin = financing_assumptions(c, wb)
    if settings["target_equity_irr"] is not None:
        fin["target_equity_irr"] = float(settings["target_equity_irr"])
    tracking = config["pv"]["tracking_mode"]

    site = dict(wb["site"])
    if settings["grid_km"] is not None:
        site["grid_km"] = float(settings["grid_km"])
    sizes, notes = plant_sizes(config, dispatch, csp_output, site, settings)
    capex_table, capex_tot = compute_capex(sizes, wb, tracking, settings)
    opex_table, opex_total = compute_opex(sizes, wb, tracking, capex_tot["pv_direct_capex_usd"], settings)
    opex_total *= settings["opex_factor"]
    energy = energy_basis(dispatch["hourly"], c)
    if not settings["firm_bonus"]:
        bonus_mwh = float(c["firm_bonus_of_base_X"]) * energy["firm_bonus_eligible_mwh"]
        pv_part = energy["weighted_energy_pv_mwh"] / energy["weighted_energy_mwh"]
        energy["weighted_energy_mwh"] -= bonus_mwh
        energy["weighted_energy_pv_mwh"] = pv_part * energy["weighted_energy_mwh"]
    if settings["energy_factor"] != 1.0:
        for k in ("total_export_mwh", "weighted_energy_mwh", "weighted_energy_pv_mwh",
                  "firm_bonus_eligible_mwh", "pv_export_mwh", "csp_export_mwh", "bess_discharge_mwh"):
            energy[k] *= settings["energy_factor"]
    if len(dispatch["hourly"]) != HOURS_PER_YEAR:
        notes.append(f"Dispatch has {len(dispatch['hourly'])} h; energy annualised x"
                     f"{HOURS_PER_YEAR / len(dispatch['hourly']):.1f}. Use full-year runs for results.")

    capex = capex_tot["total_capex_usd"] * settings["capex_factor"]
    X = solve_minimum_X(capex, opex_total, energy, fin, settings)
    table, debt = cash_flows(X, capex, opex_total, energy, fin, settings)
    paid = (table["equity_investment_usd"] + table["opex_usd"] + table["debt_service_usd"]
            + table["decommissioning_usd"]).sum()
    undiscounted_X = paid / table["weighted_energy_mwh"].sum()   # X that only returns the money

    eq_irr = irr(table["equity_cashflow_usd"])
    proj_irr = irr(table["project_cashflow_usd"])
    wacc = fin["equity_share"] * fin["target_equity_irr"] + fin["debt_share"] * fin["debt_rate"]
    lcoe_wacc = lcoe(capex, opex_total, energy["total_export_mwh"], wacc,
                     fin["lifetime_years"], settings["insurance_fraction"], fin["decommissioning_usd"])
    min_dscr = float(np.nanmin(table["dscr"])) if table["dscr"].notna().any() else float("nan")
    if min_dscr < 1:
        notes.append(f"Minimum DSCR = {min_dscr:.2f} < 1: equity must top up debt service in some years.")

    pv_ac = config["pv"]["capacity_mwdc"] / config["pv"]["dc_ac_ratio"]
    return {
        # headline numbers
        "minimum_X_usd_mwh": X,
        "bidding_price_x": X,                     # name used in 3_Scenarios_running.ipynb
        "minimum_X_usd_cents_kwh": X / 10,
        "equity_irr": eq_irr,
        "project_irr": proj_irr,
        "wacc": wacc,
        "lcoe_usd_mwh": lcoe_wacc,
        "total_capex_usd": capex,
        "direct_capex_usd": capex_tot["direct_capex_usd"],
        "indirect_capex_usd": capex_tot["indirect_capex_usd"],
        "annual_opex_usd": opex_total,
        "undiscounted_X_usd_mwh": undiscounted_X,
        "average_revenue_usd_mwh": X * energy["average_price_factor"],
        "csp_direct_items_usd": capex_table.loc[capex_table["item"].str.startswith("csp_"), "cost_usd"].sum(),
        "pv_module_tech": settings["pv_module_tech"],
        "specific_capex_usd_per_kw": capex / ((pv_ac + config["csp"]["capacity_mwe"]) * 1000),
        "debt_at_cod_usd": debt["debt_at_cod_usd"],
        "annual_debt_service_usd": debt["annual_debt_service_usd"],
        "debt_tenor_years": debt["debt_tenor_years"],
        "min_dscr": min_dscr,
        # energy / bid table
        **energy,
        # detail (not numeric -> not stored in comparison.csv, but available in the result)
        "plant_sizes": sizes,
        "capex_breakdown": capex_table,
        "opex_breakdown": opex_table,
        "annual_cashflows": table,
        "assumptions": {"settings": settings, "financing": fin, "notes": notes},
    }


# ---------------------------------------------------------------------------------------------
# 7. Optional: write the plant sizes into a COPY of the course workbook (for the report/check)
# ---------------------------------------------------------------------------------------------

def export_to_cost_workbook(sizes, cost_file, out_file, tracking, settings=SETTINGS):
    """Fill the INPUTS sheet (and the technology cells the course allows to change) of a copy."""
    wb = openpyxl.load_workbook(cost_file)
    inp, cap, opx = wb["INPUTS - SUMMARY"], wb["CAPEX"], wb["OPEX"]
    cells = {"C4": "pb_gross_kw", "C5": "aperture_m2", "C6": "tes_mwht", "C7": "receiver_mwt",
             "C8": "tower_height_m", "C9": "heater_kwth", "C10": "csp_land_m2", "C11": "pv_wdc",
             "C12": "bess_mw", "C13": "bess_mwh", "C14": "bess_generation_gwh",
             "C15": "pv_land_m2", "C16": "csp_generation_gwh", "C17": "grid_km",
             "C18": "road_km", "C19": "gas_km", "C20": "water_km", "C21": "other_size"}
    for cell, key in cells.items():
        inp[cell] = float(sizes[key])
    bop_ref, sf_ref = CSP_TECH_REFERENCES[settings["csp_technology"]]
    cap["D27"], cap["D28"] = bop_ref, sf_ref
    cap["D41"] = MODULE_COST_USD_PER_WDC[settings["pv_module_tech"]]
    if tracking == "fixed":
        cap["D44"] = 0.0
        opx["B62"] = "=G5/100"
    elif tracking == "two_axis":
        cap["D44"] = settings["two_axis_tracking_usd_per_wdc"]
        opx["B62"] = settings["two_axis_opex_pct_of_pv_capex"] / 100
    if settings["road_uses_input_distance"]:
        cap["C59"] = "=C18"
    wb.save(out_file)
    return out_file


# ---------------------------------------------------------------------------------------------
# 8. Save the results of one scenario to an Excel file (summary, CAPEX, OPEX, cash flows)
# ---------------------------------------------------------------------------------------------

def save_results(financial, out_file):
    """Write the output of evaluate_finances() to an .xlsx file with one sheet per table."""
    summary = pd.DataFrame(
        [(k, v) for k, v in financial.items() if isinstance(v, (int, float, np.floating))],
        columns=["indicator", "value"])
    sizes = pd.DataFrame(list(financial["plant_sizes"].items()), columns=["size", "value"])
    notes = pd.DataFrame({"note": financial["assumptions"]["notes"] or ["(none)"]})
    with pd.ExcelWriter(out_file) as xl:
        summary.to_excel(xl, sheet_name="Summary", index=False)
        financial["capex_breakdown"].to_excel(xl, sheet_name="CAPEX", index=False)
        financial["opex_breakdown"].to_excel(xl, sheet_name="OPEX", index=False)
        financial["annual_cashflows"].to_excel(xl, sheet_name="Cash flows", index=False)
        sizes.to_excel(xl, sheet_name="Plant sizes", index=False)
        notes.to_excel(xl, sheet_name="Notes", index=False)
    return out_file


# ---------------------------------------------------------------------------------------------
# 9. Sensitivity analysis of X for one design (one input changed at a time)
# ---------------------------------------------------------------------------------------------

SENSITIVITY_CASES = [
    # (label, group, settings changed)
    ("CAPEX -20 %", "CAPEX -20 % / +20 %", {"capex_factor": 0.8}),
    ("CAPEX +20 %", "CAPEX -20 % / +20 %", {"capex_factor": 1.2}),
    ("Firm-power bonus not earned", "Firm-power bonus not earned", {"firm_bonus": False}),
    ("Exported energy -10 %", "Exported energy -10 %", {"energy_factor": 0.9}),
    ("Debt tenor 20 y", "Debt tenor 20 y / 15 y", {"debt_tenor_years": 20}),
    ("Debt tenor 15 y", "Debt tenor 20 y / 15 y", {"debt_tenor_years": 15}),
    ("Target equity IRR 5 %", "Target equity IRR 5 % / 10 %", {"target_equity_irr": 0.05}),
    ("Target equity IRR 10 %", "Target equity IRR 5 % / 10 %", {"target_equity_irr": 0.10}),
    ("Grid connection 9 km", "Grid connection 9 km", {"grid_km": 9}),
    ("OPEX -20 %", "OPEX -20 % / +20 %", {"opex_factor": 0.8}),
    ("OPEX +20 %", "OPEX -20 % / +20 %", {"opex_factor": 1.2}),
]


def sensitivity_analysis(config, dispatch, csp_output, cost_file, constraints_file,
                         settings=None, cases=SENSITIVITY_CASES):
    """X, LCOE and minimum DSCR of the base design and of each case in `cases`."""
    settings = settings or {}
    base = evaluate_finances(config, dispatch, csp_output, cost_file, constraints_file, settings)
    rows = [dict(case="Base case", group="Base case", X_usd_mwh=base["minimum_X_usd_mwh"],
                 change_usd_mwh=0.0, lcoe_usd_mwh=base["lcoe_usd_mwh"], min_dscr=base["min_dscr"])]
    for label, group, change in cases:
        r = evaluate_finances(config, dispatch, csp_output, cost_file, constraints_file,
                              {**settings, **change})
        rows.append(dict(case=label, group=group, X_usd_mwh=r["minimum_X_usd_mwh"],
                         change_usd_mwh=r["minimum_X_usd_mwh"] - base["minimum_X_usd_mwh"],
                         lcoe_usd_mwh=r["lcoe_usd_mwh"], min_dscr=r["min_dscr"]))
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------------------------
# 10. Figures for the report (CAPEX breakdown, use of one year of revenue, sensitivity)
# ---------------------------------------------------------------------------------------------

_LABELS = {
    "csp_receiver": ("Receiver", "CSP"), "csp_solar_field": ("Solar field (heliostats)", "CSP"),
    "csp_bop": ("Balance of plant", "CSP"), "csp_power_block": ("Power block", "CSP"),
    "csp_tes": ("Thermal storage", "CSP"), "csp_tower": ("Tower", "CSP"),
    "csp_land": ("CSP site preparation", "CSP"),
    "pv_modules": ("PV modules", "PV"), "pv_bos": ("PV balance of system", "PV"),
    "pv_tracking": ("PV tracking", "PV"), "pv_inverters": ("PV inverters", "PV"),
    "pv_land": ("PV site preparation", "PV"),
    "bess_power": ("Battery (power)", "Storage and heater"),
    "bess_capacity": ("Battery (energy)", "Storage and heater"),
    "electric_heater": ("Electric heater", "Storage and heater"),
    "grid_connection": ("Grid connection", "Site infrastructure"), "road": ("Road", "Site infrastructure"),
    "water_pipeline": ("Water pipeline", "Site infrastructure"),
    "gas_pipeline": ("Gas pipeline", "Site infrastructure"), "other": ("Other", "Site infrastructure"),
    "contingencies": ("Contingencies (10 %)", "Contingency and indirect"),
    "developer_costs": ("Developer costs", "Contingency and indirect"),
    "engineering_costs": ("Engineering", "Contingency and indirect"),
    "financial_costs": ("Financial costs", "Contingency and indirect"),
}
_COLORS = {"CSP": "#2a78d6", "PV": "#eb6834", "Site infrastructure": "#1baf7a",
           "Contingency and indirect": "#eda100", "Storage and heater": "#e87ba4"}


def make_report_figures(financial, sensitivity, out_dir):
    """Writes capex_breakdown, annual_cash_flow and sensitivity_tornado (.pdf and .png)."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Patch

    out = Path(out_dir); out.mkdir(parents=True, exist_ok=True)
    ink, ink2, grid = "#0b0b0b", "#52514e", "#e1e0d9"
    plt.rcParams.update({"font.family": "serif", "font.size": 9, "axes.edgecolor": "#c3c2b7",
                         "axes.labelcolor": ink2, "xtick.color": ink2, "ytick.color": ink,
                         "pdf.fonttype": 42})

    def finish(ax, axis):
        ax.grid(axis=axis, color=grid, linewidth=0.6); ax.set_axisbelow(True)
        for side in ("top", "right"):
            ax.spines[side].set_visible(False)

    # 1. CAPEX breakdown
    t = financial["capex_breakdown"]
    t = t[(t["cost_usd"] > 1e3) & t["item"].isin(_LABELS)]
    rows = sorted([(_LABELS[i][0], _LABELS[i][1], c / 1e6) for i, c in zip(t["item"], t["cost_usd"])],
                  key=lambda r: r[2])
    fig, ax = plt.subplots(figsize=(6.3, 0.24 * len(rows) + 0.6))
    ax.barh(range(len(rows)), [r[2] for r in rows], color=[_COLORS[r[1]] for r in rows],
            height=0.72, edgecolor="white")
    for k, r in enumerate(rows):
        ax.text(r[2] + 0.4, k, f"{r[2]:.1f}", va="center", fontsize=8, color=ink2)
    ax.set_yticks(range(len(rows))); ax.set_yticklabels([r[0] for r in rows], fontsize=8.5)
    ax.set_xlabel("Cost (MUSD)"); ax.set_xlim(0, max(r[2] for r in rows) * 1.15)
    finish(ax, "x"); ax.spines["left"].set_visible(False); ax.tick_params(axis="y", length=0)
    groups = [g for g in _COLORS if any(r[1] == g for r in rows)]
    ax.legend(handles=[Patch(color=_COLORS[g], label=f"{g} ({sum(r[2] for r in rows if r[1] == g):.1f})")
                       for g in groups], loc="lower right", frameon=False, fontsize=8)
    fig.tight_layout(); fig.savefig(out / "capex_breakdown.pdf"); fig.savefig(out / "capex_breakdown.png", dpi=200)
    plt.close(fig)

    # 2. Use of the revenue in the first operating year
    cf = financial["annual_cashflows"]; op = cf[cf["phase"] == "operation"].iloc[0]
    rev, opx, intr, prin = (op["revenue_usd"] / 1e6, op["opex_usd"] / 1e6,
                            op["interest_usd"] / 1e6, op["principal_usd"] / 1e6)
    eq = rev - opx - intr - prin
    steps = [("Revenue", rev, 0.0, "#2a78d6"), ("OPEX", -opx, rev, "#eb6834"),
             ("Interest", -intr, rev - opx, "#eb6834"), ("Principal", -prin, rev - opx - intr, "#eb6834"),
             ("To equity", eq, 0.0, "#1c5cab")]
    fig, ax = plt.subplots(figsize=(6.3, 3.0))
    for k, (lab, v, start, col) in enumerate(steps):
        bottom = start if v >= 0 else start + v
        ax.bar(k, abs(v), bottom=bottom, color=col, width=0.6, edgecolor="white")
        ax.text(k, bottom + abs(v) + rev * 0.015, f"{v:.2f}" if k in (0, 4) else f"{v:+.2f}",
                ha="center", fontsize=8.5, color=ink)
    ax.set_xticks(range(len(steps))); ax.set_xticklabels([s[0] for s in steps])
    ax.set_ylabel("MUSD per year"); ax.set_ylim(0, rev * 1.15); finish(ax, "y")
    ax.tick_params(axis="x", length=0)
    ax.legend(handles=[Patch(color="#2a78d6", label="Revenue"), Patch(color="#eb6834", label="Payments"),
                       Patch(color="#1c5cab", label="Equity cash flow")], frameon=False, fontsize=8)
    fig.tight_layout(); fig.savefig(out / "annual_cash_flow.pdf"); fig.savefig(out / "annual_cash_flow.png", dpi=200)
    plt.close(fig)

    # 3. Tornado
    base = float(sensitivity.loc[sensitivity["case"] == "Base case", "X_usd_mwh"].iloc[0])
    groups = [g for g in dict.fromkeys(sensitivity["group"]) if g != "Base case"]
    span = {g: (sensitivity.loc[sensitivity["group"] == g, "X_usd_mwh"] - base).abs().max() for g in groups}
    groups = sorted(groups, key=lambda g: span[g])
    fig, ax = plt.subplots(figsize=(6.3, 0.45 * len(groups) + 0.9))
    for k, g in enumerate(groups):
        xs = sensitivity.loc[sensitivity["group"] == g, "X_usd_mwh"].tolist()
        lows = [x for x in xs if x < base]; highs = sorted([x for x in xs if x >= base], reverse=True)
        for x in lows:
            ax.barh(k, x - base, left=base, color="#2a78d6", height=0.6, edgecolor="white")
        for j, x in enumerate(highs):
            ax.barh(k, x - base, left=base, color="#eb6834" if j == 0 else "#f4a582", height=0.6, edgecolor="white")
        if lows:
            ax.text(min(lows) - 0.5, k, " / ".join(f"{x:.1f}" for x in lows), va="center", ha="right",
                    fontsize=8, color=ink2)
        if highs:
            ax.text(max(highs) + 0.5, k, " / ".join(f"{x:.1f}" for x in sorted(highs)), va="center",
                    fontsize=8, color=ink2)
    ax.axvline(base, color=ink, linewidth=1)
    ax.text(base, len(groups) - 0.35, f"Base case {base:.1f}", ha="center", fontsize=8.5, color=ink)
    ax.set_yticks(range(len(groups))); ax.set_yticklabels(groups, fontsize=8.5)
    lo, hi = sensitivity["X_usd_mwh"].min(), sensitivity["X_usd_mwh"].max()
    ax.set_xlim(lo - 0.12 * (hi - lo) - 3, hi + 0.12 * (hi - lo) + 3); ax.set_ylim(-0.6, len(groups) - 0.1)
    ax.set_xlabel("Minimum base price X (USD/MWh)"); finish(ax, "x")
    ax.spines["left"].set_visible(False); ax.tick_params(axis="y", length=0)
    ax.legend(handles=[Patch(color="#2a78d6", label="Lowers X"), Patch(color="#eb6834", label="Raises X")],
              frameon=False, fontsize=8, loc="lower right")
    fig.tight_layout(); fig.savefig(out / "sensitivity_tornado.pdf"); fig.savefig(out / "sensitivity_tornado.png", dpi=200)
    plt.close(fig)
    return out


# ---------------------------------------------------------------------------------------------
# 11. Work from saved scenario folders (no new SAM or dispatch run needed)
# ---------------------------------------------------------------------------------------------
# The CAPEX/OPEX inputs (e.g. the site distances in the cost workbook) do not change the
# dispatch. So when only an economic input changes, the finances can be recalculated from the
# folders written by 3.1_scenario_runner.py (config.json, dispatch_hourly.csv(.gz) and
# financial_summary.json, which keeps the SAM design values in "csp_parameters").

def load_saved_scenario(folder):
    """Rebuild (config, dispatch, csp_output) of one saved scenario folder."""
    folder = Path(folder)
    config = json.loads((folder / "config.json").read_text())
    hourly_file = next(f for f in (folder / "dispatch_hourly.csv.gz", folder / "dispatch_hourly.csv")
                       if f.is_file())
    dispatch = {"hourly": pd.read_csv(hourly_file)}
    saved = json.loads((folder / "financial_summary.json").read_text())
    csp_output = {"parameters": saved["csp_parameters"]}
    return config, dispatch, csp_output


def recompute_saved_scenarios(output_dirs, cost_file, constraints_file, settings=None, out_file=None):
    """Recalculate the finances of every saved scenario with the current cost workbook.

    output_dirs: list of run folders, e.g. ["Outputs/annual_92_scenarios",
                 "Outputs/annual_remaining_S032_S092"]. When a scenario appears in more than
                 one folder, the most recent run is used. Returns one row per scenario (sorted by X).
    """
    found = {}
    for d in output_dirs:
        for folder in sorted(Path(d).glob("S*")):
            summary = folder / "financial_summary.json"
            if summary.is_file() and (folder / "config.json").is_file():
                old = found.get(folder.name)
                if old is None or summary.stat().st_mtime >= (old / "financial_summary.json").stat().st_mtime:
                    found[folder.name] = folder
    rows = []
    for sid, folder in sorted(found.items()):
        config, dispatch, csp_output = load_saved_scenario(folder)
        fin = evaluate_finances(config, dispatch, csp_output, cost_file, constraints_file, settings)
        row = {"scenario_id": sid, "group": config.get("study_group", ""),
               "family": config.get("comparison_family", ""), "variant": config.get("variant", ""),
               "pv_mwdc": config["pv"]["capacity_mwdc"], "dc_ac_ratio": config["pv"]["dc_ac_ratio"],
               "tracking": config["pv"]["tracking_mode"], "csp_mwe": config["csp"]["capacity_mwe"],
               "solar_multiple": config["csp"]["solar_multiple"], "tes_hours": config["csp"]["tes_hours"],
               "bess_mwh": config.get("bess", {}).get("capacity_mwh", 0),
               "heater_mwe": config.get("electric_heater", {}).get("power_mwe", 0), "folder": str(folder)}
        row.update({f"financial_{k}": v for k, v in fin.items() if isinstance(v, (int, float, np.floating))})
        rows.append(row)
    table = pd.DataFrame(rows).sort_values("financial_minimum_X_usd_mwh").reset_index(drop=True)
    if out_file:
        table.to_csv(out_file, index=False)
    return table


def make_scenarios_figure(comparison, out_dir, selected=None, y_max=None):
    """X of all scenarios against their annual exported energy, with the Pareto front.

    comparison: table with the columns financial_minimum_X_usd_mwh, financial_total_export_mwh
                (or total_export_mwh) and group, e.g. from recompute_saved_scenarios().
    selected:   scenario_id to highlight (default: the one with the lowest X).
    """
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    out = Path(out_dir); out.mkdir(parents=True, exist_ok=True)
    t = comparison.copy()
    t["X"] = t["financial_minimum_X_usd_mwh"]
    e_col = "financial_total_export_mwh" if "financial_total_export_mwh" in t else "total_export_mwh"
    t["E"] = t[e_col] / 1000
    t = t.dropna(subset=["X", "E"])
    selected = selected or t.loc[t["X"].idxmin(), "scenario_id"]

    plt.rcParams.update({"font.family": "serif", "font.size": 9, "axes.edgecolor": "#c3c2b7",
                         "axes.labelcolor": "#52514e", "pdf.fonttype": 42})
    names = {"sensitivity": "Controlled sweeps", "technology_pairs": "Technology combinations",
             "exploration": "Broader exploration", "module_comparison": "PV module comparisons"}
    colors = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4"]
    order = [g for g in names if g in set(t["group"])] + [g for g in dict.fromkeys(t["group"]) if g not in names]
    fig, ax = plt.subplots(figsize=(6.3, 3.4))
    for k, g in enumerate(order):
        q = t[t["group"] == g]
        ax.scatter(q["E"], q["X"], s=22, color=colors[k % len(colors)], edgecolor="white",
                   linewidth=0.6, label=names.get(g, g), zorder=3)

    # Pareto front: no other scenario has both more energy and a lower X
    front, best = [], np.inf
    for _, r in t.sort_values("E", ascending=False).iterrows():
        if r["X"] < best:
            front.append(r); best = r["X"]
    f = pd.DataFrame(front).sort_values("E")
    ax.plot(f["E"], f["X"], color="#c0392b", lw=1.6, zorder=2, label="Pareto front")

    b = t[t["scenario_id"] == selected].iloc[0]
    ax.scatter(b["E"], b["X"], s=90, facecolor="none", edgecolor="#0b0b0b", lw=1.4, zorder=4)
    ax.annotate(f"{selected} (selected)\n{b['X']:.1f} USD/MWh", (b["E"], b["X"]),
                xytext=(b["E"] - 0.37 * (t["E"].max() - t["E"].min()), b["X"] + 0.25 * (t["X"].max() - t["X"].min())),
                fontsize=8.5, arrowprops=dict(arrowstyle="-", color="#52514e", lw=0.8))
    ax.set_xlabel("Annual exported energy (GWh)"); ax.set_ylabel("Minimum base price X (USD/MWh)")
    ax.set_ylim(min(60, t["X"].min() - 5), y_max or t["X"].max() * 1.03)
    ax.grid(color="#e1e0d9", lw=0.6); ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    ax.legend(frameon=False, fontsize=8, loc="upper right")
    fig.tight_layout()
    fig.savefig(out / "scenarios_pareto.pdf"); fig.savefig(out / "scenarios_pareto.png", dpi=200)
    plt.close(fig)
    return f[["scenario_id", "E", "X"]].rename(columns={"E": "export_gwh", "X": "X_usd_mwh"})


def report_outputs(output_dirs, cost_file, constraints_file, out_dir="Outputs/report_economics",
                   selected=None, settings=None):
    """Everything the economic chapter needs, in one call.

    1. recalculates all saved scenarios with the current cost workbook -> scenarios_X.csv
    2. takes the scenario with the lowest X (or `selected`) and writes financial_results.xlsx
       and sensitivity.xlsx
    3. draws capex_breakdown, annual_cash_flow, sensitivity_tornado and scenarios_pareto
       (.pdf for Overleaf, .png for a quick look) in out_dir/figures
    """
    out = Path(out_dir); out.mkdir(parents=True, exist_ok=True)
    table = recompute_saved_scenarios(output_dirs, cost_file, constraints_file, settings,
                                      out / "scenarios_X.csv")
    selected = selected or table.loc[0, "scenario_id"]
    folder = table.loc[table["scenario_id"] == selected, "folder"].iloc[0]
    config, dispatch, csp_output = load_saved_scenario(folder)
    fin = evaluate_finances(config, dispatch, csp_output, cost_file, constraints_file, settings)
    sens = sensitivity_analysis(config, dispatch, csp_output, cost_file, constraints_file, settings)
    save_results(fin, out / "financial_results.xlsx")
    sens.to_excel(out / "sensitivity.xlsx", index=False)
    make_report_figures(fin, sens, out / "figures")
    make_scenarios_figure(table, out / "figures", selected)
    print(f"Selected {selected}: X = {fin['minimum_X_usd_mwh']:.2f} USD/MWh, "
          f"CAPEX = {fin['total_capex_usd'] / 1e6:.1f} MUSD -> results in {out}")
    return fin, sens, table
