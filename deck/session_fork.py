import json
import subprocess
import threading


def fork_codex(parent: str, folder: str) -> str:
    """Persist a separate Codex thread without sending a model prompt."""
    with subprocess.Popen(
        ["codex", "app-server"], cwd=folder, stdin=subprocess.PIPE,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf-8",
    ) as proc:
        assert proc.stdin and proc.stdout
        timer = threading.Timer(45, proc.kill)
        timer.start()
        try:
            for rid, method, params in (
                (1, "initialize", {"clientInfo": {"name": "deck", "version": "1"}}),
                (2, "thread/fork", {"threadId": parent, "cwd": folder}),
            ):
                print(json.dumps({"id": rid, "method": method, "params": params}), file=proc.stdin, flush=True)
                for line in proc.stdout:
                    msg = json.loads(line)
                    if msg.get("id") != rid:
                        continue
                    if "error" in msg:
                        raise RuntimeError(msg["error"]["message"])
                    break
                else:
                    raise RuntimeError("Codex stopped before completing the fork")
            child = msg["result"]["thread"]["id"]
            if not child or child == parent:
                raise RuntimeError("Codex did not create a separate chat")
            return str(child)
        finally:
            proc.stdin.close()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
            timer.cancel()
