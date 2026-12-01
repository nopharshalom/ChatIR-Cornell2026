# Reproducing the Section 6 figures

From the repository root, use a Python environment with Matplotlib:

```sh
python3 -m venv .venv-figures
.venv-figures/bin/python -m pip install matplotlib
.venv-figures/bin/python scripts/plot_section6.py --output-dir section6-figures
```

The command writes the four report PDFs for the main comparison, MMR weights, questioner inputs, and enriched-caption selector. It reads committed JSON records. It requires no image downloads, checkpoints, or GPU. The published figure appearance was checked with Python 3.9.7, Matplotlib 3.5.1, and NumPy 1.20.3. Later plotting-library releases can change font metrics and spacing.

## Cohort and metric

The [400-dialogue manifest](results/matan-questioner-400/plan.json) gives each target image, initial caption, and dialogue ID in two groups of 200. The [plotting script](../../scripts/plot_section6.py) maps the 13 configurations to their archived result folders and selects exactly these IDs. Some folders also contain other dialogues. The script checks target identity, initial caption, and starting rank before counting hits.

For each round from 0 to 10, cumulative Hits@10 is the percentage of those 400 dialogues in which the target entered the top ten at least once through that round. As a check, at round 3 the counts for vanilla PlugIR, current-query MMR 0.85, and MMR 0.85 plus enriched-caption selection are 349, 360, and 362. At round 10 they are 376, 376, and 378.

## Generating new dialogue records

The original model runs used Python 3.11 on Apple Silicon, BLIP on PyTorch MPS, and 4-bit Qwen3.5-9B in a separate MLX environment. The [baseline notebook and environment instructions](../2026-11-plugir/plugir-overnight-hits10-200/README.md) give both checkpoint revisions, dependency files, and the input bundle. The bundle supplies corpus IDs, captions, embeddings, and the first 200 target photos. The visual runs also need the COCO photos listed in the 50,000-image protocol. See the [repository data setup](../../README.md) and the [archive layout for the two evaluation cohorts](../2026-11-22-plugir/README.md).

The historical runners expect a directory named `ChatIR-Cornell2026` with sibling directories `output/` (archived runs) and `tmp/` (prepared inputs and MLX environment). Several use earlier control or pilot records. For example, in the prepared workspace, `python scripts/run_overnight_question_400.py --check-only` checks the final selector inputs. The inference command is `python scripts/run_overnight_question_400.py --policy pixel_enriched_captions`; it resumes from saved results. The plotting command above was tested using the committed archive. A fresh end-to-end inference run from a clean clone has not been verified.
