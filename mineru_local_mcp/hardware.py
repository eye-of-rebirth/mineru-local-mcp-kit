"""Fast, dependency-free probe; never import GPU runtimes."""
import csv
import ctypes
import importlib.util
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile
import time


def recommendation(vram_mib, symlink_ok=True, vllm_present=False):
    route = "pipeline_cpu"
    if vram_mib >= 12288:
        route = "vlm_gpu_high"
    elif vram_mib >= 8192:
        route = "gpu_balanced"
    warnings = []
    if route == "gpu_balanced":
        warnings.append("显存紧张时将自动以 CPU 重试一次。")
    if symlink_ok is False:
        warnings.append("当前目录不可创建符号链接，模型缓存可能占用额外空间。")
    if vllm_present:
        warnings.append("发现 vLLM，可能存在 vllm._C 冲突。套件显式选择 ONNX / llama.cpp。")
    return {"route": route, "warnings": warnings, "model_source": "modelscope",
            "suggested_vram_budget_mib": int(vram_mib * 0.8) if route != "pipeline_cpu" else 0}


def ram_gib():
    if os.name == "nt":
        class Memory(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                (k, ctypes.c_ulonglong) for k in
                ("total", "available", "page", "freepage", "virtual", "freevirtual", "extended")]
        status = Memory()
        status.length = ctypes.sizeof(status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return round(status.total / 2**30, 1)
    else:
        try:
            return round(os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / 2**30, 1)
        except (OSError, ValueError):
            pass
    return None


def probe(directory=None):
    start = time.monotonic()
    folder = Path(directory or ".").resolve()
    gpus = []
    status = "ok"
    try:
        result = subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total",
                                 "--format=csv,noheader,nounits"], capture_output=True,
                                text=True, errors="replace", timeout=1.7, check=True)
        for name, memory in csv.reader(result.stdout.splitlines(), skipinitialspace=True):
            gpus.append({"name": name.strip(), "vram_mib": int(memory)})
    except (ValueError, OSError, subprocess.SubprocessError):
        status = "unavailable"
    symlink = None
    if os.name == "nt":
        try:
            with tempfile.TemporaryDirectory(dir=folder) as scratch:
                target = Path(scratch, "source")
                target.touch()
                Path(scratch, "link").symlink_to(target)
            symlink = True
        except OSError:
            symlink = False
    vllm = importlib.util.find_spec("vllm") is not None
    vram = max((g["vram_mib"] for g in gpus), default=0)
    return {"logical_cores": os.cpu_count(), "ram_gib": ram_gib(), "gpus": gpus,
            "nvidia_probe": status, "python": platform.python_version(),
            "disk_free_gib": round(shutil.disk_usage(folder).free / 2**30, 1),
            "windows_symlink": symlink, "vllm_present": vllm,
            **recommendation(vram, symlink, vllm),
            "elapsed_ms": round((time.monotonic() - start) * 1000)}


def main():
    print(json.dumps(probe(), ensure_ascii=False, indent=2))
