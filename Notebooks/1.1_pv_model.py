# INPUTS: Weather, PV capacity, ac-dc ratio, tracking, tilt, modules, inverter, and other parameters needed
# OUTPUTS: Hourly available PV AC power and PV design parameters

# strcuture of output: # return all this output with this names since I use them in the dispatch optimization

pv_output = {
    "hourly": pd.DataFrame({
        "t": ...,
        "local_hour": ...,
        "pv_available_mw": ...
    }),

    "parameters": {
        "pv_capacity_mwdc": ...,
        "pv_capacity_mwac": ...,
        "tracking_mode": ...
    }
}