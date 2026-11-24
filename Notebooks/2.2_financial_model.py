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
    "csp_land_per_aperture": 3.94,             # ratio used in the course workbook example
    "pv_land_m2_per_mwdc": {"fixed": 15000.0, "single_axis": 20000.0, "two_axis": 30000.0},

    # Use the same input for the road distance as the other distances. In the course file the
    # road scaling cell CAPEX!C59 is hard-coded to 2 km instead of linking to the input C18.
    "road_uses_input_distance": True,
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
    wb = read_cost_workbook(cost_file)
    c = read_constraints(constraints_file)
    fin = financing_assumptions(c, wb)
    tracking = config["pv"]["tracking_mode"]

    sizes, notes = plant_sizes(config, dispatch, csp_output, wb["site"], settings)
    capex_table, capex_tot = compute_capex(sizes, wb, tracking, settings)
    opex_table, opex_total = compute_opex(sizes, wb, tracking, capex_tot["pv_direct_capex_usd"], settings)
    energy = energy_basis(dispatch["hourly"], c)
    if len(dispatch["hourly"]) != HOURS_PER_YEAR:
        notes.append(f"Dispatch has {len(dispatch['hourly'])} h; energy annualised x"
                     f"{HOURS_PER_YEAR / len(dispatch['hourly']):.1f}. Use full-year runs for results.")

    capex = capex_tot["total_capex_usd"]
    X = solve_minimum_X(capex, opex_total, energy, fin, settings)
    table, debt = cash_flows(X, capex, opex_total, energy, fin, settings)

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
