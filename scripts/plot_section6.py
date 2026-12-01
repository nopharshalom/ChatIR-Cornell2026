"""Rebuild the four Section 6 PDFs from the committed dialogue records."""
import argparse
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import PercentFormatter

EXPERIMENTS = Path(__file__).resolve().parents[1] / "experiments"
PAPER = EXPERIMENTS / "2026-11-plugir/plugir-overnight-hits10-200/results"
NOV22 = EXPERIMENTS / "2026-11-22-plugir/results"
NOV28 = EXPERIMENTS / "2026-11-28-plugir/results"
ADDITIONAL = NOV22 / "agentir-overnight-200-300"
SELECTOR = NOV28 / "overnight-question-400/pixel_enriched_captions"
MANIFEST = NOV28 / "matan-questioner-400/plan.json"
ROUNDS = range(11)
STYLES = [
    ("#3e4951", "-", "o"),
    ("#0073a5", "--", "s"),
    ("#ba581f", "-.", "^"),
    ("#00765a", "-", "D"),
    ("#8b4289", "-", "o"),
]


def load_curves():
    cohorts = json.loads(MANIFEST.read_text())["cohorts"]
    tasks = {task["qid"]: task for group in cohorts.values() for task in group}
    if (
        sorted(map(len, cohorts.values())) != [200, 200]
        or len(tasks) != 400
        or len({t["img"] for t in tasks.values()}) != 400
    ):
        raise ValueError("Expected two disjoint cohorts of 200 targets.")
    sources = {
        "vanilla": [PAPER / "vanilla", ADDITIONAL / "vanilla"],
        "rrf": [PAPER / "s2_history_pool", ADDITIONAL / "s2_history_pool"],
        "mmr70": [PAPER / "new_runs/s3_current_mmr", ADDITIONAL / "s3_current_mmr"],
        "mmr85": [
            NOV22 / "paper-original200-mmr85-and-caption/current_mmr85",
            NOV22 / "agentir-mmr-history-visual-200/mmr85",
        ],
        "rrf_mmr": [NOV28 / "mmr85-s2-history-400/current_mmr85_s2_history"],
        "vanilla_images": [NOV28 / "matan-images-only-400/2.2a_vanilla_images_only_5"],
        "vanilla_both": [NOV28 / "matan-questioner-400/2.2b_vanilla_images_captions_5"],
        "mmr85_images": [NOV28 / "matan-mmr-visual-400/2.2c_mmr85_images_only_5"],
        "mmr85_both": [NOV28 / "matan-mmr-visual-400/2.2d_mmr85_images_captions_5"],
        "vanilla_enriched": [NOV28 / "candidate-caption-enrichment/vanilla_pixels"],
        "mmr85_enriched": [NOV28 / "candidate-caption-enrichment/mmr85_pixels"],
        "vanilla_selector": [SELECTOR / "vanilla"],
        "mmr85_selector": [SELECTOR / "mmr85"],
    }
    curves = {}
    initial = {}
    for arm, folders in sources.items():
        first_hit = {}
        for folder in folders:
            for file in (folder / "dialogues").glob("*.json"):
                qid = int(file.stem)
                if qid not in tasks:
                    continue
                row = json.loads(file.read_text())
                ranks = row["ranks"]
                identity = (row["qid"], row["target"], row["queries"][0])
                if identity != (qid, tasks[qid]["img"], tasks[qid]["caption"]):
                    raise ValueError(f"Mismatched dialogue: {file}")
                if not ranks or ranks[0] != initial.setdefault(qid, ranks[0]):
                    raise ValueError(f"Mismatched starting rank: {file}")
                hit = next((r for r, rank in enumerate(ranks[:11]) if rank <= 10), 11)
                if hit == 11 and len(ranks) < 11:
                    raise ValueError(f"Incomplete dialogue: {file}")
                if qid in first_hit and first_hit[qid] != hit:
                    raise ValueError(f"Conflicting first hit: {file}")
                first_hit[qid] = hit
        if set(first_hit) != set(tasks):
            raise ValueError(f"{arm}: missing {len(tasks) - len(first_hit)} dialogues")
        curves[arm] = [
            100 * sum(hit <= r for hit in first_hit.values()) / len(tasks)
            for r in ROUNDS
        ]
    return curves


def save(fig, output, name):
    path = output / (name + ".pdf")
    fig.savefig(path)
    plt.close(fig)
    print(path)


def draw_series(ax, values, style, label):
    color, linestyle, marker = STYLES[style]
    ax.plot(
        ROUNDS,
        values,
        label=label,
        color=color,
        ls=linestyle,
        lw=1.35,
        marker=marker,
        ms=3.1,
        markerfacecolor="white",
        mew=0.8,
        clip_on=False,
    )


def setup_axes(ax):
    ax.set(
        xlim=(-0.1, 10.1),
        xticks=range(0, 11, 2),
        xlabel="Dialogue round",
        ylim=(70, 96),
        yticks=range(70, 96, 5),
    )
    ax.yaxis.set_major_formatter(PercentFormatter(100, decimals=0))
    ax.grid(axis="y", lw=0.5, color="#d6dcda")
    ax.set_axisbelow(True)
    ax.tick_params(length=2.5, width=0.55, pad=3)


