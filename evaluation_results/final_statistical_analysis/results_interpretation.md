# SignalGuard statistical analysis

## Data and methods

Confidence intervals use saved predictions for standalone RoBERTa on the 298-row held-out test set, plus the same 50 stratified samples (25 per class) for standalone RoBERTa and the complete pipeline. Manipulative (label 1) is positive. Accuracy intervals are 95% Wilson score intervals; precision, recall and F1 intervals are 95% stratified percentile-bootstrap intervals (10,000 resamples, seed 42). The pipeline prediction is the saved Meta-Judge final decision. The standalone 50 rows were aligned by source row, text and label.

For the 50-sample paired comparison, pipeline-minus-RoBERTa accuracy difference is -18.00 percentage points (paired bootstrap 95% CI -30.00 to -6.00); exact two-sided McNemar p=0.03516 (discordant: RoBERTa correct/pipeline wrong=12; RoBERTa wrong/pipeline correct=3).

## Historical baseline

The supplied historical confusion matrix has n=1718; majority-class accuracy is 86.44% (1,485/1,718). Historical accuracy is 87.19%, only 0.76 percentage points higher. Specificity is 10.73% and false-positive rate is 89.27%; balanced accuracy is 54.96%. The historical and retrained models used different test datasets, so these results are descriptive and not a paired comparison.

## High-recall threshold experiment

No saved validation probabilities were found. Current deployed RoBERTa was loaded once locally and run on the 298-row validation split only (CPU, batch 16; production tokenizer truncation/padding, max length 512). Threshold 0.16354205 was chosen and recorded using validation data only: among thresholds with recall at least 95%, it maximizes specificity. At threshold 0.50, validation recall/specificity are 79.87%/79.19%; at the selected threshold they are 95.30%/41.61%. Once frozen, it was assessed on the held-out test predictions: default recall/specificity 81.88%/85.23%; selected threshold 94.63%/56.38%. This is a separate experimental operating point; deployed settings and original results are unchanged.

## Ablation feasibility

The negative-emotion vote in Meta-Judge agreement is applied after its LLM final label is produced, so removing only that vote changes agreement/conflict metadata, not the saved classification. A broader emotion-removal ablation cannot be reconstructed from current files because per-sample emotion outputs and full prompt/context responses were not saved. A fresh 50-sample pipeline run would be required for that broader question. No API calls were made. Based on token/latency counters present for only 33 samples, a rough 50-sample estimate is 648,495 tokens and 71.5 minutes; this is an extrapolation, not a quote or guarantee.
