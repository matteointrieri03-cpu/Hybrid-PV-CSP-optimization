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

        if "csp_gross_to_net_factor" not in csp_params:
            raise ValueError(
                "CSP output is missing 'csp_gross_to_net_factor'. "
                "Compute and return it in 1.2_csp_model.py."
            )

        m.csp_gross_to_net_factor = pe.Param(
            initialize=float(csp_params["csp_gross_to_net_factor"])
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

        m.tes_termal_losses = pe.Param(
            initialize=float(csp_params["tes_design_thermal_loss_mwt"])
        )

        # we calculate the loss rate 1/h in a simple way by dividing the total losses by the TES capacity

        m.tes_loss_rate = pe.Param(
            initialize=float(m.tes_termal_losses/m.tes_capacity)
        )
        
        # BESS parameters

        # Nominal energy capacity from scenario configuration (MWh)

        capacity_mwh = float(bess["capacity_mwh"])

        m.bess_capacity = pe.Param(
            initialize=capacity_mwh
        )

        # Maximum charge/discharge C-rate from excel

        c_rate = float(
            bess.get(
                "c_rate",
                c["max_BESS_charging_discharging_power"]
            )
        )

        m.bess_c_rate = pe.Param(
            initialize=c_rate
        )

        # Maximum rated charging and discharging power (MW)
        m.bess_power_max = pe.Param(
            initialize=capacity_mwh * c_rate
        )

        # SoC operating limits (fractions of nominal capacity)
        m.bess_soc_min_fraction = pe.Param(
            initialize=float(c["min_BESS_SoC"])
        )

        m.bess_soc_max_fraction = pe.Param(
            initialize=float(c["max_BESS_SoC"])
        )

        # Round-trip efficiency
        m.bess_rt_efficiency = pe.Param(
            initialize=float(c["BESS_rt_efficiency"])
        )

        # Assuming symmetric charging and discharging efficiencies
        eta = np.sqrt(pe.value(m.bess_rt_efficiency))

        m.bess_eta_charge = pe.Param(
            initialize=float(eta)
        )

        m.bess_eta_discharge = pe.Param(
            initialize=float(eta)
        )

        # Initial SoC (MWh)
        m.bess_initial_soc_fraction = pe.Param(
            initialize=float(c["BESS_initial_SoC"])
        )

        m.bess_initial_soc = pe.Param(
            initialize=capacity_mwh * pe.value(m.bess_initial_soc_fraction)
        )

        # Electric heater efficiency based on scenario configuration

        m.heater_efficiency = pe.Param(
            initialize=float(heater["efficiency"])
        )

        m.heater_power_max = pe.Param(
            initialize=float(heater["power_mwe"])
        )

        # ensuring that the design constraint of minimum 25% of csp installed compared to pv capacity is respected
        
        pv_installed = pe.value(m.pv_capacity_mwac)
        csp_installed = pe.value(m.csp_capacity_mwe)
        total_installed = pv_installed + csp_installed

        if total_installed <= 0:
            raise ValueError("Total installed capacity must be positive.")

        csp_share = csp_installed / pv_installed

        if csp_share < pe.value(m.csp_pv_min_ratio):
            raise ValueError(
                f"CSP installed share is {csp_share:.1%}, "
                f"below the required {pe.value(m.csp_pv_min_ratio):.1%}."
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
            bounds=(
                pe.value(m.bess_capacity) * pe.value(m.bess_soc_min_fraction),
                pe.value(m.bess_capacity) * pe.value(m.bess_soc_max_fraction)
            )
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

        m.firm_start = pe.Var(
            m.T,
            within=pe.Binary
        )

        m.firm_reference_power = pe.Var(
            m.T,
            within=pe.NonNegativeReals,
            bounds=(0, pe.value(m.grid_max))
        )

        # Grid power eligible for firm-power bonus (MW)

        m.firm_bonus_power = pe.Var(
            m.T,
            within=pe.NonNegativeReals,
            bounds=(0, pe.value(m.grid_max))
        )

        # charging and discharging active or not

        m.bess_charging_availability = pe.Var(
            m.T,
            within =pe.Binary
        )


    def define_model(self):

        m = self.model

        def objectiveRule(model):

            # Objective function: maximize tariff-weighted energy exported to the grid

            return sum(
                (model.grid_export[t] * model.tariff_factor[t] * model.dt)
                + (model.firm_bonus *  model.firm_bonus_power[t] * model.dt)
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
        
        m.demand_elec_constraint = pe.Constraint(m.T, rule=PV_export)

        ## CSP ##

        # energy balance from available thermal energy from receiver 

        def receiver_balance(model, t):
            return (
                    model.solar_to_TES[t] 
                    + model.solar_to_cycle[t] 
                    + model.thermal_spill[t] 
                    == model.receiver_thermal_estimate[t]
            )

        # the output from pySAM consideres the available heat at HTF level, so receiver efficiency is already considered

        m.receiver_balance_constraint = pe.Constraint(m.T, rule=receiver_balance)

        # limit on thermal power cycle, depending on design

        def cycle_thermal_limit_rule(model, t):

            return model.cycle_thermal_input[t] <= model.csp_cycle_design_mwt

        m.cycle_thermal_limit_constraint = pe.Constraint(m.T, rule=cycle_thermal_limit_rule)

        # CSP export contraint

        def CSP_export(model, t):
            return (
                    model.csp_export[t] 
                    == model.cycle_thermal_input[t] 
                    * model.csp_cycle_efficiency_gross
                    * model.csp_gross_to_net_factor
            )
        
        m.csp_export_constraint = pe.Constraint(m.T, rule=CSP_export)

        ## Energy balance at grid level

        def grid_balance(model, t):
            return (
                    model.grid_export[t] 
                    == model.pv_export[t] 
                    + model.csp_export[t] 
                    + model.bess_discharge[t]
            )

        m.grid_balance_constraint = pe.Constraint(m.T, rule=grid_balance)

        # identifying start of firm power periods based on consecutive hours of firm power

        # we want to identify the start by looking if it is a firm power hour and the previous hour was not a firm power hour. For the first hour, we only check if it is a firm power hour.  
        
        def firm_power_start_rule(model, t):

            if t == 0:
                return model.firm_start[t] == model.is_firm_power_hour[t] # if is the first hour, firm_start is equal to is_firm_power_hour

            return (
                model.firm_start[t]
                >= model.is_firm_power_hour[t]
                - model.is_firm_power_hour[t-1]
            ) # to start the hour before has to be not firm power hour and the current hour has to be firm power hour    

        m.firm_power_start_constraint = pe.Constraint(m.T, rule=firm_power_start_rule)

        # ensuring that the firm power start is active only at the beginning of a firm power period and not in the middle of it

        def firm_power_start_limit_1_rule(model, t):

            if t == 0:
                return pe.Constraint.Skip # no need to limit the first hour

            return (
                model.firm_start[t]
                <= model.is_firm_power_hour[t] 
            ) # if is_firm_power_hour is 0, firm_start has to be 0. If is_firm_power_hour is 1, firm_start can be 0 or 1
        m.firm_power_start_limit_constraint = pe.Constraint(m.T, rule=firm_power_start_limit_1_rule)

        def firm_power_start_limit_2_rule(model, t):

            if t == 0:
                return pe.Constraint.Skip # no need to limit the first hour

            return (
                model.firm_start[t]
                <= 1 - model.is_firm_power_hour[t-1]
            ) # if the previous hour was firm, it means it is not the first firm hour and then it goes to zero

        m.firm_power_start_limit_2_constraint = pe.Constraint(m.T, rule=firm_power_start_limit_2_rule)

        # when firm power start is active, we want to ensure that the following hours are also firm power hours for at least the minimum consecutive hours defined in the constraints. This is done by summing the is_firm_power_hour variables for the next firm_min_hours and ensuring that it is greater than or equal to firm_min_hours times firm_start.
        
        def firm_power_rule(model, t):

            L = int(pe.value(model.firm_min_hours))

            # Prevent new firm-power periods from starting if fewer than L hours remain in the simulation
            if t + L > self.number_of_hours:
                return model.firm_start[t] == 0

            # Minimum duration of a firm-power period

            return (
                sum(
                    model.is_firm_power_hour[t + i]
                    for i in range(L)
                )
                >= L * model.firm_start[t]
            )

        m.firm_power_constraint = pe.Constraint( m.T,rule=firm_power_rule)

        # creating reference power that is equal to the power of the first firm hour (firm start = 1), if it is not the first hour than is limited only by the max power

        def firm_reference_upper(model, t):

            M = pe.value(model.grid_max)

            return (
                model.firm_reference_power[t] - model.grid_export[t]
                <= M * (1 - model.firm_start[t])
            )

        m.firm_reference_upper_constraint = pe.Constraint(m.T, rule=firm_reference_upper)

        # if it is still in the same range of firm power than the reference has to stay constant

        def firm_reference_lower(model, t):
            
            M = pe.value(model.grid_max)

            return (
                model.firm_reference_power[t] - model.grid_export[t]
                >= -M * (1 - model.firm_start[t])
            )

        m.firm_reference_lower_constraint = pe.Constraint(m.T, rule=firm_reference_lower)   

        def firm_reference_continuity_upper(model, t):

            if t == 0:
                return pe.Constraint.Skip

            M = pe.value(model.grid_max)

            return (
                model.firm_reference_power[t]
                - model.firm_reference_power[t - 1]
                <= M * (
                    1
                    - model.is_firm_power_hour[t]
                    + model.firm_start[t]
                )
            )

        m.firm_reference_continuity_upper = pe.Constraint(m.T,rule=firm_reference_continuity_upper)

        def firm_reference_continuity_lower(model, t):
            
            if t == 0:
                return pe.Constraint.Skip

            M = pe.value(model.grid_max)

            return (
                model.firm_reference_power[t]
                - model.firm_reference_power[t - 1]
                >= -M * (
                    1
                    - model.is_firm_power_hour[t]
                    + model.firm_start[t]
                )
            )

        m.firm_reference_continuity_lower = pe.Constraint(m.T,rule=firm_reference_continuity_lower)

        # to be firm it has to stay in the range of +/- 5 % of the reference power

        def firm_tolerance_upper_rule(model, t):

            M = pe.value(model.grid_max)

            return (
                model.grid_export[t]
                <= (1 + model.firm_tolerance)
                * model.firm_reference_power[t]
                + M * (1 - model.is_firm_power_hour[t])
            )

        m.firm_tolerance_upper_constraint = pe.Constraint(m.T, rule=firm_tolerance_upper_rule)

        def firm_tolerance_lower_rule(model, t):

            M = pe.value(model.grid_max)

            return (
                model.grid_export[t]
                >= (1 - model.firm_tolerance)
                * model.firm_reference_power[t]
                - M * (1 - model.is_firm_power_hour[t])
            )

        m.firm_tolerance_lower_constraint = pe.Constraint( m.T, rule=firm_tolerance_lower_rule)

        # setting firm power at the power at that hour if it is a firm power hour, otherwise it is zero

        def firm_bonus_power_limit_1(model, t):

            return (
                model.firm_bonus_power[t]
                <= model.grid_export[t]
            )

        m.firm_bonus_power_limit_1 = pe.Constraint( m.T, rule=firm_bonus_power_limit_1)

        def firm_bonus_power_limit_2(model, t):

            return (
                model.firm_bonus_power[t]
                <= model.grid_max * model.is_firm_power_hour[t]
            )

        m.firm_bonus_power_limit_2 = pe.Constraint(m.T, rule=firm_bonus_power_limit_2)

        def firm_bonus_power_limit_3(model, t):

            return (
                model.firm_bonus_power[t]
                >= model.grid_export[t]
                - model.grid_max * (1 - model.is_firm_power_hour[t])
            )

        m.firm_bonus_power_limit_3 = pe.Constraint( m.T, rule=firm_bonus_power_limit_3)

        # so the idea is forcing to have the value at that time forcing to be >= and <= of that power, just if is a firm hour

        # constraint of minimum evening production share

        def min_evening_production(model):

            return (
                sum(
                    model.grid_export[t] * model.is_evening[t] * model.dt
                    for t in model.T
                )
                >=
                model.evening_min_share * sum(
                    model.grid_export[t] * model.dt
                    for t in model.T
                )
            )

        m.min_evening_production_constraint = pe.Constraint( rule=min_evening_production)

        # storage constraints

        # initial and final soc

        # BESS energy balance

        def bess_energy_balance_rule(model,t):

            if t == 0:
                return model.bess_soc[t] == model.bess_initial_soc 
            else:
                return model.bess_soc[t] == model.bess_soc[t-1] + (model.bess_charge[t-1] * model.bess_eta_charge - model.bess_discharge[t-1]/model.bess_eta_discharge)*model.dt # so the state of charge at hout t is the result of the charging and discharging at the previous hour, so at hour t is like beginning of hour t

        m.bess_energy_balance_constraint = pe.Constraint(m.T_soc, rule = bess_energy_balance_rule)

        # we ensure that final state corresponds to initial to avoid using energy stored before the study period

        m.bess_final_soc_constraint = pe.Constraint(
            expr=m.bess_soc[self.number_of_hours] == m.bess_initial_soc
        )

        # avoid simultaneous charging and discharging

        def bess_charging_availability_rule(model,t):
        
            M = pe.value(model.bess_power_max)
            
            return model.bess_charge[t]  <=  model.bess_charging_availability[t] * M # if bess_charging_availability is 1, it means that it can charge or not, while if it is 0 it cannot charge

        m.bess_charging_availability_contraint = pe.Constraint( m.T, rule = bess_charging_availability_rule)

        # if it is discharging bess_charging_availability has to equal to 0

        def bess_charging_or_discharging_rule(model,t):

            M = pe.value(model.bess_power_max) 

            return model.bess_discharge[t] <=  M * ( 1 - model.bess_charging_availability[t] ) # if I am discharging the limit has to be M, so bess_charging_availability has to be zero, otherwise if it is not discharging

        m.bess_charging_or_discharging_constraint = pe.Constraint ( m.T, rule = bess_charging_or_discharging_rule)

        # TES

        # TES charging

        def tes_charging_rule(model,t):

            return model.tes_charge[t] == model.solar_to_TES[t] + model.heater_efficiency * model.heater_power[t]
        m.tes_charging_constraint = pe.Constraint ( m.T, rule = tes_charging_rule)


        # energy balance tes, same logic as bess

        def tes_energy_balance_rule(model,t):

            if t == 0:

                return  model.tes_soc[t] == model.tes_initial_soc 

            else:

                return model.tes_soc[t] == model.tes_soc[t-1] + (model.tes_charge[t-1] * model.tes_eta_charge - model.tes_discharge[t-1] / model.tes_eta_discharge - model.tes_loss_rate * model.tes_soc[t-1]) * model.dt 

        m.tes_energy_balance_constraint = pe.Constraint ( m.T_soc, rule = tes_energy_balance_rule ) 

        # final tes state to ensure we are not using in this simulation energy stored before

        m.tes_final_soc_constraint = pe.Constraint(
            expr=m.tes_soc[self.number_of_hours] == m.tes_initial_soc
        )

    # function to run the model
    
    def run_model(self, solver_name="Gurobi", tee=True):

        m = self.model

        # Select the optimization solver
        solver = pe.SolverFactory(solver_name)

        solver.options["Threads"] = 4
        solver.options["MIPGap"] = 0.01  # 1% relative optimality gap

        # Solve the optimization problem
        results = solver.solve(m, tee=tee)

        # Check whether an optimal solution was found

        from pyomo.opt import assert_optimal_termination
        assert_optimal_termination(results)

        print("Optimal solution found!")
        print(f"Objective value: {pe.value(m.objective):,.2f}")

        return results

    # function to extract the results


    def extract_results(self, bess_disabled=False):

        m = self.model

        # Time indices

        T = list(m.T)
        T_soc = list(m.T_soc)

        # Dictionaries to collect results

        hourly_data = {"t": T}
        soc_data = {"t": T_soc}
        scalar_data = {}

        # Extract all Pyomo decision variables 

        for var in m.component_objects(pe.Var, active=True):

            # we divide between scalar data and time series

            if not var.is_indexed():
                scalar_data[var.name] = pe.value(var)
                continue

            indices = list(var.index_set())


            if indices == T:

                values = [
                    pe.value(var[t], exception=False)
                    for t in T
                ]

                missing = [
                    t for t, value in zip(T, values)
                    if value is None
                ]

                if missing:
                    if bess_disabled and var.name.startswith("bess_"):
                        # Disabled battery: unused BESS variables represent zero activity
                        values = [
                            0.0 if value is None else value
                            for value in values
                        ]
                    else:
                        raise ValueError(
                            f"Uninitialized variable {var.name} "
                            f"at timesteps {missing[:10]}. "
                            "Check solver status and model constraints."
            )

                hourly_data[var.name] = values

            elif indices == T_soc:
                soc_data[var.name] = [
                    pe.value(var[t]) for t in T_soc
                ]

            else:
                raise ValueError(
                    f"Unexpected index set for variable {var.name}"
                )

        # useful input parameters and calculated expressions

        hourly_data["local_hour"] = (
            self.pv_output["hourly"]["local_hour"].to_numpy()
        )

        hourly_data["pv_available_mw"] = [
            pe.value(m.pv_available[t]) for t in T
        ]

        hourly_data["receiver_thermal_mwt"] = [
            pe.value(m.receiver_thermal_estimate[t]) for t in T
        ]

        hourly_data["cycle_thermal_input_mwt"] = [
            pe.value(m.cycle_thermal_input[t]) for t in T
        ]

        hourly_data["tariff_factor"] = [
            pe.value(m.tariff_factor[t]) for t in T
        ]

        hourly_data["is_evening"] = [
            pe.value(m.is_evening[t]) for t in T
        ]

        # Convert to DataFrames

        hourly_df = pd.DataFrame(hourly_data)
        soc_df = pd.DataFrame(soc_data)

        # Calculate key performance indicators
        dt = pe.value(m.dt)

        total_export = sum(
            pe.value(m.grid_export[t]) * dt for t in T
        )

        evening_export = sum(
            pe.value(m.grid_export[t])
            * pe.value(m.is_evening[t]) * dt
            for t in T
        )

        summary = {
            "objective_value": pe.value(m.objective),
            "total_export_mwh": total_export,
            "evening_export_mwh": evening_export,
            "evening_share": (
                evening_export / total_export
                if total_export > 0 else 0
            ),
            "firm_bonus_eligible_mwh": sum(
                pe.value(m.firm_bonus_power[t]) * dt
                for t in T
            ),
            "scalar_variables": scalar_data
        }

        # Store results in the class
        
        self.hourly_results = hourly_df
        self.soc_results = soc_df
        self.summary_results = summary

        return hourly_df, soc_df, summary








        


            
