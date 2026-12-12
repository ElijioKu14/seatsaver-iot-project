"""Charts for the slides from tests/sim_sweep.json (run device/tests/sim_sweep first).

  python scripts/plot_tuning.py   ->  docs/charts/tuning-release.png, docs/charts/tuning-occupied.png
"""
from __future__ import annotations

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "charts"
SURFACE, INK, MUTED, GRID, ACCENT, DIM = "#faf7f2", "#2b1d14", "#7a6a5e", "#e8ddd2", "#b5693a", "#c9b8a8"


def tradeoff(points, xkey, ykey, label_fmt, chosen, title, xlabel, ylabel, note, path):
    fig, ax = plt.subplots(figsize=(7.2, 4.4), dpi=200)
    fig.patch.set_facecolor(SURFACE)
    ax.set_facecolor(SURFACE)
    xs = [p[xkey] for p in points]
    ys = [p[ykey] for p in points]
    ax.plot(xs, ys, color=DIM, linewidth=2, zorder=1)
    for p in points:
        is_chosen = p is chosen
        ax.scatter([p[xkey]], [p[ykey]], s=110 if is_chosen else 55, color=ACCENT if is_chosen else DIM,
                   edgecolor=SURFACE, linewidth=2, zorder=3)
        txt = label_fmt(p) + ("  ← chosen" if is_chosen else "")
        ax.annotate(txt, (p[xkey], p[ykey]), xytext=(8, 6), textcoords="offset points",
                    fontsize=9.5, color=INK if is_chosen else MUTED, fontweight="bold" if is_chosen else "normal")
    ax.set_title(title, loc="left", fontsize=13, color=INK, fontweight="bold", pad=12)
    ax.set_xlabel(xlabel, fontsize=10, color=MUTED)
    ax.set_ylabel(ylabel, fontsize=10, color=MUTED)
    ax.grid(True, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(GRID)
    ax.tick_params(colors=MUTED, labelsize=9)
    ax.set_ylim(-4, 104)
    ax.set_xlim(0, max(xs) * 1.25)
    fig.text(0.01, 0.01, note, fontsize=8, color=MUTED)
    fig.tight_layout(rect=(0, 0.04, 1, 1))
    fig.savefig(path, facecolor=SURFACE)
    plt.close(fig)


def main() -> None:
    data = json.loads((ROOT / "tests" / "sim_sweep.json").read_text(encoding="utf-8"))
    OUT.mkdir(parents=True, exist_ok=True)
    rel = data["leave_no_items"]
    chosen = next(p for p in rel if p["leave_no_items_min"] == 10)
    tradeoff(rel, "empty_table_blocked_min", "wrongly_released_pct",
             lambda p: f"{p['leave_no_items_min']} min", chosen,
             "Releasing a checked-in table: faster means more wrong releases",
             "Minutes an empty table stays blocked after the customer really left",
             "% of 1–10 min step-outs (no bag) wrongly released",
             f"Simulation, {data['runs']} runs per setting, 15% missed detections. Walk-in tables (no check-in) use 5 min.",
             OUT / "tuning-release.png")
    occ = data["occupy_confirm"]
    chosen = next(p for p in occ if p["occupy_confirm_s"] == 5)
    tradeoff(occ, "sit_to_occupied_s", "walk_past_shown_occupied_pct",
             lambda p: f"{p['occupy_confirm_s']} s", chosen,
             "Marking a table occupied: 5 s stops walk-pasts",
             "Seconds from sitting down to \"occupied\"",
             "% of people walking past shown as occupied",
             f"Simulation, {data['runs']} runs per setting; walk-past = 1–4 s inside the table zone.",
             OUT / "tuning-occupied.png")
    print("charts ->", OUT)


if __name__ == "__main__":
    main()
