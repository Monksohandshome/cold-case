import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import coldcase


def make_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    def git(*a):
        subprocess.run(["git", *a], cwd=repo, check=True, capture_output=True)
    git("init", "-q"); git("config", "user.email", "t@t.t"); git("config", "user.name", "t")
    (repo / "app.py").write_text("def f():\n    return 1\n")
    git("add", "."); git("commit", "-qm", "one")
    (repo / "app.py").write_text("def f():\n    return 2\n")
    git("add", "."); git("commit", "-qm", "two breaks f")
    return repo


def test_pack_includes_snapshot_and_history(tmp_path):
    repo = make_repo(tmp_path)
    packed = coldcase.pack(repo, "HEAD", ["."])
    assert "return 2" in packed["text"]          # snapshot
    assert "two breaks f" in packed["text"]      # history diffs
    assert packed["commits_in_history"] == 2
    assert packed["est_tokens"] > 0
    assert all(len(m["sha256"]) == 64 for m in packed["manifest"])


def test_prompt_truncation_ablation():
    prompt = coldcase.build_prompt("x" * 10000, "symptom", max_chars=100)
    assert "x" * 100 in prompt and "x" * 101 not in prompt


def test_parse_answer_strips_fences():
    result = {"choices": [{"message": {"content":
              '```json\n{"patch": "p", "files_changed": ["a.py"]}\n```'}}]}
    assert coldcase.parse_answer(result)["files_changed"] == ["a.py"]


def test_grade():
    answer = {"files_changed": ["src/flask/app.py"],
              "culprit_commits": [{"hash": "abc123"}]}
    truth = {"files_changed": ["src/flask/app.py"]}
    g = coldcase.grade(answer, truth, {"red_to_green": True, "applied_patch": True})
    assert g["file_localization_hit"] and g["red_to_green"]
