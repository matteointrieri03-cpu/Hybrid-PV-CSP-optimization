# INPUTS: PV/CSP hourly inputs, TES limits, grid constraints, tariff factors
# OUPUTS: Optimal hourly PV export, CSP production, TES SOC, curtailment and tariff-weighted energy


## IMPORTS

import pandas as pd
import pyomo.environ as pe
import numpy as np
from pathlib import Path
from pathlib import Path

class DispatchModel:

    def __init__(self):
        self.model = pe.ConcreteModel()
        self.number_of_hours = 0

        self.constraints = {}
        self.pv_output = None
        self.csp_output = None
        self.scenario_config = None

    # function to collect all inputs required by the dispatch optimization model: constraints imposed by the pprject description, output file from pysam for PV and CSP

    def collect_inputs(
        self,
        constraints_file,
        pv_output=None,
        csp_output=None,
        scenario_config=None    
    ):
        # Read tender constraints

        constraints_file = Path(constraints_file)

        df = pd.read_excel(
            constraints_file,
            sheet_name="Constraints",
            header=4,
            usecols="A:B"
        )

        df = df.dropna(subset=["parameter_key"])

        self.constraints = dict(
            zip(df["parameter_key"], df["value"])
        )

        #  Store PySAM outputs
        self.pv_output = pv_output
        self.csp_output = csp_output
        self.scenario_config = scenario_config

        #  Determine simulation length
        if self.pv_output is not None:
            self.number_of_hours = len(self.pv_output["hourly"])

        # 4. Return collected inputs
        return {
            "constraints": self.constraints,
            "pv": self.pv_output,
            "csp": self.csp_output,
            "scenario": self.scenario_config
        }

    # function to populate Pyomo sets and parameters from the collected inputs

    def populate_parameters(self):

        m = self.model

        # Retrieve collected inputs

        c = self.constraints
        pv = self.pv_output
        csp = self.csp_output
        config = self.scenario_config

        # this is included to make the model work before all the inputs are collected (pySAM models are run)

        if pv is None or csp is None or config is None:
            raise ValueError(
                "PV, CSP and scenario inputs must be collected first."
            )

        pv_hourly = pv["hourly"].reset_index(drop=True)
        csp_hourly = csp["hourly"].reset_index(drop=True)

        pv_params = pv["parameters"]
        csp_params = csp["parameters"]

        bess = config["bess"]
        heater = config["electric_heater"]

        # creating Time sets

        N = len(pv_hourly)
        
        if not np.array_equal(
            pv_hourly["t"].to_numpy(),
            csp_hourly["t"].to_numpy()
        ):
            raise ValueError("PV and CSP timestep indices differ.")

        if not np.array_equal(
            pv_hourly["t"].to_numpy(),
            np.arange(N)
        ):
            raise ValueError("Timesteps must run from 0 to N-1.")

        if not np.array_equal(
            pv_hourly["local_hour"].to_numpy(),
            csp_hourly["local_hour"].to_numpy()
        ):
            raise ValueError("PV and CSP local hours differ.")

        self.number_of_hours = N

        # hjourly time index set (0 to N-1) and state of charge time index set (0 to N)
        m.T = pe.RangeSet(0, N - 1)
        m.T_soc = pe.RangeSet(0, N)
        m.dt = pe.Param(initialize=1.0)  # hours per timestep

        # Grid and tender constraints

        # maximum grid export limit (MW) for the entire project, including PV and CSP

        m.grid_max = pe.Param(
            initialize=float(c["grid_export_max_mw"])
        )

        # ratio between CSP and PV installed capacity (CSP/PV) 

        m.csp_pv_min_ratio = pe.Param(
            initialize=float(c["csp_pv_installed_min_ratio"])
        )

        # minimum share of total energy to be produced in the evening period (between evening_start_hour and evening_end_hour)

        m.evening_min_share = pe.Param(
            initialize=float(c["evening_energy_min_share"])
        )

        # Tariff parameters

        hours = pv_hourly["local_hour"].to_numpy()

        # creating different periods for tariff calculation: night, day and evening, with their respective start and end hours and price factors

        periods = [
            (
                int(c["night_start_hour"]),
                int(c["night_end_hour"]),
                float(c["night_price_factor"]),
                "night"
            ),
            (
                int(c["day_start_hour"]),
                int(c["day_end_hour"]),
                float(c["day_price_factor"]),
                "day"
            ),
            (
                int(c["evening_start_hour"]),
                int(c["evening_end_hour"]),
                float(c["evening_price_factor"]),
                "evening"
            )
        ]

        # the structure will be like periods = [
                                        #(0, 5, 0.5, "night"),
                                        #(5, 17, 1.0, "day"),
                                        #(17, 24, 2.0, "evening")
                                        #]

        tariff = {}
        evening = {}

        for t in range(N):

            hour = int(hours[t])

            # find the corresponding tariff factor and period name (day, evening, night)

            matches = [
                (factor, name)
                for start, end, factor, name in periods
                if start <= hour < end
            ]

            factor, period = matches[0] # using matches to retrieve corresponding tariff factor and period for that hour

            tariff[t] = factor
            evening[t] = int(period == "evening")

        # creating time series parameters for tariff factor and evening period indicator

        m.tariff_factor = pe.Param(
            m.T,
            initialize=tariff
        )

        m.is_evening = pe.Param(
            m.T,
            initialize=evening
        )

        # Parameters for firm power bonus, minimum consecutive hours and tolerance

        m.firm_min_hours = pe.Param(
            initialize=int(c["firm_min_consecutive_hours"])
        )

        m.firm_tolerance = pe.Param(
            initialize=float(c["firm_power_variation_margin"])
        )

        m.firm_bonus = pe.Param(
            initialize=float(c["firm_bonus_of_base_X"])
        )

        # PV parameters

        # available PV power output (MW) for each hour, based on PySAM simulation results

        pv_available = pv_hourly[
            "pv_available_mw"
        ].to_numpy(dtype=float)

        # maximum PV DC capacity (MW) based on PySAM simulation results

        m.pv_capacity_mwdc = pe.Param(
            initialize=float(pv_params["pv_capacity_mwdc"])
        )

        # maximum PV AC capacity (MW) based on PySAM simulation results

        m.pv_capacity_mwac = pe.Param(
            initialize=float(pv_params["pv_capacity_mwac"])
        )

        # creating a time series parameter for available PV power output for each hour

        m.pv_available = pe.Param(
            m.T,
            initialize={
                t: float(pv_available[t])
                for t in range(N)
            },
            within=pe.NonNegativeReals
        )

        # CSP parameters

        # reciver thermal power output (MWt) for each hour, based on PySAM simulation results

        receiver_thermal = csp_hourly[
            "receiver_thermal_estimate_mwt"
        ].to_numpy(dtype=float)

        # maximum CSP capacity (MW) based on PySAM simulation results

        m.csp_capacity_mwe = pe.Param(
            initialize=float(csp_params["csp_capacity_mwe"])
        )

        # maximum CSP cycle design power (MWt) based on PySAM simulation results

        m.csp_cycle_design_mwt = pe.Param(
            initialize=float(csp_params["csp_cycle_design_mwt"])
        )

        # gross cycle efficiency based on PySAM simulation results

        m.csp_cycle_efficiency_gross = pe.Param(
            initialize=float(csp_params["cycle_efficiency_gross"])
        )

        # creating a time series parameter for receiver thermal power output for each hour

        m.receiver_thermal_estimate = pe.Param(
            m.T,
            initialize={
                t: float(receiver_thermal[t])
                for t in range(N)
            },
            within=pe.NonNegativeReals
        )

        # TES parameters

        #  TES capacity (MWht) based on PySAM simulation results

        m.tes_capacity = pe.Param(
            initialize=float(csp_params["tes_capacity_mwht"])
        )

        # TES maximum charge and discharge rates (MWt) based on PySAM simulation results

        m.tes_charge_max = pe.Param(
            initialize=float(csp_params["tes_charge_max_mwt"])
        )

        m.tes_discharge_max = pe.Param(
            initialize=float(csp_params["tes_discharge_max_mwt"])
        )

        # TES charging and discharging efficiencies based on PySAM simulation results

        m.tes_eta_charge = pe.Param(
            initialize=float(csp_params["tes_charge_efficiency"])
        )

        m.tes_eta_discharge = pe.Param(
            initialize=float(csp_params["tes_discharge_efficiency"])
        )

        # Initial TES state of charge (MWht) based on PySAM simulation results

        m.tes_initial_soc = pe.Param(
            initialize=float(csp_params["tes_initial_soc_mwht"])
        )

        # BESS parameters

        # BESS maximum power (MW) and capacity (MWh) based on scenario configuration

        m.bess_power_max = pe.Param(
            initialize=float(bess["power_mw"])
        )

        # BESS capacity (MWh) based on scenario configuration

        m.bess_capacity = pe.Param(
            initialize=float(bess["capacity_mwh"])
        )

        # BESS charging and discharging efficiencies based on scenario configuration

        m.bess_eta_charge = pe.Param(
            initialize=float(bess["charge_efficiency"])
        )

        m.bess_eta_discharge = pe.Param(
            initialize=float(bess["discharge_efficiency"])
        )

        # Initial BESS state of charge (MWh) based on scenario configuration

        m.bess_initial_soc = pe.Param(
            initialize=float(bess["initial_soc_mwh"])
        )

        # Electric heater parameters

        # Electric heater maximum power (MW) and efficiency based on scenario configuration

        m.heater_power_max = pe.Param(
            initialize=float(heater["power_mwe"])
        )

        # Electric heater efficiency based on scenario configuration

        m.heater_efficiency = pe.Param(
            initialize=float(heater["efficiency"])
        )

        # Basic input validation

        for name, values in [
            ("PV power", pv_available),
            ("CSP receiver power", receiver_thermal)
        ]:
            if not np.all(np.isfinite(values)):
                raise ValueError(f"{name} contains invalid values.")

            if np.any(values < 0):
                raise ValueError(f"{name} contains negative values.")

        for name, value in [
            ("TES charging efficiency", pe.value(m.tes_eta_charge)),
            ("TES discharging efficiency", pe.value(m.tes_eta_discharge)),
            ("BESS charging efficiency", pe.value(m.bess_eta_charge)),
            ("BESS discharging efficiency", pe.value(m.bess_eta_discharge)),
            ("Heater efficiency", pe.value(m.heater_efficiency)),
            ("CSP cycle efficiency", pe.value(m.csp_cycle_efficiency_gross))
        ]:
            if not 0 < value <= 1:
                raise ValueError(f"{name} must be between 0 and 1.")

        if pe.value(m.tes_initial_soc) > pe.value(m.tes_capacity):
            raise ValueError("Initial TES SOC exceeds capacity.")

        if pe.value(m.bess_initial_soc) > pe.value(m.bess_capacity):
            raise ValueError("Initial BESS SOC exceeds capacity.")

        # Dispatch variables

        # total electricity exported to the grid (MW) for each hour, which is the sum of PV, CSP exports, and, if present, BESS discharge

        m.grid_export = pe.Var(
            m.T,
            within=pe.NonNegativeReals,
            bounds=(0, pe.value(m.grid_max))
        )

        # electricity exported to the grid (MW) from PV 

        m.pv_export = pe.Var(
            m.T,
            within=pe.NonNegativeReals,
            bounds=(0, pe.value(m.pv_capacity_mwac))
        )

        # PV curtailment (MW) 

        m.pv_curtailment = pe.Var(
            m.T,
            within=pe.NonNegativeReals
        )

        # Thermal energy from receiver to TES (MWt) 

        m.solar_to_TES = pe.Var(
                    m.T,
                    within=pe.NonNegativeReals,
        )

        # Thermal energy available but not used (MWt)

        m.thermal_spill = pe.Var(
            m.T,
            within=pe.NonNegativeReals
        )     

        # Thermal energy from receiver to CSP cycle (MWt)

        m.solar_to_cycle = pe.Var(
            m.T,
            within=pe.NonNegativeReals,
            bounds=(0, pe.value(m.csp_cycle_design_mwt))
        )

        # Electricity exported by CSP cycle (MW)

        m.csp_export = pe.Var(
            m.T,
            within=pe.NonNegativeReals,
            bounds=(0, pe.value(m.csp_capacity_mwe))
        )

        # Total thermal energy to the TES, which is the sum of solar_to_TES and the energy coming from the heater

        m.tes_charge = pe.Var(
            m.T,
            within=pe.NonNegativeReals,
            bounds=(0, pe.value(m.tes_charge_max))
        )

        # TES thermal energy discharged to the CSP cycle (MWt)

        m.tes_discharge = pe.Var(
            m.T,
            within=pe.NonNegativeReals,
            bounds=(0, pe.value(m.tes_discharge_max))      
        )   

        # TES state of charge (MWht) 

        m.tes_soc = pe.Var(
            m.T_soc,
            within=pe.NonNegativeReals,
            bounds=(0, pe.value(m.tes_capacity))
        )

        # total thermal energy input to CSP cycle (MWt), which is the sum of solar_to_cycle and TES discharge

        m.cycle_thermal_input = pe.Expression(
            m.T,
            rule=lambda m, t:
            m.solar_to_cycle[t] + m.tes_discharge[t]
        )

        # BESS charging and discharging power (MW)

        m.bess_charge = pe.Var(
            m.T,
            within=pe.NonNegativeReals,
            bounds=(0, pe.value(m.bess_power_max))
        )

        m.bess_discharge = pe.Var(
            m.T,
            within=pe.NonNegativeReals,
            bounds=(0, pe.value(m.bess_power_max))
        )

        # BESS state of charge (MWh)

        m.bess_soc = pe.Var(
            m.T_soc,
            within=pe.NonNegativeReals,
            bounds=(0, pe.value(m.bess_capacity))
        )

        # Electric heater power (MW)

        m.heater_power = pe.Var(
            m.T,
            within=pe.NonNegativeReals,
            bounds=(0, pe.value(m.heater_power_max))
        )

        # consecutive hours of firm power (MW) for each hour

        m.is_firm_power_hour = pe.Var(
            m.T,
            within=pe.Binary
        )

        m.firm_window_start = pe.Var(
            pe.RangeSet(0, self.number_of_hours - 3),
            within=pe.Binary
        )



    def define_model(self):

        m = self.model

        def objectiveRule(model):

            # Objective function: maximize tariff-weighted energy exported to the grid

            return sum(
                (model.grid_export[t] * model.tariff_factor[t] * model.dt)
                + (model.firm_bonus *  model.is_firm_power_hour[t] * model.grid_export[t] * model.dt)
                for t in model.T
            )

        m.objective = pe.Objective(
            rule=objectiveRule,
            sense=pe.maximize
        )

        # modeling constraints

        ## PV ##

        # PV export and curtailment constraints

        def PV_export(model, t):

            return (
                    model.pv_export[t] 
                    + model.bess_charge[t] 
                    + model.pv_curtailment[t] 
                    + model.heater_power[t] 
                    == model.pv_available[t]
            )
        
        self.model.demand_elec_constraint = pe.Constraint(m.T, rule=PV_export)

        ## CSP ##

        # energy balance from available thermal energy from receiver 

        def receiver_balance(model, t):
            return (
                    model.solar_to_TES[t] 
                    + model.solar_to_cycle[t] 
                    + model.thermal_spill[t] 
                    == model.receiver_thermal_estimate[t]
            )

        self.model.receiver_balance_constraint = pe.Constraint(m.T, rule=receiver_balance)

        # CSP export contraint

        def CSP_export(model, t):
            return (
                    model.csp_export[t] 
                    == model.cycle_thermal_input[t] 
                    * model.csp_cycle_efficiency_gross
            )
        
        self.model.csp_export_constraint = pe.Constraint(m.T, rule=CSP_export)

        ## Energy balance at grid level

        def grid_balance(model, t):
            return (
                    model.grid_export[t] 
                    == model.pv_export[t] 
                    + model.csp_export[t] 
                    + model.bess_discharge[t]
            )

        self.model.grid_balance_constraint = pe.Constraint(m.T, rule=grid_balance)

        ## identifyig firm power hours based on consecutive hours of grid export using Big-M method

        # identifying if it is a firm power hour based on consecutive hours of grid export

        def firm_power_hour(model, t):
            return (
                model.is_firm_power_hour[t]
                <= model.firm_window_start[t]
            )

        # identifying windows of consecutive hours of firm power

        def firm_power_window(model, t):
            
            return (
                model.firm_window_start[t]
                <= model.is_firm_power_hour[t]
            )

        self.model.firm_power_window_constraint = pe.Constraint( pe.RangeSet(0, self.number_of_hours - 3), rule=firm_power_window)

        def firm_power_upper(model, t):

            M = pe.value(model.grid_max)

            return (

                model.grid_export[t + 1]
                - model.grid_export[t]

                <= model.firm_tolerance * model.grid_export[t] + M * (1 - model.firm_window_start[t])

        )

        self.model.firm_power_upper_constraint = pe.Constraint( pe.RangeSet(0, self.number_of_hours - 3), rule=firm_power_upper)
