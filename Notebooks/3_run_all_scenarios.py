import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RUNNER_FILE = ROOT / "3.1_scenario_runner.py"

spec = importlib.util.spec_from_file_location(
    "scenario_runner", RUNNER_FILE
)
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)

# Generate all scenarios
scenarios = runner.generate_scenarios()

print(f"Total scenarios: {len(scenarios)}", flush=True)

# Full-year optimization + financial evaluation
results = runner.run_batch(
    scenarios=scenarios,
    test_hours=None,
    finances=True,
    solver_name="gurobi",
    run_name="annual_92_scenarios"
)

print("\nOptimization completed.", flush=True)
print(results[["scenario_id", "status"]].to_string(index=False))
