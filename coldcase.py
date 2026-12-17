#!/usr/bin/env python3
"""Cold Case — whole-history incident agent powered by SubQ Savant.

One agent workflow, four mechanical stages around ONE huge Savant request:

  pack         repo snapshot + full git history (diffs) -> one packed prompt
               with a SHA-256 manifest. No chunking, no RAG, no retrieval.
  investigate  a single Savant request holding the entire pack + the symptom.
               The model must name culprit commit(s), explain the causal
               chain, and emit a minimal unified-diff patch as JSON.
  verify       apply the patch to a clean checkout and run the failing tests.
               Red -> green is the proof; vibes are not accepted.
  grade        score the answer against a held-out ground-truth fix commit:
               file localization, culprit citation, and test outcome.

Auth: set SUBQ_API_KEY (from console.subq.ai). The demo in this repo was run
through a local credential surrogate instead (--auth surrogate:custom.subq),
so no key ever touched disk or chat; public users just use the env var.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

API_BASE = "https://api.subq.ai/v1"
MODEL = "subq-savant-1.4"
TEXT_EXT = {".py", ".rst", ".md", ".txt", ".toml", ".cfg", ".ini", ".js",
            ".ts", ".json", ".yml", ".yaml", ".html", ".css", ".sh"}
SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv", "dist", "build"}


def est_tokens(text: str) -> int:
    return len(text) // 4


def run(cmd, cwd=None, check=True, env=None):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, env=env)
    if check and r.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)} failed: {r.stderr[-500:]}")
    return r


# ---------------------------------------------------------------- pack stage
def pack(repo: Path, ref: str, history_paths: list[str]) -> dict:
    """Snapshot at `ref` + full diff history up to `ref`, one text pack."""
    files = run(["git", "ls-tree", "-r", "--name-only", ref], cwd=repo).stdout.splitlines()
    sections, manifest = [], []
    for rel in files:
        if any(part in SKIP_DIRS for part in Path(rel).parts):
            continue
        if Path(rel).suffix not in TEXT_EXT and Path(rel).name not in {"CHANGES.rst", "LICENSE"}:
            continue
        blob = run(["git", "show", f"{ref}:{rel}"], cwd=repo, check=False)
        if blob.returncode != 0 or "\x00" in blob.stdout:
            continue
        sections.append(f"\n===== FILE {rel} =====\n{blob.stdout}")
        manifest.append({"kind": "file", "path": rel,
                         "sha256": hashlib.sha256(blob.stdout.encode()).hexdigest(),
                         "chars": len(blob.stdout)})
    log_cmd = ["git", "log", "-p", "--reverse", ref, "--"] + history_paths
    history = run(log_cmd, cwd=repo).stdout
    sections.append(f"\n===== GIT HISTORY (full diffs, oldest first, up to {ref}) =====\n{history}")
    manifest.append({"kind": "history", "path": " ".join(history_paths),
                     "sha256": hashlib.sha256(history.encode()).hexdigest(),
                     "chars": len(history)})
    text = "".join(sections)
    commits = run(["git", "rev-list", "--count", ref], cwd=repo).stdout.strip()
    return {"text": text, "manifest": manifest, "ref": ref,
            "commits_in_history": int(commits),
            "chars": len(text), "est_tokens": est_tokens(text)}


PROMPT = """You are Cold Case, a whole-history incident agent. Below is an ENTIRE
repository snapshot plus its COMPLETE git history with diffs, in one context.
No retrieval was done; everything is here. A bug exists at this snapshot.

SYMPTOM (failing test / incident report):
{symptom}

Task, in order:
1. Reconstruct the timeline: which commit(s) introduced the faulty behavior?
   Cite full or short commit hashes exactly as they appear in the history.
2. State the root cause as a causal chain across files/commits.
3. Emit a MINIMAL unified-diff patch (git apply format, paths relative to
   repo root) that fixes the bug without changing unrelated behavior.
   Do not edit tests.

Reply with ONLY a JSON object, no markdown fences:
{{"culprit_commits": [{{"hash": "...", "why": "..."}}],
  "root_cause": "...",
  "files_changed": ["..."],
  "patch": "diff --git a/... b/...\\n...",
  "confidence": 0.0}}

===== PACK START =====
{pack}
===== PACK END =====
"""


def build_prompt(pack_text: str, symptom: str, max_chars: int | None = None) -> str:
    if max_chars:  # ablation: truncate the pack like a short-context agent
        pack_text = pack_text[:max_chars]
    return PROMPT.format(symptom=symptom, pack=pack_text)


REPAIR = """
VERIFIER FEEDBACK: your previous patch was applied to a clean checkout and
the held-out tests still failed:
{feedback}

Your previous answer was:
{previous}

