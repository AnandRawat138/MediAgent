#!/usr/bin/env bash
# Clinical experiments, primary cohort first so the key result exists early. All steps resume.
cd "$(dirname "$0")"
PY=../.venv/Scripts/python
export HF_HUB_DISABLE_SYMLINKS_WARNING=1
run() { echo "=== $1 $2 $3 $4 $(date +%H:%M:%S)"; "$PY" "$@" 2>&1 | grep -v -E "fitz|warnings.warn|FutureWarning"; }
SUB=../data/processed/test_subset_400.csv
[ -f ../results/clinical/ktas/biobert_test.csv ] || run e03_biobert.py ktas
[ -f ../results/clinical/biobert_test.csv ] || run e03_biobert.py iu
run e04_llm.py --cohort ktas --config fewshot_schema
run e04_llm.py --cohort ktas --config zeroshot_schema
run e04_llm.py --cohort ktas --config fewshot_freeform
run e04_llm.py --cohort iu --config fewshot_schema --subset $SUB
run e04_llm.py --cohort iu --config zeroshot_schema --subset $SUB
run e06_ocr.py
run e05_analyze_clinical.py
echo "=== clinical experiments finished $(date +%H:%M:%S)"