def render(output, curves):
    plt.rcParams.update(
        {
            "font.family": "DejaVu Sans",
            "font.size": 8.3,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "axes.linewidth": 0.55,
            "pdf.fonttype": 42,
            "axes.labelcolor": "#26363a",
            "xtick.color": "#344449",
            "ytick.color": "#344449",
            "legend.frameon": False,
            "lines.solid_capstyle": "round",
        }
    )
    fig, ax = plt.subplots(figsize=(6.9, 2.9))
    fig.subplots_adjust(left=0.093, right=0.97, top=0.75, bottom=0.165)
    main = [
        ("vanilla", 0, "Vanilla PlugIR"),
        ("rrf", 1, "All-query RRF + k-means"),
        ("rrf_mmr", 2, "All-query RRF + MMR 0.85"),
        ("mmr85", 3, "Current-query MMR 0.85"),
        ("mmr85_selector", 4, "MMR 0.85 + enriched selector"),
    ]
    for key, style, label in main:
        draw_series(ax, curves[key], style, label)
    setup_axes(ax)
    ax.set_ylabel("Cumulative Hits@10")
    fig.legend(
        *ax.get_legend_handles_labels(),
        loc="upper center",
        bbox_to_anchor=(0.53, 0.987),
        ncol=3,
        fontsize=7.6,
        columnspacing=1.2,
        handlelength=2.5,
    )
    save(fig, output, "sec6_1_main_comparison")

    fig, ax = plt.subplots(figsize=(3.4, 2.65))
    fig.subplots_adjust(left=0.195, right=0.965, top=0.78, bottom=0.19)
    for key, style, label in [
        ("vanilla", 0, "PlugIR"),
        ("mmr70", 1, "MMR 0.70"),
        ("mmr85", 3, "MMR 0.85"),
    ]:
        draw_series(ax, curves[key], style, label)
    setup_axes(ax)
    ax.set_ylabel("Cumulative Hits@10")
    fig.legend(
        *ax.get_legend_handles_labels(),
        loc="upper center",
        bbox_to_anchor=(0.52, 0.972),
        ncol=3,
        fontsize=7.8,
        columnspacing=0.9,
        handlelength=1.65,
    )
    save(fig, output, "sec6_2_mmr_weights")

    fig, axes = plt.subplots(1, 2, sharey=True, figsize=(6.9, 2.9))
    fig.subplots_adjust(left=0.096, right=0.974, top=0.73, bottom=0.165, wspace=0.13)
    for ax, arm, title in zip(
        axes, ["vanilla", "mmr85"], ["(a) PlugIR k-means", "(b) Current-query MMR 0.85"]
    ):
        for suffix, style, label in [
            ("", 0, "Original captions"),
            ("_images", 1, "Images only"),
            ("_both", 2, "Images + captions"),
            ("_enriched", 4, "Enriched captions"),
        ]:
            draw_series(ax, curves[arm + suffix], style, label)
        setup_axes(ax)
        ax.set_title(title, fontsize=9.4, pad=7)
    axes[0].set_ylabel("Cumulative Hits@10")
    fig.legend(
        *axes[0].get_legend_handles_labels(),
        loc="upper center",
        bbox_to_anchor=(0.52, 0.991),
        ncol=4,
        fontsize=8.1,
        columnspacing=1.2,
        handlelength=2,
    )
    save(fig, output, "sec6_3_questioner_inputs")

    # The selector figure uses the final four-curve design in the report.
    plt.rcdefaults()
    plt.rcParams.update(
        {
            "font.family": "DejaVu Sans",
            "font.size": 8,
            "pdf.fonttype": 42,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "axes.linewidth": 0.55,
        }
    )
    fig, ax = plt.subplots(figsize=(3.5, 2.75))
    fig.subplots_adjust(left=0.175, right=0.97, top=0.765, bottom=0.175)
    for arm, name, color in [
        ("vanilla", "k-means", "#526372"),
        ("mmr85", "MMR 0.85", "#00765a"),
    ]:
        for suffix, style, marker, label in [
            ("", "-", "o", "standard"),
            ("_selector", "--", "s", "enriched"),
        ]:
            ax.plot(
                ROUNDS,
                curves[arm + suffix],
                label=f"{name}, {label}",
                c=color,
                ls=style,
                marker=marker,
                ms=2.8,
                mew=0.6,
                mfc="white",
                lw=1.25,
            )
    ax.set(
        xlim=(-0.1, 10.1),
        ylim=(70, 96),
        xticks=range(0, 11, 2),
        yticks=range(70, 96, 5),
        xlabel="Dialogue round",
        ylabel="Cumulative Hits@10",
    )
    ax.yaxis.set_major_formatter(PercentFormatter(100, decimals=0))
    ax.grid(axis="y", lw=0.5, color="#d6dcda")
    ax.tick_params(length=2.5, width=0.55)
    fig.legend(
        *ax.get_legend_handles_labels(),
        loc="upper center",
        bbox_to_anchor=(0.535, 1),
        ncol=2,
        frameon=False,
        fontsize=7.3,
        columnspacing=0.9,
        handlelength=2,
    )
    save(fig, output, "sec6_4_enriched_selector")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path("section6-figures"))
    args = parser.parse_args()
    curves = load_curves()
    args.output_dir.mkdir(exist_ok=True, parents=True)
    render(args.output_dir, curves)
