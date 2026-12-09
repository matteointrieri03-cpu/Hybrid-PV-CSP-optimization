"""Net-CSP economic reporting (the same graphs with Sol de Sonora colors).

Copy this file to Notebooks/ and run from project root:
    python Notebooks/4.1_economic_report_net_aligned.py

Reads ONLY Outputs/net_annual_92_scenarios, with all 92 validated, and recalculates
financial metrics from saved hourly dispatch using the existing 2.2_financial_model.py.
Does NOT run PySAM, Gurobi or rewrite scenario dispatch results. Outputs:
    Outputs/net_report_economics/scenarios_X.csv
    Outputs/net_report_economics/financial_results.xlsx
    Outputs/net_report_economics/sensitivity.xlsx
    Outputs/net_report_economics/figures/{capex_breakdown,annual_cash_flow,
                                          sensitivity_tornado,scenarios_pareto}.{pdf,png}
"""
import importlib.util
import json
from pathlib import Path

import numpy as np
import pandas as pd
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from cycler import cycler

# Works both as a .py script and from the accompanying Jupyter notebook.
_script_project_root = (Path(__file__).resolve().parents[1]
                        if "__file__" in globals() else Path.cwd())
ROOT = next((p for p in (Path.cwd(), *Path.cwd().parents, _script_project_root)
             if (p / "Inputs").is_dir() and (p / "Notebooks").is_dir()), None)
if ROOT is None:
    raise FileNotFoundError("Expected project root containing Inputs/ and Notebooks/.")

SOLAR_PALETTE = [
    "#652514", "#B95135", "#C78E36", "#C4702F",
    "#873E2A", "#D18A63", "#956322", "#D9A15A",
    "#A35232", "#E0AA87", "#783F34", "#AB7047",
]

# Same categorical color order and visual style as the analysis notebook.
plt.rcParams.update({
    "axes.prop_cycle": cycler(color=SOLAR_PALETTE),
    "figure.facecolor": "white",
    "axes.facecolor": "white",
    "savefig.facecolor": "white",
    "axes.edgecolor": "#652514",
    "axes.labelcolor": "#0F1116",
    "xtick.color": "#0F1116",
    "ytick.color": "#0F1116",
    "text.color": "#0F1116",
    "grid.color": "#E9CAB2",
    "grid.alpha": 0.45,
    "legend.frameon": False,
    "pdf.fonttype": 42,
})

spec = importlib.util.spec_from_file_location(
    "financial_model", ROOT / "Notebooks" / "2.2_financial_model.py")
financial_model = importlib.util.module_from_spec(spec)
spec.loader.exec_module(financial_model)

# Preserve the original financial-model grouping and plot geometries.
_LABELS = financial_model._LABELS
_COLORS = {
    "CSP": SOLAR_PALETTE[0],
    "PV": SOLAR_PALETTE[1],
    "Site infrastructure": SOLAR_PALETTE[2],
    "Contingency and indirect": SOLAR_PALETTE[3],
    "Storage and heater": SOLAR_PALETTE[4],
}


