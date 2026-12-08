#!/usr/bin/env bash
# Restart the net-CSP optimization one scenario per Python process.
# Run only on a host where the workload is permitted.
set -Eeuo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

for n in $(seq 29 92); do
    printf -v sid 'S%03d' "$n"
    python -u - "$sid" <<'PY'
import sys
import time
import runpy
from pathlib import Path
import pandas as pd

sid = sys.argv[1]
api = runpy.run_path("Notebooks/3_run_net_92.py")
runner = api["load_runner"]()
cases = runner.generate_scenarios()
case = cases[int(sid[1:]) - 1]
assert case["scenario_id"] == sid
base = Path("Outputs/net_annual_92_scenarios")
folder = base / sid

if api["valid_completed"](folder):
    print(f"SKIP {sid}: validated saved result", flush=True)
    sys.exit(0)

print(f"START {sid}", flush=True)
start = time.monotonic()
result = runner.run_scenario(case, test_hours=None,
                             finances=True, solver_name="gurobi_direct")
factor = api["check_net_dispatch"](result)
row = api["save_case"](case, result, folder, runner)
row["seconds"] = round(time.monotonic() - start, 2)
row["net_factor"] = factor

comparison = base / "comparison.csv"
if comparison.exists():
    table = pd.read_csv(comparison)
    if "scenario_id" in table.columns:
        table = table.loc[table["scenario_id"] != sid]
    else:
        table = pd.DataFrame()
    table = pd.concat([table, pd.DataFrame([row])], ignore_index=True)
else:
    table = pd.DataFrame([row])
api["atomic_csv"](table.sort_values("scenario_id"), comparison)
print(f"DONE {sid}: X={row['bidding_price_x']:.3f} USD/MWh; "
      f"factor={factor:.6f}; {row['seconds']} s", flush=True)
PY
done

# Rebuild the comparison table from all 92 saved cases, without re-solving them.
python -u Notebooks/3_run_net_92.py --mode full
