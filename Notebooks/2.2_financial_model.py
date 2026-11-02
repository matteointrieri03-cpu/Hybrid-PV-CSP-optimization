# INPUTS: CAPEX/OPEX,hourly dispatch results, financing assumptions
# OUTPUTS: LCOE, lifetime cash flows, minimum X, equity IRR


# possible output structure:

financial_results = {
    "total_capex_usd": ...,
    "annual_opex_usd": ...,
    "lcoe_usd_mwh": ...,
    "minimum_X_usd_mwh": ...,
    "equity_irr": ...,
    "annual_cashflows": ...
}