# MediAgent

[![DOI](https://zenodo.org/badge/github/1475707124.svg)](https://doi.org/10.5281/zenodo.24630947)

MediAgent is a multi-hospital (multi-tenant) hospital information system with a clinician-gated large language model (LLM) pipeline for clinical documents. This repository holds the system, every experiment and the raw result files for the study *"Where does safety come from? An empirical evaluation of a multi-tenant hospital information system with clinician-gated LLM triage on public data"*.

Every number reported in the study is generated from the files in `results/` by `experiments/e13_macros.py`; no result is typed by hand.

> **Not for clinical use.** MediAgent is a research prototype. The LLM output is advisory and has not been evaluated with clinicians.

## Repository layout

| Path | Contents |
|---|---|
| `backend/` | FastAPI service: tenancy and role-based access control, Lock–Confirm bed reservation, transactional outbox with Redis fan-out, clinical document pipeline (PDF text extraction, Tesseract OCR, local LLM via Ollama, schema validation), read-only FHIR R4B facade. Tests in `backend/tests/`. |
| `frontend/` | React 18 + Vite client with role dashboards and WebSocket notifications. |
| `experiments/` | Data preparation, baselines, LLM runs, system experiments (concurrency, recovery, events, authorisation, load), analysis, figures and result macros. |
| `results/` | Raw outputs and summaries of every experiment, including per-record model outputs. |
| `data/` | Public reference data and derived splits (see *Data* below). |

## Data

Only public, de-identified data are used.

| Dataset | Use | Source | In this repository |
|---|---|---|---|
| KTAS emergency triage records (Moon et al., 2019, *PLoS ONE*, S1 Data, CC BY 4.0) | Primary clinical cohort | Supporting information of the article | `data/raw/ktas/` and derived splits in `data/processed/ktas/` |
| Indiana University chest radiograph reports (Demner-Fushman et al., 2016) | Secondary clinical cohort and OCR sub-study | U.S. National Library of Medicine (Open-i); the CSV used here was obtained from `huggingface.co/datasets/sasi2004/chest-xrays-indiana-university` | **Not redistributed.** Download it as `data/raw/indiana_reports.csv`, then run `experiments/e01_prepare_clinical.py` to rebuild the splits. The labelling rule is in `experiments/labeling.py`. |
| HHS Protect hospital capacity (healthdata.gov, dataset `anag-cw7u`) | Hospitals and beds for the system experiments | Fetched by `experiments/e00_fetch_reference.py` | `data/raw/` |
| FDA National Drug Code directory (openFDA) | Drug identities | Fetched by `experiments/e00_fetch_reference.py` | `data/raw/` |

## Setup

```bash
git clone https://github.com/AnandRawat138/MediAgent.git
cd MediAgent
```

Tested on Windows 11 with Python 3.12, Node 20, Redis 5, k6, Tesseract 5.5 and Ollama 0.40 (NVIDIA RTX 3060, 6 GB).

```bash
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt     # exact versions used: requirements-lock.txt
cd frontend && npm install && cd ..
ollama pull qwen2.5:14b                            # the model used in the study
```

Redis and k6 binaries are expected in `tools/redis/` and `tools/k6/` (not included; download them from their official releases). Tesseract must be on the `PATH`.

Configuration is through environment variables (`backend/mediagent/config.py`). Set `JWT_SECRET` before any use outside a test machine.

## Reproducing the study

```bash
cd experiments
python e00_fetch_reference.py        # public hospital-capacity and drug data
python e01_prepare_clinical.py       # radiology cohort (needs indiana_reports.csv)
python e01b_prepare_ktas.py          # triage cohort
python e02_rule_baseline.py && python e02b_ktas_baselines.py
bash run_ml.sh                       # BioBERT, LLM configurations, OCR, clinical analysis
bash run_system.sh                   # concurrency, recovery, events, load, authorisation
python e12_system_summary.py && python e15_figures.py && python e13_macros.py
```

Each step keeps its result files and resumes if interrupted. `e15_figures.py` draws the figures into `results/figures/`, and `e13_macros.py` writes every reported number as a LaTeX macro to `paper/results_macros.tex` (the manuscript sources themselves are not part of this repository).

## Citation

If you use this code or its results, please cite the archived release:

Agarwal, A., Singh, A. and Rawat, A. (2026) *MediAgent v1.0.0* [software], Zenodo, https://doi.org/10.5281/zenodo.24630948

The concept DOI https://doi.org/10.5281/zenodo.24630947 always resolves to the latest release.

## Licence

Code is released under the MIT licence (`LICENSE`). The datasets keep their original licences.