Revise: same JSON format, a corrected minimal patch against the ORIGINAL
snapshot (not on top of your previous patch). Handle every flag combination
in the symptom, including host_matching.
"""


def build_repair_prompt(pack_text, symptom, previous_answer, feedback):
    base = PROMPT.format(symptom=symptom, pack=pack_text)
    return base + REPAIR.format(feedback=feedback, previous=previous_answer)


# ---------------------------------------------------------- investigate stage
def post_chat(payload: dict, auth: str, timeout: int = 900) -> dict:
    req = urllib.request.Request(
        API_BASE + "/chat/completions",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    if auth.startswith("surrogate:"):
        sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
        from dynamic_credentials import add_surrogate_to_request, read_json_response
        add_surrogate_to_request(req, auth.split(":", 1)[1], allowed_hosts=["api.subq.ai"])
        opener = urllib.request.build_opener()
        with opener.open(req, timeout=timeout) as resp:
            return read_json_response(resp)
    key = os.environ.get("SUBQ_API_KEY")
    if not key:
        raise SystemExit("Set SUBQ_API_KEY (console.subq.ai) or use --auth surrogate:<connector>")
    req.add_header("Authorization", f"Bearer {key}")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())


def investigate(prompt: str, auth: str, reasoning: str = "high") -> dict:
    t0 = time.time()
    result = post_chat({"model": MODEL, "reasoning_effort": reasoning,
                        "max_tokens": 16000,
                        "messages": [{"role": "user", "content": prompt}]}, auth)
    result["_wall_seconds"] = round(time.time() - t0, 1)
    return result


def parse_answer(result: dict) -> dict:
    content = result["choices"][0]["message"]["content"] or ""
    content = re.sub(r"^```(?:json)?|```$", "", content.strip(), flags=re.M).strip()
    start, end = content.find("{"), content.rfind("}")
    return json.loads(content[start:end + 1])


# --------------------------------------------------------------- verify stage
def verify(repo: Path, ref: str, patch: str, test_cmd: list[str],
           test_patch: str | None = None) -> dict:
    """Clean checkout at ref (+held-out tests), apply agent patch, run tests."""
    work = Path(f"/tmp/coldcase-verify-{int(time.time())}")
    run(["git", "clone", "--quiet", str(repo), str(work)])
    run(["git", "checkout", "--quiet", ref], cwd=work)
    if test_patch:
        (work / "_tests.patch").write_text(test_patch)
        r = run(["git", "apply", "_tests.patch"], cwd=work, check=False)
        if r.returncode != 0:
            return {"applied_tests": False, "error": r.stderr[-500:]}
    env = {**os.environ, "PYTHONPATH": str(work / "src")}
    before = run(test_cmd, cwd=work, check=False, env=env)
    (work / "_agent.patch").write_text(patch if patch.endswith("\n") else patch + "\n")
    applied = run(["git", "apply", "_agent.patch"], cwd=work, check=False)
    if applied.returncode != 0:
        return {"applied_patch": False, "tests_before_exit": before.returncode,
                "error": applied.stderr[-500:], "workdir": str(work)}
    after = run(test_cmd, cwd=work, check=False, env=env)
    return {"applied_patch": True, "tests_before_exit": before.returncode,
            "tests_after_exit": after.returncode,
            "red_to_green": before.returncode != 0 and after.returncode == 0,
            "tail": (after.stdout + after.stderr)[-800:], "workdir": str(work)}


def grade(answer: dict, truth: dict, verification: dict) -> dict:
    truth_files = set(truth["files_changed"])
    got_files = set(answer.get("files_changed", []))
    cited = [c.get("hash", "") for c in answer.get("culprit_commits", [])]
    return {
        "file_localization_hit": bool(truth_files & got_files),
        "truth_files": sorted(truth_files), "answer_files": sorted(got_files),
        "culprit_cited": cited,
        "red_to_green": verification.get("red_to_green", False),
        "patch_applied": verification.get("applied_patch", False),
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pack"); p.add_argument("repo"); p.add_argument("--ref", default="HEAD")
    p.add_argument("--history-paths", nargs="*", default=["."])
    p.add_argument("--out", required=True)
    i = sub.add_parser("investigate"); i.add_argument("--pack", required=True)
    i.add_argument("--symptom", required=True); i.add_argument("--out", required=True)
    i.add_argument("--auth", default="env"); i.add_argument("--max-chars", type=int)
    i.add_argument("--repair-from"); i.add_argument("--feedback")
    i.add_argument("--reasoning", default="high", choices=["low", "high", "max"])
    v = sub.add_parser("verify"); v.add_argument("repo"); v.add_argument("--ref", required=True)
    v.add_argument("--answer", required=True); v.add_argument("--test-patch")
    v.add_argument("--test-cmd", required=True)
    args = ap.parse_args()

    if args.cmd == "pack":
        packed = pack(Path(args.repo), args.ref, args.history_paths)
        Path(args.out).write_text(packed["text"])
        meta = {k: packed[k] for k in ("ref", "commits_in_history", "chars", "est_tokens")}
        meta["manifest_entries"] = len(packed["manifest"])
        print(json.dumps(meta, indent=2))
    elif args.cmd == "investigate":
        if args.repair_from:
            prompt = build_repair_prompt(
                Path(args.pack).read_text(), Path(args.symptom).read_text(),
                Path(args.repair_from).read_text(), Path(args.feedback).read_text())
        else:
            prompt = build_prompt(Path(args.pack).read_text(),
                                  Path(args.symptom).read_text(), args.max_chars)
        result = investigate(prompt, args.auth, args.reasoning)
        Path(args.out).write_text(json.dumps(result, indent=2))
        print(json.dumps({"usage": result.get("usage"),
                          "wall_seconds": result["_wall_seconds"],
                          "prompt_est_tokens": est_tokens(prompt)}, indent=2))
    elif args.cmd == "verify":
        answer = parse_answer(json.loads(Path(args.answer).read_text()))
        tp = Path(args.test_patch).read_text() if args.test_patch else None
        print(json.dumps(verify(Path(args.repo), args.ref, answer["patch"],
                                args.test_cmd.split(), tp), indent=2))


if __name__ == "__main__":
    main()
