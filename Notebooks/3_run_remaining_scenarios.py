
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RUNNER_FILE = ROOT / "3.1_scenario_runner.py"

spec = importlib.util.spec_from_file_location(
    "scenario_runner", RUNNER_FILE
)
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)

# Generate the original 92 configurations
scenarios = runner.generate_scenarios()

assert len(scenarios) == 92, (
    f"Expected 92 scenarios, found {len(scenarios)}"
)

# Run only S032 to S092
remaining = [
    config for config in scenarios
    if int(config["scenario_id"][1:]) >= 32
]

print(f"Remaining scenarios: {len(remaining)}")
print(f"First: {remaining[0]['scenario_id']}")
print(f"Last:  {remaining[-1]['scenario_id']}")

results = runner.run_batch(
    scenarios=remaining,
    test_hours=None,
    finances=True,
    solver_name="gurobi",
    run_name="annual_remaining_S032_S092"
)

print(results["status"].value_counts())
