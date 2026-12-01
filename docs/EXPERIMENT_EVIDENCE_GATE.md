# Evidence-Gated SignalGuard Pipeline (`experiment/evidence-gate`)

## Pipeline Modes

Controlled by `SIGNALGUARD_PIPELINE`:

- `legacy` (default): Exact original behaviour (v1 prompts, broad label-to-verdict mapping, Emotion vote in `MetaJudgeAgent._compute_agreement`, LLM Meta-Judge final decision).
- `v2`: Enables neutral v2 prompts (`agents/prompts_v2.py`), explicit `verdict` voting (`manipulation | benign | uncertain`), deterministic quote verification & span-overlap grouping (`agents/verdicts.py`), compact Judge/Meta-Judge inputs, specialist RoBERTa de-anchoring (`SPECIALISTS_SEE_ROBERTA=false`), and the deterministic evidence gate (`agents/gate.py`).

Optional flags:
- `SPECIALISTS_SEE_ROBERTA` (`false` in `v2`, `true` in `legacy`): Controls whether the 8 specialists see RoBERTa's label/confidence in their prompt context.
- `SKIP_AGENTS_OUTSIDE_BAND` (`false` by default): When `true` in `v2`, skips LLM calls if `p_manipulative <= lo` or `>= hi`.
- `LLM_TEMPERATURE` (`0.2` by default): Exposed via env; recommended `0` for deterministic evaluation runs.

## Deterministic Evidence Gate Policy (`agents/gate.py`)

In `v2`, `evaluate_gate()` produces the final decision:
1. **Confident band** (`p_manipulative <= lo` or `>= hi`): RoBERTa stands (`decision_path="roberta_confident"`).
2. **Inside band** `(lo, hi)`:
   - **RESCUE** (RoBERTa negative -> `manipulation`): requires `>= n_rescue` specialists with `verdict="manipulation"` and verified quotes, `>= g_rescue` independent evidence groups, Judge `manipulation` with verified supporting evidence, and Meta-Judge audit not rejecting.
   - **VETO** (RoBERTa positive -> `no_manipulation`): requires `>= m_veto` specialists with explicit `verdict="benign"`, Context Agent not `"suspicious / adversarial"`, Judge `no_manipulation` with a stated benign reading, and Meta-Judge audit not rejecting.
   - Otherwise RoBERTa stands (`decision_path="roberta_stands"`).
3. **Failure handling**: If Judge, Meta-Judge, or too many specialists (`< 3`) fail, the gate falls back to RoBERTa's label with `status="degraded"` and `requires_human_review=True`. A RoBERTa-negative fallback is never marked as "verified clean".

## Calibration & Replay Workflow

1. Cache validation analyses (requires approval before API calls):
   ```powershell
   $env:SIGNALGUARD_PIPELINE="v2"
   $env:LLM_TEMPERATURE="0"
   python evaluation/run_pipeline_eval.py --input-csv ../SignalGuard_Retraining/dataset/validation.csv --output-jsonl evaluation/results/v2_validation.jsonl --limit 100 --seed 42
   ```
2. Calibrate and freeze `config/gate_params.json` (zero API calls):
   ```powershell
   python evaluation/calibrate_gate.py --validation-jsonl evaluation/results/v2_validation.jsonl --validation-csv ../SignalGuard_Retraining/dataset/validation.csv
   ```
3. Replay on cached data with zero API calls:
   ```powershell
   python evaluation/replay_gate.py --input-jsonl evaluation/results/v2_validation.jsonl
   ```

## Success Criteria & Known Limitations

- **Success criteria**: Pipeline FPR no worse than RoBERTa's (within `+2` percentage points on validation) and accuracy not significantly lower on a paired test (McNemar exact + paired bootstrap 95% CI). If not met, `calibrate_gate.py` freezes a no-override gate (`allow_override=false`).
- **Known limitations**:
  - The 8 specialists share one LLM (`openai/gpt-oss-120b`) and one input; their agreement is NOT independent evidence.
  - Default thresholds in `config/gate_params.json` (`lo=0.10, hi=0.90, n_rescue=4, g_rescue=2, m_veto=4`) are provisional and uncalibrated until `calibrate_gate.py` is run on cached validation data.
  - `ai_models/roberta/model.safetensors` is a Git LFS pointer in this workspace, so local RoBERTa inference cannot run without fetching LFS weights.
