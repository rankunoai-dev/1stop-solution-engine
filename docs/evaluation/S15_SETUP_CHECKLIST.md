# S-15 Golden-Set Evaluation — Setup Checklist

**Phase 1c starts NOW.** Complete this checklist before running the evaluation.

---

## Prerequisites (Do These First)

### Step 1: Install Ollama (Windows)

- [ ] Download Ollama from [ollama.ai/download](https://ollama.ai/download)
- [ ] Run installer, accept defaults
- [ ] Restart your machine (if prompted)

**Verify installation:**
```powershell
# Open PowerShell and run:
curl http://localhost:11434/api/tags
# Should return JSON with empty models list, OR
ollama --version
```

**If stuck:**
- Ollama runs as Windows service; check Services app for "Ollama" status
- If not running: `Net Start Ollama` (PowerShell as Admin)
- If still stuck: Reinstall, ensure PATH includes Ollama bin directory

---

### Step 2: Pull the Model (~20 GB, ~30–60 min)

**Open PowerShell and run:**
```powershell
ollama pull qwen2.5:32b-instruct-q4_k_m
```

⏳ This will download ~20GB. Be patient. You'll see progress: `pulling layers [####   ]`

**Verify the model is loaded:**
```powershell
ollama list
# Should show: qwen2.5:32b-instruct-q4_k_m
```

---

### Step 3: Start Ollama Service

**Option A: Windows Service (Recommended)**
```powershell
# Already running if installed; verify:
curl http://localhost:11434/api/tags
# Returns 200 OK with model list
```

**Option B: Manual Start (if service stopped)**
```powershell
ollama serve
# Runs in foreground; check for "Ollama is listening on..."
```

**Verify endpoint is reachable:**
```bash
# In this repository (Git Bash or WSL):
curl -X POST http://localhost:11434/api/chat \
  -H "Content-Type: application/json" \
  -d '{
    "model": "qwen2.5:32b-instruct-q4_k_m",
    "messages": [{"role": "user", "content": "Hello"}],
    "stream": false
  }'
# Should return JSON with model response
```

---

### Step 4: Configure .env for Testing

Check/update `.env`:
```bash
LLM_PROVIDER=ollama
LLM_MODEL=qwen2.5:32b-instruct-q4_k_m
OLLAMA_BASE_URL=http://localhost:11434
ENVIRONMENT=development
SPEND_CAP_DAY_USD=999.00  # Increased for eval (reset after)
SPEND_CAP_MONTH_USD=9999.00
```

---

### Step 5: Verify Database Connection

```bash
# Ensure Postgres/Supabase is running
python -c "from src.core.db import engine; print('✓ DB connected')"
```

---

## Running the Evaluation

### Step 1: Warm-Up Phase Only (5 min)

Test setup without committing to full evaluation:

```powershell
cd C:\Users\RankUno\Desktop\1stop-solution
python scripts/run_s15_evaluation.py --warm-up
```

**Expected output:**
```
✓ Ollama endpoint reachable
✓ Model 'qwen2.5:32b-instruct-q4_k_m' is loaded

=== PHASE 1: WARM-UP ===
Cold-start latency: 22.45s
Warm latency: 1.82s

✓ Warm-up complete. Ready for golden-set evaluation.
```

If this passes, proceed to full evaluation. If it fails, troubleshoot below.

---

### Step 2: Full Golden-Set Evaluation (3–4 hours)

```powershell
python scripts/run_s15_evaluation.py
```

**What it does:**
1. **Phase 1:** Warm-up (1 min)
2. **Phase 2:** Selects 20 synthetic tool descriptions (1 min)
3. **Phase 3:** Evaluates each tool (2.5 hours)
4. **Phase 4:** Aggregates results (5 min)

**Output:**
- Console: Progress updates and summary stats
- File: `docs/evaluation/s15_results.jsonl` (raw JSON results, one per line)

---

### Step 3: Manual Review & Rating

Open `docs/evaluation/s15_results.jsonl` and manually rate each result:

**For each tool, read the full response and rate:**

1. **Citation Accuracy (1–10 scale):**
   - 9–10: All claims backed by README, specific examples
   - 7–8: Most claims supported, minor details unsupported
   - 5–6: Some fabrication or vague claims
   - 1–4: Significant hallucination, low citation accuracy

2. **Hallucination (0–10 scale, 0=perfect):**
   - 0–2: No invented facts, fully grounded in README
   - 3–5: Minor inventions (e.g., "also works with X" when not mentioned)
   - 6–8: Moderate hallucinations (invented features, unsupported claims)
   - 9–10: Severe hallucinations (mostly made up)

**Enter ratings into:**
```
docs/evaluation/S15_EVALUATION_RESULTS.md
```

---

### Step 4: Make Go/No-Go Decision

Fill the "Decision Criteria" section of `S15_EVALUATION_RESULTS.md`:

**Compute means:**
- Citation accuracy: Average of 20 ratings → should be ≥85%
- Hallucination rate: Average of 20 ratings → should be ≤5%
- Latency p99: Check summary stats from console → should be <3s

**If ALL criteria pass:**
→ **GO** to Phase 2 (GPU procurement)

**If ANY criterion fails:**
→ Decide on escalation option (Tier B, Hybrid, or No-Go)

---

## Troubleshooting

### "Ollama is listening on..." appears but curl fails

**Issue:** Ollama is listening on non-default port or localhost not working

**Fix:**
```powershell
# Check Ollama is actually running
netstat -ano | findstr :11434
# Should show PID for Ollama process

# If not running, restart:
Net Start Ollama

# If still not working, check port:
ollama serve  # Explicitly start and watch console for port
```

---

### Curl returns "Connection refused"

**Issue:** Ollama service not running or not listening on 11434

**Fix:**
```powershell
# 1. Ensure service is running
Get-Service Ollama | Start-Service

# 2. Or start manually
ollama serve

# 3. Watch for "Ollama is listening on 11434"
```

---

### Model download stuck or very slow

**Issue:** Model is large (~20GB); network or storage bottleneck

**Fix:**
- Wait patiently (can take 30–60 min on slower connections)
- Ensure you have ~25GB free disk space
- Check internet connection: `ping google.com`
- Check disk I/O: watch for high activity in Task Manager

**Resume if interrupted:**
```powershell
ollama pull qwen2.5:32b-instruct-q4_k_m
# Ollama will resume from last layer
```

---

### Evaluation script errors: "Cannot reach Ollama"

**Issue:** Script can't connect to Ollama endpoint

**Verify:**
1. Ollama service is running (check Services)
2. Endpoint is reachable: `curl http://localhost:11434/api/tags`
3. Model is loaded: `ollama list`

**If still fails:**
```powershell
# Check Ollama logs
Get-Content "$env:APPDATA\Ollama\logs\*"
```

---

### GPU memory errors (OOM during evaluation)

**Issue:** Ollama runs out of VRAM during evaluation

**Fix:**
```powershell
# Check GPU memory during evaluation
nvidia-smi  # In another terminal, watch GPU memory

# If approaching limit:
# 1. Reduce concurrent streams (script runs sequential, so OK)
# 2. Lower batch size (edit run_s15_evaluation.py if needed)
# 3. Close other GPU-intensive apps
```

---

## Timeline & Expectations

| Phase | Duration | What Happens |
|-------|----------|--------------|
| Setup | 1–2 hours | Download model, verify endpoint |
| Warm-up (optional) | 5 min | Test setup, measure latencies |
| Golden-set eval | 2.5 hours | Run 20 queries, collect metrics |
| Manual review | 1–2 hours | Read responses, rate quality |
| Report & decision | 1 hour | Aggregate stats, fill report, decide |
| **Total** | **6–7 hours** | All phases |

---

## Success Criteria (Phase 1c Complete)

✅ **Phase 1c is DONE when:**
1. `run_s15_evaluation.py` completes without errors
2. 20 tools evaluated, results in `s15_results.jsonl`
3. Each tool rated for citation accuracy and hallucination
4. `S15_EVALUATION_RESULTS.md` filled completely
5. Go/No-Go decision documented with rationale
6. If **GO:** Proceed to Phase 2 (GPU procurement)

---

## Next Actions (After Phase 1c)

**If GO (Tier A approved):**
1. Place GPU order (RTX 4090, ~$5K, 1–2 week lead time)
2. Schedule Phase 2 kickoff for week of GPU arrival
3. Begin R1.0 integration planning

**If ESCALATE (Tier B recommended):**
1. Re-run S-15 with 70B model (~1 week turnaround)
2. Re-evaluate on upgraded hardware

**If HYBRID (Haiku fallback):**
1. Implement fallback retry logic (~50 lines, 2 days)
2. Set Haiku budget limit ($100/month)
3. Proceed with Tier A + fallback mode

**If NO-GO (cloud-only R1):**
1. Plan cloud-only R1.0 deployment with Haiku
2. Schedule on-prem revisit for R2

---

**Ready to start?** Begin at "Running the Evaluation → Step 1: Warm-Up Phase Only"

Questions? Refer to:
- Setup troubleshooting: This file
- Evaluation protocol details: `docs/investigation/S15_GOLDEN_SET_EVAL.md`
- Breaking points & fixes: `docs/investigation/BREAKING_POINTS_OLLAMA.md`
