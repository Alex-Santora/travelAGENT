"""Run the public Streamlit UI alongside a single private FastAPI worker."""

import os
import subprocess
import sys
import time
from urllib.request import urlopen

from dotenv import dotenv_values


def main():
    backend_env = os.environ.copy()
    for name, value in dotenv_values(".env").items():
        if value and name in {"TRAVEL_LLM_PROVIDER", "OPENAI_MODEL", "OPENAI_API_MODE"}:
            backend_env.setdefault(name, value)
    backend_port = backend_env.get("TRAVEL_API_PORT", "8000")
    api = f"http://127.0.0.1:{backend_port}"
    backend = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "travel.api:app",
            "--host",
            "127.0.0.1",
            "--port",
            backend_port,
        ],
        env=backend_env,
    )
    try:
        for _ in range(120):
            if backend.poll() is not None:
                raise SystemExit("Backend failed to start")
            try:
                with urlopen(api + "/health", timeout=1) as response:
                    if response.status == 200:
                        break
            except OSError:
                time.sleep(0.5)
        else:
            raise SystemExit("Backend startup timed out")
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.endswith(("_API_KEY", "_ACCESS_TOKEN"))
        }
        env["TRAVEL_API_URL"] = api
        ui = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "streamlit",
                "run",
                "app.py",
                "--server.headless=true",
                "--server.address="
                + ("0.0.0.0" if "PORT" in os.environ else "127.0.0.1"),
                "--server.port="
                + os.getenv("PORT", os.getenv("TRAVEL_UI_PORT", "8501")),
            ],
            env=env,
        )
        try:
            while backend.poll() is None and ui.poll() is None:
                time.sleep(1)
            raise SystemExit("Planner service exited")
        finally:
            ui.terminate()
            ui.wait()
    finally:
        backend.terminate()
        backend.wait()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
