#!/usr/bin/env bash
# Run from the project root: bash prepare_net_rerun.sh
# Moves (never deletes) old Outputs and two obsolete batch scripts into a dated backup.
set -euo pipefail

if [[ ! -d Inputs || ! -d Notebooks ]]; then
  echo 'ERROR: Run from Hybrid-PV-CSP-optimization repository root.' >&2
  exit 1
fi

if pgrep -u "$USER" -f '[p]ython.*(3_run_all_scenarios_clean|3_resume_S004_S092|3_run_net_92)' >/dev/null; then
  echo 'ERROR: A scenario run appears active. Stop/finish it BEFORE moving Outputs.' >&2
  exit 1
fi

mkdir -p Outputs/_archive
stamp="$(date +%Y%m%d_%H%M%S)"
backup="Outputs/_archive/before_net_${stamp}"
mkdir -p "$backup/old_outputs" "$backup/old_scripts" "$backup/model_versions"

echo 'Archiving prior Outputs content:'
find Outputs -mindepth 1 -maxdepth 1 ! -name '_archive' -print \
  -exec mv -t "$backup/old_outputs" -- {} +

echo 'Archiving obsolete runner scripts (not model files):'
for name in 3_resume_S004_S092.py 3_run_all_scenarios_clean.py; do
  if [[ -f "Notebooks/$name" ]]; then
    mv -v -- "Notebooks/$name" "$backup/old_scripts/$name"
  fi
done

echo 'Saving current model modules before any notebook-to-script conversion:'
for name in 1.1_pv_model.py 1.2_csp_model.py 2.1_dispatch_model.py \
            2.2_financial_model.py 3.1_scenario_runner.py 4.1_economic_report.py; do
  if [[ -f "Notebooks/$name" ]]; then
    cp -p -- "Notebooks/$name" "$backup/model_versions/$name"
  fi
done

printf '\nBACKUP DIRECTORY: %s\n' "$backup"
echo "No prior output data was deleted. Never move Outputs/_archive into itself."