def make_report_figures(financial, sensitivity, out_dir):
    """Writes capex_breakdown, annual_cash_flow and sensitivity_tornado (.pdf and .png)."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Patch

    out = Path(out_dir); out.mkdir(parents=True, exist_ok=True)
    ink, ink2, grid = "#0F1116", "#0F1116", "#E9CAB2"
    plt.rcParams.update({"font.family": "serif", "font.size": 9, "axes.edgecolor": "#652514",
                         "axes.labelcolor": ink2, "xtick.color": ink2, "ytick.color": ink,
                         "pdf.fonttype": 42})

    def finish(ax, axis):
        ax.grid(axis=axis, color=grid, linewidth=0.6); ax.set_axisbelow(True)
        for side in ("top", "right"):
            ax.spines[side].set_visible(False)

    # 1. CAPEX breakdown
    t = financial["capex_breakdown"]
    t = t[(t["cost_usd"] > 1e3) & t["item"].isin(_LABELS)]
    rows = sorted([(_LABELS[i][0], _LABELS[i][1], c / 1e6) for i, c in zip(t["item"], t["cost_usd"])],
                  key=lambda r: r[2])
    fig, ax = plt.subplots(figsize=(6.3, 0.24 * len(rows) + 0.6))
    ax.barh(range(len(rows)), [r[2] for r in rows], color=[_COLORS[r[1]] for r in rows],
            height=0.72, edgecolor="white")
    for k, r in enumerate(rows):
        ax.text(r[2] + 0.4, k, f"{r[2]:.1f}", va="center", fontsize=8, color=ink2)
    ax.set_yticks(range(len(rows))); ax.set_yticklabels([r[0] for r in rows], fontsize=8.5)
    ax.set_xlabel("Cost (MUSD)"); ax.set_xlim(0, max(r[2] for r in rows) * 1.15)
    finish(ax, "x"); ax.spines["left"].set_visible(False); ax.tick_params(axis="y", length=0)
    groups = [g for g in _COLORS if any(r[1] == g for r in rows)]
    ax.legend(handles=[Patch(color=_COLORS[g], label=f"{g} ({sum(r[2] for r in rows if r[1] == g):.1f})")
                       for g in groups], loc="lower right", frameon=False, fontsize=8)
    fig.tight_layout(); fig.savefig(out / "capex_breakdown.pdf"); fig.savefig(out / "capex_breakdown.png", dpi=200)
    plt.close(fig)

    # 2. Use of the revenue in the first operating year
    cf = financial["annual_cashflows"]; op = cf[cf["phase"] == "operation"].iloc[0]
    rev, opx, intr, prin = (op["revenue_usd"] / 1e6, op["opex_usd"] / 1e6,
                            op["interest_usd"] / 1e6, op["principal_usd"] / 1e6)
    eq = rev - opx - intr - prin
    steps = [("Revenue", rev, 0.0, "#652514"), ("OPEX", -opx, rev, "#B95135"),
             ("Interest", -intr, rev - opx, "#B95135"), ("Principal", -prin, rev - opx - intr, "#B95135"),
             ("To equity", eq, 0.0, "#956322")]
    fig, ax = plt.subplots(figsize=(6.3, 3.0))
    for k, (lab, v, start, col) in enumerate(steps):
        bottom = start if v >= 0 else start + v
        ax.bar(k, abs(v), bottom=bottom, color=col, width=0.6, edgecolor="white")
        ax.text(k, bottom + abs(v) + rev * 0.015, f"{v:.2f}" if k in (0, 4) else f"{v:+.2f}",
                ha="center", fontsize=8.5, color=ink)
    ax.set_xticks(range(len(steps))); ax.set_xticklabels([s[0] for s in steps])
    ax.set_ylabel("MUSD per year"); ax.set_ylim(0, rev * 1.15); finish(ax, "y")
    ax.tick_params(axis="x", length=0)
    ax.legend(handles=[Patch(color="#652514", label="Revenue"), Patch(color="#B95135", label="Payments"),
                       Patch(color="#956322", label="Equity cash flow")], frameon=False, fontsize=8)
    fig.tight_layout(); fig.savefig(out / "annual_cash_flow.pdf"); fig.savefig(out / "annual_cash_flow.png", dpi=200)
    plt.close(fig)

    # 3. Tornado
    base = float(sensitivity.loc[sensitivity["case"] == "Base case", "X_usd_mwh"].iloc[0])
    groups = [g for g in dict.fromkeys(sensitivity["group"]) if g != "Base case"]
    span = {g: (sensitivity.loc[sensitivity["group"] == g, "X_usd_mwh"] - base).abs().max() for g in groups}
    groups = sorted(groups, key=lambda g: span[g])
    fig, ax = plt.subplots(figsize=(6.3, 0.45 * len(groups) + 0.9))
    for k, g in enumerate(groups):
        xs = sensitivity.loc[sensitivity["group"] == g, "X_usd_mwh"].tolist()
        lows = [x for x in xs if x < base]; highs = sorted([x for x in xs if x >= base], reverse=True)
        for x in lows:
            ax.barh(k, x - base, left=base, color="#652514", height=0.6, edgecolor="white")
        for j, x in enumerate(highs):
            ax.barh(k, x - base, left=base, color="#B95135" if j == 0 else "#E9CAB2", height=0.6, edgecolor="white")
        if lows:
            ax.text(min(lows) - 0.5, k, " / ".join(f"{x:.1f}" for x in lows), va="center", ha="right",
                    fontsize=8, color=ink2)
        if highs:
            ax.text(max(highs) + 0.5, k, " / ".join(f"{x:.1f}" for x in sorted(highs)), va="center",
                    fontsize=8, color=ink2)
    ax.axvline(base, color=ink, linewidth=1)
    ax.text(base, len(groups) - 0.35, f"Base case {base:.1f}", ha="center", fontsize=8.5, color=ink)
    ax.set_yticks(range(len(groups))); ax.set_yticklabels(groups, fontsize=8.5)
    lo, hi = sensitivity["X_usd_mwh"].min(), sensitivity["X_usd_mwh"].max()
    ax.set_xlim(lo - 0.12 * (hi - lo) - 3, hi + 0.12 * (hi - lo) + 3); ax.set_ylim(-0.6, len(groups) - 0.1)
    ax.set_xlabel("Minimum base price X (USD/MWh)"); finish(ax, "x")
    ax.spines["left"].set_visible(False); ax.tick_params(axis="y", length=0)
    ax.legend(handles=[Patch(color="#652514", label="Lowers X"), Patch(color="#B95135", label="Raises X")],
              frameon=False, fontsize=8, loc="lower right")
    fig.tight_layout(); fig.savefig(out / "sensitivity_tornado.pdf"); fig.savefig(out / "sensitivity_tornado.png", dpi=200)
    plt.close(fig)
    return out

def make_scenarios_figure(comparison, out_dir, selected=None, y_max=None):
    """X of all scenarios against their annual exported energy, with the Pareto front.

    comparison: table with the columns financial_minimum_X_usd_mwh, financial_total_export_mwh
                (or total_export_mwh) and group, e.g. from recompute_saved_scenarios().
    selected:   scenario_id to highlight (default: the one with the lowest X).
    """
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    out = Path(out_dir); out.mkdir(parents=True, exist_ok=True)
    t = comparison.copy()
    t["X"] = t["financial_minimum_X_usd_mwh"]
    e_col = "financial_total_export_mwh" if "financial_total_export_mwh" in t else "total_export_mwh"
    t["E"] = t[e_col] / 1000
    t = t.dropna(subset=["X", "E"])
    selected = selected or t.loc[t["X"].idxmin(), "scenario_id"]

    plt.rcParams.update({"font.family": "serif", "font.size": 9, "axes.edgecolor": "#652514",
                         "axes.labelcolor": "#0F1116", "pdf.fonttype": 42})
    names = {"sensitivity": "Controlled sweeps", "technology_pairs": "Technology combinations",
             "exploration": "Broader exploration", "module_comparison": "PV module comparisons"}
    colors = ["#652514", "#B95135", "#C78E36", "#C4702F", "#873E2A"]
    order = [g for g in names if g in set(t["group"])] + [g for g in dict.fromkeys(t["group"]) if g not in names]
    fig, ax = plt.subplots(figsize=(6.3, 3.4))
    for k, g in enumerate(order):
        q = t[t["group"] == g]
        ax.scatter(q["E"], q["X"], s=22, color=colors[k % len(colors)], edgecolor="white",
                   linewidth=0.6, label=names.get(g, g), zorder=3)

    # Pareto front: no other scenario has both more energy and a lower X
    front, best = [], np.inf
    for _, r in t.sort_values("E", ascending=False).iterrows():
        if r["X"] < best:
            front.append(r); best = r["X"]
    f = pd.DataFrame(front).sort_values("E")
    ax.plot(f["E"], f["X"], color="#A35232", lw=1.6, zorder=2, label="Pareto front")

    b = t[t["scenario_id"] == selected].iloc[0]
    ax.scatter(b["E"], b["X"], s=90, facecolor="none", edgecolor="#0F1116", lw=1.4, zorder=4)
    ax.annotate(f"{selected} (selected)\n{b['X']:.1f} USD/MWh", (b["E"], b["X"]),
                xytext=(b["E"] - 0.37 * (t["E"].max() - t["E"].min()), b["X"] + 0.25 * (t["X"].max() - t["X"].min())),
                fontsize=8.5, arrowprops=dict(arrowstyle="-", color="#0F1116", lw=0.8))
    ax.set_xlabel("Annual exported energy (GWh)"); ax.set_ylabel("Minimum base price X (USD/MWh)")
    ax.set_ylim(min(60, t["X"].min() - 5), y_max or t["X"].max() * 1.03)
    ax.grid(color="#E9CAB2", lw=0.6); ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    ax.legend(frameon=False, fontsize=8, loc="upper right")
    fig.tight_layout()
    fig.savefig(out / "scenarios_pareto.pdf"); fig.savefig(out / "scenarios_pareto.png", dpi=200)
    plt.close(fig)
    return f[["scenario_id", "E", "X"]].rename(columns={"E": "export_gwh", "X": "X_usd_mwh"})

# Change plotting only. All engineering, economic and scenario calculations
# remain in the unmodified model at Notebooks/2.2_financial_model.py.
financial_model.make_report_figures = make_report_figures
financial_model.make_scenarios_figure = make_scenarios_figure

RUN_FOLDER = ROOT / "Outputs" / "net_annual_92_scenarios"
SELECTED = None  # None = minimum bid X among the new 92 results.


def verify_complete_net_results(folder):
    if not folder.is_dir():
        raise FileNotFoundError(f"Missing net-CSP simulation folder: {folder}")
    expected = {f"S{k:03d}" for k in range(1, 93)}
    folders = {p.name: p for p in folder.iterdir() if p.is_dir() and
               len(p.name) == 4 and p.name.startswith("S") and p.name[1:].isdigit()}
    if set(folders) != expected:
        missing = sorted(expected - set(folders))
        extra = sorted(set(folders) - expected)
        raise RuntimeError(f"Expected 92 scenarios; missing={missing}, extra={extra}")

    for sid, case in sorted(folders.items()):
        required = ("dispatch_hourly.csv.gz", "dispatch_soc.csv.gz", "config.json",
                    "financial_summary.json", "capex_breakdown.csv", "opex_breakdown.csv",
                    "annual_cashflows.csv")
        if any(not (case / f).is_file() or (case / f).stat().st_size == 0 for f in required):
            raise RuntimeError(f"{sid}: incomplete scenario files")
        try:
            saved = json.loads((case / "financial_summary.json").read_text())
            factor = float(saved["csp_parameters"]["csp_gross_to_net_factor"])
            if not np.isfinite(factor) or not 0 < factor <= 1:
                raise ValueError(f"bad gross-to-net factor: {factor}")
            if len(pd.read_csv(case / "dispatch_hourly.csv.gz", usecols=["t"])) != 8760:
                raise ValueError("hourly dispatch does not contain 8760 rows")
            if len(pd.read_csv(case / "dispatch_soc.csv.gz", usecols=["t"])) != 8761:
                raise ValueError("SOC dispatch does not contain 8761 rows")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise RuntimeError(f"{sid}: invalid net-CSP scenario: {exc}") from exc
    print("Validated 92 complete annual net-CSP scenarios.")


def main():
    verify_complete_net_results(RUN_FOLDER)
    fin, sens, table = financial_model.report_outputs(
        [RUN_FOLDER],
        ROOT / "Inputs" / "CAPEX OPEX model CSP-PV MJ2500.xlsx",
        ROOT / "Inputs" / "MJ2500_Tender_Constraints_Config.xlsx",
        out_dir=ROOT / "Outputs" / "net_report_economics",
        selected=SELECTED,
    )
    print("\nFive lowest bids:")
    print(table[["scenario_id", "financial_minimum_X_usd_mwh", "financial_total_export_mwh",
                 "financial_total_capex_usd"]].head().round(2).to_string(index=False))
    print("\nSensitivity of selected design:")
    print(sens[["case", "X_usd_mwh", "min_dscr"]].round(2).to_string(index=False))


if __name__ == "__main__":
    main()
