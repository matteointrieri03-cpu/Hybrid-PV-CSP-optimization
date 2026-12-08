import importlib.util
from pathlib import Path

root = Path(__file__).resolve().parent
runner_path = root / "3.1_scenario_runner.py"

spec = importlib.util.spec_from_file_location(
    "scenario_runner", runner_path
)

runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)

all_scenarios = runner.generate_scenarios()

assert [s["scenario_id"] for s in all_scenarios] == [
    f"S{i:03d}" for i in range(1, 93)
]

# Skip S001, S002, S003
remaining = all_scenarios[3:]

print("=" * 60, flush=True)
print("RESUMING FULL ANNUAL OPTIMIZATION", flush=True)
print("Previous completed scenarios: S001-S003", flush=True)
print("Restarting at: S004", flush=True)
print(f"Remaining scenarios: {len(remaining)}", flush=True)
print("=" * 60, flush=True)

results = runner.run_batch(
    scenarios=remaining,
    test_hours=None,
    finances=True,
    solver_name="gurobi",
    run_name="annual_resume_S004_S092"
)

print(results["status"].value_counts())

if not results["status"].eq("optimal").all():
    raise SystemExit("Some scenarios failed.")

print("ALL REMAINING SCENARIOS COMPLETED", flush=True)
