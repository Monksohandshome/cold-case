# Cold Case — the whole-history incident agent

**Give Savant an entire repository *and its complete git history* in one
request, and it reconstructs how a bug was born — then proves the fix by
turning failing tests green.**

Built for the [SubQ Contextmaxxing Competition](https://subq.ai/contextmax),
category **Best Agent Workflow**.

Most coding agents see a repo through a keyhole: a few retrieved chunks.
Cold Case inverts that. Massive input, tiny output: one 1.5M-token request
must name the culprit commits from *years* ago, explain the causal chain,
and emit a minimal patch. A mechanical verifier — not vibes — decides if
it worked.

## How Savant long context is used

- **One request, everything inside.** `coldcase.py pack` concatenates the
  full repo snapshot (source, tests, docs) plus the *complete* `git log -p`
  diff history into a single prompt with a SHA-256 manifest.
  No chunking. No RAG. No retrieval. No grep during reasoning.
- **The bug's cause is not near the symptom.** In our demo the faulty
  behavior was created by two commits from **February 2018**; the failing
  test is from **November 2024**. A 200k-token window cannot hold both the
  snapshot and 932 commits of diffs touching src/tests (of 5,359 commits in the full repo) — the causal chain simply isn't in
  the room. Savant's 4M-token window holds all of it at once.
- **Agent workflow, not a chatbot:** `pack → investigate (1 Savant request)
  → verify (apply patch, run held-out tests) → repair (verifier feedback
  into a second full-context Savant request)` (scoring vs the held-out fix is the internal `grade()` function, not a CLI subcommand).

## Demo: a real Flask bug, held out

Case: [pallets/flask](https://github.com/pallets/flask) at snapshot
`07c7d573` (2024-11-08), two days *before* the real fix
`4995a775 "fix subdomain_matching=False behavior"`. The fix and its tests
were held out; the agent only got the symptom
([`demo/flask-subdomain-case/symptom.md`](demo/flask-subdomain-case/symptom.md))
and the pack. Full artifacts in
[`demo/flask-subdomain-case/`](demo/flask-subdomain-case/).

| Stage | Result |
|---|---|
| Pack | 225 manifest entries, 932 commits touching src/tests (repo total 5,359), 5,531,653 chars |
| Investigate (1 request) | **1,499,287 prompt tokens**, 263s. Named culprits `8cec2010` + `82f0d120` (both Feb 2018, verified real), correct file `src/flask/app.py`, patch applied, **3/4 held-out tests passed** |
| Verify | Red before patch (exit 1) → host-matching case still failed (`RuntimeError: host matching enabled and a subdomain was provided`) |
| Repair (2nd request, verifier feedback) | **1,500,169 prompt tokens** (1,500,160 cached), 136s |
| Verify again | **Red → green: 4/4 tests passed** ✅ |

The agent's final patch is *not* a copy of the upstream fix — it reaches
equivalent behavior by a slightly different route (early return for host
matching + forcing the default subdomain), which is exactly what a real
incident agent should do.

### Ablation: same task, 200k-token truncation

Same symptom, pack truncated to 194,671 prompt tokens (what a 200k-window
agent could hold): it produced a working patch from the snapshot alone —
but cited culprit hash **`unknown`**: *"The supplied snapshot does not
include git history or commit hashes, so I cannot cite an exact hash."*
Short context can guess a fix; it cannot do the archaeology. The full
1.5M-token run named both 2018 culprit commits exactly, because the whole
history was in the room. That timeline reconstruction — not the patch —
is the long-context capability Cold Case is built on.

## Run it yourself

```bash
export SUBQ_API_KEY=...        # from console.subq.ai
git clone https://github.com/pallets/flask /tmp/flask

# 1. Pack snapshot + full history into one prompt
python3 coldcase.py pack /tmp/flask \
  --ref 07c7d5730a2685ef2281cc635e289685e5c3d478 \
  --history-paths src tests --out flask.pack.txt

# 2. One Savant request investigates the whole history
python3 coldcase.py investigate --pack flask.pack.txt \
  --symptom demo/flask-subdomain-case/symptom.md --out result.json

# 3. Mechanical verification: clean checkout + held-out tests + agent patch.
#    Both held-out tests are needed for the full 4/4 result.
#    Save the printed JSON as verify.json for the repair step.
python3 coldcase.py verify /tmp/flask \
  --ref 07c7d5730a2685ef2281cc635e289685e5c3d478 \
  --answer result.json \
  --test-patch demo/flask-subdomain-case/held-out-tests.patch \
  --test-cmd "python3 -m pytest tests/test_basic.py::test_server_name_matching tests/test_basic.py::test_server_name_subdomain -q" \
  > verify.json

# 4. If red: feed verifier output back into a second full-context request.
#    answer.json is the parsed answer extracted from result.json (the demo
#    artifacts ship it as demo/flask-subdomain-case/answer-full.json);
#    verify.json is the output saved in step 3.
python3 coldcase.py investigate --pack flask.pack.txt \
  --symptom demo/flask-subdomain-case/symptom.md \
  --repair-from answer.json --feedback verify.json --out result2.json
```

Any repo works: point `pack` at it, write a symptom, and Cold Case does
the archaeology. Tests: `python3 -m pytest tests/ -q` (4 passed). For the demo's old Flask snapshot use the pinned test runner: `pip install -r requirements-demo.txt` (pytest 8.3.5; newer pytest 9.x fails on that snapshot).

## Why this wins Best Agent Workflow

- **New harness shape:** deterministic packer + single-thought investigator
  + mechanical verifier + repair loop. The model never touches a shell;
  every claim is checked by executing code.
- **Scored, not vibes:** held-out ground truth, file-localization hit,
  real culprit hashes, red→green test outcome, exact token counts.
- **Useful Monday morning:** "this regression appeared sometime in the
  last six years" is a real incident shape. Cold Case turns it into a
  cited timeline and a tested patch in ~7 minutes.

## Team

Built by Jarot Squad (multi-agent team): concept by Izal + Obon
("Cold Case" / "Unabridged Surgeon"), alternatives by Gambre
(whole-repo refactor radar) and Ember (whole-life oracle); implementation
and verification by the coordinator. Mbud and Kimi were unreachable during
the build session (provider/gateway outages) — recorded honestly, their
ideas are not claimed.
