# Phase 1c Quickstart — Run in 15 Minutes

**For experienced users:** Fast-track setup and evaluation.

---

## TL;DR Setup (5 min)

```powershell
# 1. Download Ollama (if not installed)
# Download from ollama.ai/download, run installer

# 2. Pull model (already done? Skip this)
ollama pull qwen2.5:32b-instruct-q4_k_m

# 3. Start service
Net Start Ollama

# 4. Verify
curl http://localhost:11434/api/tags
# Should return 200 OK with model list

# 5. Warm-up test (5 min)
cd C:\Users\RankUno\Desktop\1stop-solution
python scripts/run_s15_evaluation.py --warm-up
```

If warm-up passes → proceed to full evaluation.

---

## Full Evaluation (3–4 hours)

```powershell
python scripts/run_s15_evaluation.py
```

This runs:
- Phase 1: Warm-up (1 min)
- Phase 2: Golden-set selection (1 min)
- Phase 3: 20 tool evaluations (2.5 hours)
- Phase 4: Analytics (5 min)

**Output:** `docs/evaluation/s15_results.jsonl`

---

## Manual Review (1–2 hours)

1. Open `docs/evaluation/s15_results.jsonl`
2. For each result, read the response and rate:
   - **Citation Accuracy (1–10):** Are claims backed by README?
   - **Hallucination (0–10):** Any invented facts?
3. Enter ratings into `docs/evaluation/S15_EVALUATION_RESULTS.md`

---

## Decision (15 min)

Fill these fields in `S15_EVALUATION_RESULTS.md`:

```markdown
| Citation accuracy mean | ≥85% | ____% | [ ] PASS / [ ] FAIL |
| Hallucination rate mean | ≤5% | ____% | [ ] PASS / [ ] FAIL |
| Response latency p99 | <3s | _____ s | [ ] PASS / [ ] FAIL |
```

**If ALL pass:**
→ **GO** to Phase 2 (order GPU, integrate)

**If ANY fail:**
→ Choose: Tier B, Hybrid, or No-Go

---

## Files Created

| File | Purpose |
|------|---------|
| `scripts/run_s15_evaluation.py` | Automation script |
| `docs/evaluation/s15_results.jsonl` | Raw results (created after run) |
| `docs/evaluation/S15_EVALUATION_RESULTS.md` | Results & decision document |
| `docs/evaluation/S15_SETUP_CHECKLIST.md` | Full setup guide & troubleshooting |

---

## Key Dates

- **Now (Oct 4):** Setup & warm-up test
- **Oct 4–5:** Full evaluation (2.5 hours active time)
- **Oct 5 EOD:** Go/No-Go decision
- **If GO:** Phase 2 starts (GPU procurement)

---

## Common Issues

| Problem | Fix |
|---------|-----|
| "Cannot reach Ollama" | `Net Start Ollama` or `ollama serve` |
| Model not loaded | `ollama pull qwen2.5:32b-instruct-q4_k_m` (wait 30–60 min) |
| Evaluation slow | Normal; model generates at ~20 tokens/sec |
| Out of memory | Close other apps; check `nvidia-smi` |

---

## Support

- Full troubleshooting: `docs/evaluation/S15_SETUP_CHECKLIST.md`
- Evaluation protocol: `docs/investigation/S15_GOLDEN_SET_EVAL.md`
- Breaking points: `docs/investigation/BREAKING_POINTS_OLLAMA.md`

---

**Start now:**
```powershell
python scripts/run_s15_evaluation.py --warm-up
```

Then proceed to full eval when ready. ✨
