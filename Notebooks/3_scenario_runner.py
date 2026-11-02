# INPUTS: Design parameter ranges, weather, financial assumptions
# OUPUTS: Automated results for multiple configurations


# it will generate combinations of design parameters, PV, CSP, TES, BESS, electrical heater PV --> TES, tracking, solar multiple, dc-ac ratio etc.

# it will run pv_model.py and csp_model.py for each configuration and store the outputs in a dataframe

# it will run dispatch_model.py for each configuration and store the outputs in a dataframe

# it will run financial_model.py for each configuration and store the outputs in a dataframe, to calculate minimum viable X

# it will generate plots and tables to visualize the results of the optimization

# code example:


scenario_config = {
    "scenario_id": "S001",

    "pv": {
        "capacity_mwdc": 40.0,
        "dc_ac_ratio": 1.20,
        "tracking_mode": "single_axis"
    },

    "csp": {
        "capacity_mwe": 15.0,
        "solar_multiple": 2.0,
        "tes_hours": 8.0
    },

    "bess": {
        "power_mw": 5.0,
        "capacity_mwh": 20.0,
        "charge_efficiency": 0.95,
        "discharge_efficiency": 0.95,
        "initial_soc_mwh": 0.0
    },

    "electric_heater": {
        "power_mwe": 5.0,
        "efficiency": 0.95
    }
}

# examples of ranges

design_space = {
    "pv_capacity_mwdc": [30, 40, 50],
    "csp_capacity_mwe": [10, 15, 20],
    "tes_hours": [4, 8, 12],

    "bess_power_mw": [0, 5, 10],
    "bess_duration_h": [2, 4],

    "heater_power_mwe": [0, 5, 10],

    "pv_tracking": ["fixed", "single_axis"],
    "solar_multiple": [1, 1.5, 2.0]
}

# possible function structure:


def run_scenario(
    scenario_config,
    constraints_file,
    cost_file,
    weather_file
):
    # 1. Simulate PV
    pv_output = run_pv_simulation(
        scenario_config["pv"],
        weather_file
    )

    # 2. Simulate CSP resource and plant parameters
    csp_output = run_csp_simulation(
        scenario_config["csp"],
        scenario_config["electric_heater"],
        weather_file,
        mode="resource"
    )

    # 3. Optimize hybrid dispatch
    dispatch = DispatchModel()

    dispatch.collect_inputs(
        constraints_file,
        pv_output,
        csp_output,
        scenario_config
    )

    dispatch.populate_parameters()
    dispatch.define_model()
    dispatch.solve_model()

    dispatch_results = dispatch.get_results()

    # 4. Calculate financial performance
    financial_results = evaluate_finances(
        scenario_config,
        dispatch_results,
        csp_output,
        cost_file,
        constraints_file
    )

    return {
        "scenario_id": scenario_config["scenario_id"],
        "config": scenario_config,
        "dispatch": dispatch_results,
        "financial": financial_results
    }
