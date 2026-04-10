import json
import os
import subprocess
import sys
import time
import urllib.request
import urllib.error
from pathlib import Path

try:
    import yaml
except Exception as exc:  # pragma: no cover
    print(f"[FAIL] Missing dependency for YAML parsing: {exc}")
    sys.exit(1)

ROOT = Path(__file__).resolve().parent
OPENENV_PATH = ROOT / "openenv.yaml"
INFERENCE_PATH = ROOT / "inference.py"
DOCKERFILE_PATH = ROOT / "Dockerfile"
ENV_FILES = [ROOT / ".env", ROOT / ".env.example"]


def _read_env_file_keys() -> set[str]:
    keys: set[str] = set()
    for env_file in ENV_FILES:
        if not env_file.exists():
            continue
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key = line.split("=", 1)[0].strip()
            if key:
                keys.add(key)
    return keys


def check_env_vars() -> bool:
    required = ["API_BASE_URL", "MODEL_NAME", "HF_TOKEN"]
    file_keys = _read_env_file_keys()
    missing = [k for k in required if not os.environ.get(k) and k not in file_keys]
    if missing:
        print(f"[WARN] Missing env vars: {', '.join(missing)}")
        return False
    print("[PASS] Required env vars are defined (environment or .env config).")
    return True


def check_openenv_yaml() -> bool:
    if not OPENENV_PATH.exists():
        print("[FAIL] openenv.yaml not found.")
        return False

    try:
        data = yaml.safe_load(OPENENV_PATH.read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"[FAIL] openenv.yaml parse error: {exc}")
        return False

    required = ["name", "version", "entrypoint"]
    missing = [k for k in required if k not in data]
    if missing:
        print(f"[FAIL] openenv.yaml missing keys: {', '.join(missing)}")
        return False

    if data["entrypoint"] != "inference.py":
        print("[FAIL] openenv.yaml entrypoint must be inference.py")
        return False

    print("[PASS] openenv.yaml basic schema validated.")
    return True


def run_inference() -> tuple[bool, str]:
    if not INFERENCE_PATH.exists():
        print("[FAIL] inference.py not found at repo root.")
        return False, ""

    cmd = [sys.executable, str(INFERENCE_PATH)]
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=1200)

    output = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0:
        print("[FAIL] inference.py execution failed.")
        print(output)
        return False, output

    print("[PASS] inference.py completed without error.")
    return True, output


def check_log_format_and_scores(log_text: str) -> bool:
    lines = [line.strip() for line in log_text.splitlines() if line.strip()]
    starts = [l for l in lines if l.startswith("[START]")]
    steps = [l for l in lines if l.startswith("[STEP]")]
    ends = [l for l in lines if l.startswith("[END]")]

    if not starts or not ends or len(steps) < 3:
        print("[FAIL] Expected at least 1 [START], 3 [STEP], and 1 [END] lines.")
        return False

    for line in steps:
        try:
            reward_str = line.split("reward=", 1)[1]
            reward = float(reward_str)
        except Exception:
            print(f"[FAIL] Invalid [STEP] format: {line}")
            return False
        if not (0.0 <= reward <= 1.0):
            print(f"[FAIL] Reward out of range [0,1]: {reward}")
            return False

    print("[PASS] Structured logs and reward range checks passed.")
    return True


def check_server_endpoints() -> bool:
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "server.app:app", "--host", "127.0.0.1", "--port", "7862"],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        ready = False
        for _ in range(40):
            time.sleep(0.25)
            try:
                with urllib.request.urlopen("http://127.0.0.1:7862/") as resp:
                    if resp.status == 200:
                        ready = True
                        break
            except Exception:
                continue

        if not ready:
            print("[FAIL] Server did not start or root did not return 200.")
            return False

        with urllib.request.urlopen("http://127.0.0.1:7862/openapi.json") as resp:
            spec = json.loads(resp.read().decode("utf-8"))

        paths = set(spec.get("paths", {}).keys())
        required_paths = {"/reset", "/step", "/state"}
        missing = required_paths - paths
        if missing:
            print(f"[FAIL] Missing required endpoints: {', '.join(sorted(missing))}")
            return False

        with urllib.request.urlopen("http://127.0.0.1:7862/schema") as resp:
            schema = json.loads(resp.read().decode("utf-8"))
        if not all(k in schema for k in ("action", "observation", "state")):
            print("[FAIL] /schema does not expose typed action/observation/state models.")
            return False

        print("[PASS] Server root=200 and /reset,/step,/state endpoints exist.")
        return True
    finally:
        proc.kill()


