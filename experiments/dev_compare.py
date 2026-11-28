import json,glob,numpy as np
from metrics import summarize
for f in sorted(glob.glob('../results/clinical/llm_*dev*n100.jsonl')):
    r=[json.loads(l) for l in open(f,encoding='utf8')]
    s=summarize([x['label'] for x in r],[x['pred'] for x in r],n_boot=1)
    print(f.split('llm_')[1],'n',s['n'],'acc',round(s['accuracy'],3),'mF1',round(s['macro_f1'],3),'qk',round(s['kappa_quadratic'],3),'fail',s['n_failed'],'medS',round(float(np.median([x['latency_s'] for x in r])),1),s['confusion_matrix_failed_first'])
