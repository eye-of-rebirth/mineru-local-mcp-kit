"""One writer per state directory. Publish artifacts before checkpointing them."""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

from .hardware import probe

ROUTES = ("pipeline_cpu", "gpu_balanced", "vlm_gpu_high")
ENGINES = ("mock", "mineru")
OOM = re.compile(r"cuda.{0,64}out of memory|outofmemoryerror|cuda_error_out_of_memory|"
                 r"out of (?:gpu|device|video) memory|显存不足|e_outofmemory|vk_error_out_of_device_memory", re.I)


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def snapshot(state):
    try:
        data = json.loads((state / "checkpoint.json").read_text("utf-8"))
    except FileNotFoundError:
        return {"version": 1, "records": {}}
    if data.get("version") != 1 or not isinstance(data.get("records"), dict):
        raise ValueError("unsupported checkpoint")
    return data


def commit(state, data):
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=state, delete=False) as f:
        json.dump(data, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, state / "checkpoint.json")


@contextmanager
def writer(state):
    state.mkdir(parents=True, exist_ok=True)
    with (state / ".writer.lock").open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("工作目录已有批次运行，请稍后重试。") from exc
        yield  # Closing releases the OS lock, including after process termination.


def artifact(state, record):
    path = (state / record["output"]).resolve()
    if not path.is_relative_to(state.resolve()):
        raise ValueError("invalid checkpoint output")
    return path


def parse_mock(source, output, route):
    # Only synthetic fixtures use these printable marker lines. No PDF/OCR inference.
    markers = []
    with source.open("rb") as f:
        for line in f:
            if line.startswith(b"%KIT:"):
                markers.append(line[5:].decode("utf-8").rstrip())
            if line.strip() == b"%KIT-OOM" and route != "pipeline_cpu":
                raise RuntimeError("CUDA out of memory (mock)")
    output.write_text("# Mock replay\n\n" + "\n".join(markers or ["Offline fixture."]) + "\n", "utf-8")


def parse_real(source, output, route):
    sibling = Path(sys.executable).with_name("mineru-kit.exe" if os.name == "nt" else "mineru-kit")
    cli = str(sibling) if sibling.is_file() else shutil.which("mineru-kit")
    if not cli:
        raise RuntimeError("未找到 mineru-kit，请运行 setup_windows.ps1 并准备模型。")
    tier = "standard" if route == "vlm_gpu_high" else "basic"
    # Use an isolated config so inherited remote endpoints cannot receive documents.
    config = output.parent / "local.yaml"
    config.write_text("{}\n", "utf-8")
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("MINERU_")}
    model_dir = os.environ.get("MINERU_MODEL_BASE_DIR") or str(
        Path(os.environ.get("MINERU_HOME", Path.home() / ".mineru")) / "models")
    env.update(MINERU_CONFIG=str(config), MINERU_MODEL_BASE_DIR=model_dir,
               MINERU_MODEL_SOURCE="modelscope", MINERU_MODEL_SMALL_BACKEND="onnx",
               MINERU_MODEL_ONNX_DEVICE="cpu" if route == "pipeline_cpu" else "gpu",
               MINERU_MODEL_VLM_ENGINE="llama-cpp", MINERU_UPDATE_CHECK_ENABLED="false",
               MINERU_TELEMETRY_DISABLED="1", PYTHONIOENCODING="utf-8")
    if route == "pipeline_cpu":
        env["CUDA_VISIBLE_DEVICES"] = "-1"
    for command in ([cli, "models", "verify", "--tier", tier, "--small-backend", "onnx",
                     "--vlm-engine", "llama-cpp"],
                    [cli, "parse", str(source), "-o", str(output), "--tier", tier]):
        result = subprocess.run(command, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                                text=True, encoding="utf-8", errors="replace", timeout=3600)
        if result.returncode:
            if OOM.search(result.stderr + "\n" + result.stdout):
                raise RuntimeError("CUDA/device out of memory")
            if command[1] == "models":
                raise RuntimeError("本地模型校验失败，请先按指南下载并校验相应档位。")
            raise RuntimeError(f"MinerU CLI 解析失败（退出码 {result.returncode}）。")
    if not output.is_file() or not output.stat().st_size:
        raise RuntimeError("MinerU 未生成 Markdown。")
    config.unlink()