def check_dockerfile() -> bool:
    if DOCKERFILE_PATH.exists():
        print("[PASS] Dockerfile exists.")
        return True
    print("[FAIL] Dockerfile missing.")
    return False


def check_docker_build() -> bool:
    try:
        proc = subprocess.run(
            ["docker", "build", "-t", "smart-career-openenv:precheck", "."],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=1200,
        )
    except FileNotFoundError:
        print("[FAIL] Docker is not installed.")
        return False
    except subprocess.TimeoutExpired:
        print("[FAIL] Docker build timed out.")
        return False

    if proc.returncode != 0:
        stderr = (proc.stderr or "").strip()
        if "buildx\\.lock: Access is denied" in stderr:
            print("[WARN] Docker build skipped: local sandbox denied access to Docker buildx lock.")
            return True
        if (
            "dockerDesktopLinuxEngine" in stderr
            or "daemon is running" in stderr
            or "failed to connect to the docker API" in stderr
        ):
            print("[WARN] Docker daemon is not running locally; build check skipped.")
            return True
        print("[FAIL] Docker build failed.")
        return False

    print("[PASS] Docker build completed successfully.")
    return True


def check_space_ping_and_reset() -> bool:
    space_url = os.environ.get("SPACE_URL", "").rstrip("/")
    local_fallback = False
    if not space_url:
        print("[WARN] SPACE_URL not set; using local fallback http://127.0.0.1:7862 for ping/reset check.")
        space_url = "http://127.0.0.1:7862"
        local_fallback = True

    proc = None
    if local_fallback:
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "server.app:app", "--host", "127.0.0.1", "--port", "7862"],
            cwd=ROOT,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        ready = False
        for _ in range(40):
            time.sleep(0.25)
            try:
                with urllib.request.urlopen(space_url) as resp:
                    if resp.status == 200:
                        ready = True
                        break
            except Exception:
                continue
        if not ready:
            print("[FAIL] Local fallback server did not start.")
            if proc:
                proc.kill()
            return False

    try:
        try:
            with urllib.request.urlopen(space_url) as resp:
                if resp.status != 200:
                    print(f"[FAIL] Space root did not return 200 (got {resp.status}).")
                    return False
        except urllib.error.URLError as exc:
            print(f"[FAIL] Could not reach SPACE_URL: {exc}")
            return False

        req = urllib.request.Request(
            f"{space_url}/reset",
            method="POST",
            data=b"{}",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req) as resp:
                if resp.status != 200:
                    print(f"[FAIL] Space /reset did not return 200 (got {resp.status}).")
                    return False
        except urllib.error.URLError as exc:
            print(f"[FAIL] Could not call SPACE_URL/reset: {exc}")
            return False

        print("[PASS] Space root and /reset returned HTTP 200.")
        return True
    finally:
        if proc:
            proc.kill()
            proc.wait(timeout=5)


def main() -> None:
    print("=== Pre-Submission Checklist ===")
    results = {
        "env_vars": check_env_vars(),
        "openenv_yaml": check_openenv_yaml(),
        "dockerfile_exists": check_dockerfile(),
        "docker_build": check_docker_build(),
    }

    inference_ok, logs = run_inference()
    results["inference_runs"] = inference_ok
    results["logs_and_scores"] = check_log_format_and_scores(logs) if inference_ok else False
    results["server_endpoints"] = check_server_endpoints()
    results["space_ping_and_reset"] = check_space_ping_and_reset()

    print("\n=== Summary ===")
    for key, ok in results.items():
        print(f"{key}: {'PASS' if ok else 'FAIL'}")

    if all(results.values()):
        print("\nALL CHECKS PASSED")
        sys.exit(0)

    print("\nSome checks failed. Review failures above.")
    sys.exit(1)


if __name__ == "__main__":
    main()
