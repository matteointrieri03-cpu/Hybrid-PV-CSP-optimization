import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUNNER_PATH = ROOT / "Notebooks" / "3.1_scenario_runner.py"

spec = importlib.util.spec_from_file_location(
    "scenario_runner", RUNNER_PATH
)
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)

scenarios = runner.generate_scenarios()
ids = [s["scenario_id"] for s in scenarios]
expected = [f"S{i:03d}" for i in range(1, 93)]

if ids != expected:
    raise RuntimeError(
        f"Expected scenarios S001-S092; found {len(ids)}: {ids}"
    )

print("=" * 60, flush=True)
print("FULL ANNUAL OPTIMIZATION - SAM V2", flush=True)
print("Scenarios: S001-S092", flush=True)
print("Simulation: 8760 hours", flush=True)
print("Financial calculations: enabled", flush=True)
print("=" * 60, flush=True)

results = runner.run_batch(
    scenarios=scenarios,
    test_hours=None,
    finances=True,
    solver_name="gurobi",
    run_name="annual_92_scenarios"
)

print("\nFINAL RESULTS", flush=True)
print(results["status"].value_counts(), flush=True)

if len(results) != 92 or not results["status"].eq("optimal").all():
    raise SystemExit("One or more scenarios failed.")

print("ALL 92 SCENARIOS COMPLETED", flush=True)
