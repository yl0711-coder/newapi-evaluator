"""Build and exercise only this task's temporary image and containers."""
import argparse
import base64
import json
from pathlib import Path
import signal
import subprocess
import time
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parents[1]


def command(args, timeout=60, **options):
    return subprocess.run(args, check=True, text=True, capture_output=True, timeout=timeout, **options).stdout.strip()


class InspectionInterrupted(BaseException):
    pass


class DockerUnavailable(Exception):
    pass


def interrupted(_signum, _frame):
    raise InspectionInterrupted()


def remove_owned(args, identity):
    try:
        command(args, timeout=1.5)
    except subprocess.CalledProcessError as exc:
        # An interrupted creation may not have reached the Docker daemon.
        if not any(message + identity in exc.stderr for message in ("No such image: ", "No such container: ")):
            raise


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    if output == ROOT or ROOT in output.parents:
        parser.error("构建数据必须位于仓库外")
    output.mkdir(parents=True, exist_ok=False)
    tag = "image-quality-check:" + uuid.uuid4().hex
    active = None
    checks = []
    failures = []
    incomplete = []
    docker_ready = False
    resources = {"image": tag, "containers": []}
    (output / "resources.json").write_text(json.dumps(resources))
    previous = {number: signal.signal(number, interrupted) for number in (signal.SIGTERM, signal.SIGINT)}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        try:
            command(["docker", "info", "--format", "{{.ServerVersion}}"])
        except (OSError, subprocess.SubprocessError):
            raise DockerUnavailable() from None
        docker_ready = True
        with (output / "build.log").open("w") as log:
            subprocess.run(["docker", "build", "--tag", tag, "."], cwd=ROOT,
                           stdout=log, stderr=subprocess.STDOUT, check=True, timeout=720)
        for mode in ("all", "image-quality"):
            data = output / mode
            data.mkdir(mode=0o777)
            data.chmod(0o777)
            active = "image-quality-" + uuid.uuid4().hex
            resources["containers"].append(active)
            (output / "resources.json").write_text(json.dumps(resources))
            command(["docker", "run", "--detach", "--name", active, "--read-only",
                     "--tmpfs", "/tmp:rw,nosuid,noexec,size=64m",
                     "--publish", "127.0.0.1::8090",
                     "--mount", "type=bind,source=" + str(data) + ",target=/data",
                     "--env", "PLATFORM_DATA_DIR=/data",
                     "--env", "PLATFORM_USERNAME=synthetic",
                     "--env", "PLATFORM_PASSWORD=synthetic-container-password",
                     tag, "python", "run.py", "--app", mode, "--host", "0.0.0.0", "--port", "8090"])
            port = command(["docker", "port", active, "8090/tcp"]).split(":")[-1]
            auth = base64.b64encode(b"synthetic:synthetic-container-password").decode()
            def get(path):
                request = urllib.request.Request("http://127.0.0.1:" + port + path,
                                                  headers={"Authorization": "Basic " + auth})
                with opener.open(request, timeout=2) as response:
                    return response.read()
            deadline = time.monotonic() + 40
            while True:
                try:
                    assert json.loads(get("/api/health"))["status"] == "ok"
                    break
                except (OSError, AssertionError):
                    if time.monotonic() >= deadline:
                        raise RuntimeError("container_health_timeout") from None
                    time.sleep(0.25)
            features = json.loads(get("/api/platform"))["features"]
            assert any(item["id"] == "image-quality" for item in features)
            assert b"image-form" in get("/image-quality/")
            choices = json.loads(get("/image-quality/api/options"))
            assert all(choices["models"][key] for key in ("openai-images", "gemini"))
            assert "16:9" in choices["aspect_ratios"] and "4K" in choices["image_sizes"]
            if mode == "all":
                assert any(item["id"] == "fullblood" for item in features)
                assert b'id="patrol"' in get("/fullblood/")
                assert b'DrawingPreview' in get("/assets/drawing.js")
                assert json.loads(get("/api/fullblood/history"))["targets"] == []
                assert json.loads(get("/api/fullblood/ledger"))["rows"] == []
                assert json.loads(get("/api/fullblood/rechecks"))["items"] == []
                profile = json.loads(command(["docker", "exec", active, "python", "-B", "scripts/inspect_fullblood.py"]))
                assert profile["requests_sent"] == 0 and profile["modeltrace"]["listed"]["max_requests"] == 11
                command(["docker", "exec", active, "python", "-B", "-m", "unittest",
                         "tests.test_fullblood_trace.Offline.test_pinned_assets_and_upstream_strict_reference"])
                assert any(item["id"] == "volcengine-admission" for item in features)
                assert b"preview-panel" in get("/volcengine-admission/")
                assert len(get("/volcengine-admission/assets/app.js")) > 100
                ark = json.loads(get("/volcengine-admission/api/meta"))
                assert ark["default_mode"] == "mock"
                assert len(ark["catalog"]) == 11
                assert sum(item["default_selected"] for item in ark["catalog"]) == 6
                assert json.loads(get("/volcengine-admission/api/runs"))["runs"] == []
                assert any(item["id"] == "token-usage" for item in features)
                assert len(get("/token-usage/")) > 100
                assert len(get("/token-usage/app.js")) > 100
                token_state = json.loads(get("/api/token-usage/status"))
                assert token_state["running"] is True
                assert token_state["active_enabled"] is False
                assert token_state["scheduled_enabled"] == 0
                assert token_state["interval_seconds"] == 1800
                assert json.loads(get("/api/token-usage/results"))["jobs"] == []
                assert any(item["id"] == "integrity" for item in features)
                assert b"unified-form" in get("/integrity/")
                assert len(get("/integrity/app.js")) > 100
                integrity = json.loads(get("/api/integrity/meta"))
                assert integrity["executor"]["mode"] == "off"
                assert integrity["automatic_trigger"] is False
                assert json.loads(get("/api/integrity/reviews"))["tasks"] == []
                assert json.loads(get("/api/integrity/tests"))["tasks"] == []
                health = json.loads(get("/api/health"))
                assert health["evidence_executor"]["outbound_requests"] == 0
                assert health["scheduled_integrity_executor"]["enabled"] is True
                assert health["scheduled_integrity_executor"]["running"] is True
                assert any(item["id"] == "channel-monitor" for item in features)
                assert b"binding-form" in get("/channel-monitor/")
                assert len(get("/channel-monitor/app.js")) > 100
                monitor = json.loads(get("/api/channel-monitor/meta"))
                assert monitor["interval_seconds"] == 1800
                assert monitor["max_attempts_per_question"] == 5
                assert monitor["bindings"] == []
                assert monitor["instance"] is None
                assert monitor["executor"]["plan"]["enabled"] is False
                assert health["channel_monitor_executor"]["running"] is False
                assert json.loads(get("/api/channel-monitor/history"))["actions"] == []
                stability_health = json.loads(get("/stability/api/health"))
                assert stability_health["scheduled_integrity_executor"] == health["scheduled_integrity_executor"]
            assert len(get("/image-quality/assets/app.js")) > 100
            assert b"ImageResampling" in get("/image-quality/assets/resampling-view.js")
            assert b"self.onmessage" in get("/image-quality/assets/resampling.js")
            inspected = json.loads(command(["docker", "exec", active, "python", "-m",
                                             "features.image_quality", "inspect-config", "--config",
                                             "tests/fixtures/image_quality/config.json"]))
            assert inspected["network_requested"] is False
            checks.append({"mode": mode, "status": "passed"})
            command(["docker", "rm", "--force", active])
            active = None
    except InspectionInterrupted:
        incomplete.append("interrupted")
    except (DockerUnavailable, OSError, subprocess.TimeoutExpired) as exc:
        incomplete.append(type(exc).__name__)
    except (subprocess.SubprocessError, AssertionError, RuntimeError, ValueError) as exc:
        failures.append(type(exc).__name__)
    finally:
        # The outer runner gives this owned process group 5 seconds before SIGKILL.
        # Bound the two cleanup commands to 3 seconds total and ignore repeat signals.
        for number in previous:
            signal.signal(number, signal.SIG_IGN)
        if active:
            try:
                remove_owned(["docker", "rm", "--force", active], active)
            except (OSError, subprocess.SubprocessError):
                failures.append("container_cleanup_failed")
        if docker_ready:
            try:
                # Also attempt removal if build was interrupted after the daemon tagged it.
                remove_owned(["docker", "image", "rm", tag], tag)
            except (OSError, subprocess.SubprocessError):
                failures.append("image_cleanup_failed")
    status = "failed" if failures else "passed" if len(checks) == 2 and not incomplete else "incomplete"
    report = {"status": status, "checks": checks, "failures": failures,
              "failure_count": len(failures), "incomplete": incomplete, "resources": resources}
    (output / "checks.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report), flush=True)
    for number, handler in previous.items():
        signal.signal(number, handler)
    return 0 if status == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
