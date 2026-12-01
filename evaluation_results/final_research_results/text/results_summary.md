# SignalGuard text evaluation - research summary

## Method

This comparison uses the **same 50 seed-42 samples** from the exported held-out test split for RoBERTa, Judge, and Meta-Judge. It is stratified: **25 non-manipulative (label 0)** and **25 manipulative (label 1)**. The selected text, source rows, and labels were validated against `test.csv`; its SHA-256 matches the original evaluation record. All 50 saved orchestration records completed successfully with valid predictions for all three stages and no failures, incomplete or degraded rows. Manipulative is the positive class.

RoBERTa predictions were reused from the original orchestration records; no inference was rerun. They were cross-checked against existing saved predictions from the separate 298-sample standalone RoBERTa evaluation: **50/50 matched**. The separate evaluation remains unchanged. No extension samples were included and no Groq/API calls were made.

## Results

| Stage | Accuracy | Precision | Recall | F1-score |
|---|---:|---:|---:|---:|
| RoBERTa | 88.00% | 91.30% | 84.00% | 87.50% |
| Judge | 70.00% | 63.16% | 96.00% | 76.19% |
| Meta-Judge | 70.00% | 64.71% | 88.00% | 74.58% |

On these 50 samples, RoBERTa has higher accuracy and F1 than both Judge stages. Judge has the highest recall. These are descriptive trade-offs on this subset, not evidence of general improvement.

## Limitations

The three-stage comparison covers 50 stratified examples, not the full 298-row test split for all stages. Results can be sensitive to sample composition; no confidence intervals, repeated orchestration runs, or significance tests are included. Treat these scores as a small-sample comparison, not a broad estimate of deployment performance. The separate standalone RoBERTa metrics on all 298 test samples are not combined here.