def run_batch(files, state, engine="mineru", route=None, progress=None):
    state = Path(state).resolve()
    files = list(files)
    if engine not in ENGINES or (route is not None and route not in ROUTES):
        raise ValueError("unknown engine or route")
    report = {"engine": engine, "total": len(files), "completed": 0, "skipped": 0,
              "failed": 0, "degraded": 0, "items": []}
    with writer(state):
        route = route or probe(state)["route"]
        data = snapshot(state)
        for source in files:
            source = Path(source)
            item = {"file": source.name, "engine": engine, "requested_route": route,
                    "route": route, "events": []}
            key = None
            start = time.monotonic()
            if progress:
                progress({**report, "current_file": source.name, "current_route": route})
            try:
                if source.suffix.lower() != ".pdf" or not source.is_file():
                    raise ValueError("需要可读 PDF 文件。")
                with tempfile.TemporaryDirectory(dir=state) as temp:
                    scratch = Path(temp)
                    private_pdf = scratch / "input.pdf"
                    shutil.copyfile(source, private_pdf)
                    sha = digest(private_pdf)
                    item["sha256"] = sha
                    key = f"{engine}/{route}/{sha}"
                    old = data["records"].get(key, {})
                    if old.get("status") == "completed" and artifact(state, old).is_file() and (
                            digest(artifact(state, old)) == old["markdown_sha256"]):
                        item.update(old, file=source.name, status="skipped")
                    else:
                        parser = parse_real if engine == "mineru" else parse_mock
                        for attempt in range(2):
                            bundle = scratch / str(attempt)
                            bundle.mkdir()
                            output = bundle / "document.md"
                            try:
                                parser(private_pdf, output, item["route"])
                                break
                            except RuntimeError as exc:
                                if attempt or route == "pipeline_cpu" or not OOM.search(str(exc)):
                                    raise
                                item["events"].append({"reason": "oom", "from": route, "to": "pipeline_cpu"})
                                item["route"] = "pipeline_cpu"
                                if progress:
                                    progress({**report, "current_file": source.name, "current_route": "pipeline_cpu"})
                        destination = Path("results") / engine / sha / uuid.uuid4().hex
                        (state / destination).parent.mkdir(parents=True, exist_ok=True)
                        item["markdown_sha256"] = digest(output)
                        bundle.rename(state / destination)
                        item.update(status="completed", output=(destination / output.name).as_posix())
            except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
                item.update(status="failed", error=str(exc) if isinstance(exc, (ValueError, RuntimeError))
                            else type(exc).__name__)
            item["elapsed_ms"] = round((time.monotonic() - start) * 1000)
            if item["status"] != "skipped":
                data["records"][key or f"{engine}/unreadable/{source.name}"] = item
                commit(state, data)
                report["degraded"] += bool(item["events"])
            report[item["status"]] += 1
            report["items"].append(item)
            if progress:
                progress({**report, "current_file": None, "current_route": None})
    return report


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("input", type=Path)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--engine", choices=ENGINES, default="mineru")
    parser.add_argument("--route", choices=ROUTES)
    args = parser.parse_args()
    files = sorted(p for p in args.input.rglob("*") if p.is_file() and p.suffix.lower() == ".pdf"
                   and not p.resolve().is_relative_to(args.state.resolve())) if args.input.is_dir() else [args.input]
    if not files:
        parser.error("没有 PDF 文件。")
    report = run_batch(files, args.state, args.engine, args.route)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return int(bool(report["failed"]))
