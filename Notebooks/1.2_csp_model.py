# INPUTS: Weather, CSP capacity, solar multiple, TES size, receiver/solar-field parameters
# OUTPUTS: Candidate hourly CSP thermal availability, TES and power-cycle parameters


# to include a parallel electric heater “is_parallel_htr", "heater_mult", "heater_efficiency"
# ATTENTION: heater present in the pySAM model but dispatch chose by Pyomo

# structure of output: # return all this output with this names since I use them in the dispatch optimization

csp_output = {
    "hourly": pd.DataFrame({
        "t": ...,
        "local_hour": ...,
        "receiver_thermal_estimate_mwt": ...
    }),

    "parameters": {
        "csp_capacity_mwe": ...,
        "csp_cycle_design_mwt": ...,
        "cycle_efficiency_gross": ...,
        "solar_multiple": ...,

        "tes_capacity_mwht": ...,
        "tes_charge_max_mwt": ...,
        "tes_discharge_max_mwt": ...,
        "tes_charge_efficiency": ...,
        "tes_discharge_efficiency": ...,
        "tes_initial_soc_mwht": ...,
        "tes_design_thermal_loss_mwt": ...
    }
}