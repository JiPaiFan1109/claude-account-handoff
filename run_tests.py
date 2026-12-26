"""每套测试单独开进程，避免对模块和环境变量的临时修改互相影响。"""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys


def run(suite):
    result = subprocess.run([sys.executable, "-B", "-X", "utf8", str(suite)],
                            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}, capture_output=True)
    print(f"\n{suite.name}\n{(result.stdout + result.stderr).decode('utf-8', 'replace')}", flush=True)
    return result.returncode


if __name__ == "__main__":
    suites = sorted((Path(__file__).resolve().parent / "skill" / "tests").glob("test_*.py"))
    with ThreadPoolExecutor(max_workers=3) as pool:
        codes = list(pool.map(run, suites))
    sys.exit(int(not codes or any(codes)))
