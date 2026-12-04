"""Run every hidden case alone, save partial credit and the worker's files, exit 0 only if all pass."""
import importlib, json, os, pathlib, shutil, subprocess, sys
here = pathlib.Path.cwd()
sys.path.insert(0, str(here))
if len(sys.argv) > 1:
    getattr(importlib.import_module("hidden_cases"), sys.argv[1])()
    sys.exit(0)
import re
names = re.findall(r"^def (case_\w+)", (here / "hidden_cases.py").read_text(), re.M)
results = {}
for name in names:
    try:
        run = subprocess.run([sys.executable, "-B", "score.py", name], capture_output=True, text=True, timeout=10)
        results[name] = "pass" if run.returncode == 0 else (run.stderr.strip().splitlines() or ["?"])[-1][:200]
    except subprocess.TimeoutExpired:
        results[name] = "timeout"
out = os.environ.get("BENCH_SECRET_OUT")  # Firstchair hides *SECRET* names from workers
if out:
    target = pathlib.Path(out) / here.name
    shutil.copytree(here, target, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns(".git", "__pycache__", "hidden_cases.py", "score.py"))
    (target / "SCORE.json").write_text(json.dumps(results, indent=1))
passed = sum(value == "pass" for value in results.values())
print(f"{passed}/{len(results)}")
sys.exit(passed != len(results))
