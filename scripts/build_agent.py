"""Build and smoke-test a self-contained Windows x64 ZIP using the installed CPython."""
import hashlib
from importlib.metadata import distribution
from pathlib import Path
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
BASE = Path(sys.base_prefix)
NAME = "OpenGuardKids-win-x64"


def populate(out):
    def copy(src, dst):
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_symlink() or not dst.is_relative_to(out):
            raise ValueError(src)
        shutil.copyfile(src, dst)

    rt = out / "runtime"
    tag = f"python{sys.version_info.major}{sys.version_info.minor}"
    for file in ["python.exe", "pythonw.exe", "python3.dll", tag+".dll", "LICENSE.txt",
                 "vcruntime140.dll", "vcruntime140_1.dll"]:
        copy(BASE/file, rt/file)
    for tree in ("Lib", "tcl", "DLLs"):
        for file in (BASE/tree).rglob("*"):
            rel = file.relative_to(BASE)
            if {"site-packages", "__pycache__", "test", "tests", "idlelib", "ensurepip",
                "turtledemo", "venv", "sitecustomize.py", "usercustomize.py"} & set(rel.parts):
                continue
            if tree=="DLLs" and file.name.startswith("_test"):
                continue
            if file.is_file() and file.suffix not in (".pyc", ".pdb", ".lib", ".exp"):
                if tree != "Lib" or file.suffix == ".py":
                    copy(file, rt/rel)
    packages = (ROOT/"requirements-agent.txt").read_text().splitlines()
    packages += "six requests requests-file filelock idna charset-normalizer certifi urllib3".split()
    for requirement in packages:
        name, _, pin = requirement.partition("==")
        dist = distribution(name)
        if pin and pin != dist.version:
            raise ValueError(f"Expected {requirement}, found {dist.version}")
        for f in dist.files:
            if ".." in f.parts or {"tests", "test", "__pycache__", "Demos"} & set(f.parts):
                continue
            if f.is_absolute() or f.suffix in (".pyc", ".exe", ".pth") or f.name == "direct_url.json":
                continue
            if name == "pywin32" and f.parts[0] not in ("win32", "pywin32_system32") and ".dist-info" not in f.parts[0]:
                continue
            dst = rt/f.name if f.parts[0] == "pywin32_system32" else rt/"packages"/f
            copy(Path(dist.locate_file(f)), dst)
    # CPython isolated path mode excludes user site, environment and current directory.
    (rt/(tag+"._pth")).write_text(".\nLib\nDLLs\npackages\npackages/win32\npackages/win32/lib\n..\n", encoding="ascii")
    for tree in ("agent", "contracts"):
        for src in (ROOT/tree).rglob("*.py"):
            if src.name not in ("tray_demo.py", "proxy_lab.py"):
                copy(src, out/src.relative_to(ROOT))
    for path in ("data/classification/domains_classification.json", "scripts/configure_dns_windows.ps1",
                 "scripts/setup_agent.py", "scripts/AgentSetup.ps1"):
        copy(ROOT/path, out/path)
    for action in ("Install", "Uninstall", "Check", "Update"):
        (out/(action+".cmd")).write_text(
            '@echo off\n"%SystemRoot%\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" '
            '-NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0scripts\\AgentSetup.ps1" '
            + action + '\nif errorlevel 1 (pause & exit /b 1)\npause\n', encoding="ascii")
    paths = sorted(f for f in out.rglob("*") if f.is_file())
    (out/"SHA256SUMS").write_text("".join(
        hashlib.sha256(f.read_bytes()).hexdigest()+"  "+f.relative_to(out).as_posix()+"\n"
        for f in paths), encoding="utf8")


def build():
    if platform.system() != "Windows" or platform.machine() != "AMD64" or sys.maxsize < 2**32 or sys.version_info < (3, 11):
        raise RuntimeError("Build with Windows x64 and 64-bit CPython 3.11+")
    folder = ROOT / "dist"
    folder.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        out = Path(tmp)/NAME
        populate(out)
        print("Runtime populated", flush=True)
        env = {k:v for k,v in os.environ.items() if not k.upper().startswith(("PYTHON","OGK_","TCL","TK_"))}
        env["PATH"] = str(Path(os.environ["SystemRoot"])/"System32")
        subprocess.run([out/"runtime/python.exe", "-B", out/"scripts/setup_agent.py", "check"],
                       env=env, cwd=tmp, check=True, timeout=20)
        archive = Path(tmp)/(NAME+".zip")
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, compresslevel=3) as z:
            for f in sorted(out.rglob("*")):
                if f.is_file():
                    z.write(f, f.relative_to(tmp))
        with archive.open("rb") as stream:
            print(folder/archive.name, hashlib.file_digest(stream, "sha256").hexdigest())
        archive.replace(folder/archive.name)


if __name__ == "__main__":
    build()
