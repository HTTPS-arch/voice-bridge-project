"""
VoiceBridge entry point.

Run:  python main.py

Starts the LiveKit agent in the background (its technical logs go to
agent.log) and runs the call controller in this window:
incoming calls, Enter to answer / hang up, and the live conversation.
"""
import asyncio
import os
import subprocess
import sys
import time

import calls  # the call controller

LOG_FILE = "agent.log"


def wait_until_registered(proc, timeout=180) -> bool:
    start = time.time()
    while time.time() - start < timeout:
        if proc.poll() is not None:  # the agent crashed while starting
            return False
        try:
            with open(LOG_FILE, encoding="utf-8", errors="ignore") as f:
                if "registered worker" in f.read():
                    return True
        except FileNotFoundError:
            pass
        time.sleep(1)
    return False


def main():
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUNBUFFERED": "1"}
    log = open(LOG_FILE, "w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "agent.py", "dev"],
        stdin=subprocess.DEVNULL,
        stdout=log,
        stderr=subprocess.STDOUT,
        env=env,
    )
    try:
        print("Starting VoiceBridge (loading speech and translation models, ~40 s)...")
        if not wait_until_registered(proc):
            print(f"The agent did not start. Check {LOG_FILE} for the error.")
            return
        print("Agent ready.\n")
        asyncio.run(calls.main())
    except KeyboardInterrupt:
        print("\nStopping VoiceBridge...")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        log.close()


if __name__ == "__main__":
    main()