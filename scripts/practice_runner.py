"""Cross-platform MineDojo practice runner.

This wrapper only orchestrates the official developer package, Docker, and the
repository validator. It never changes agent/ or the official scene file.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEV_PACKAGE = ROOT / "比赛资料库/02_比赛信息整理/官方资料存档/下载/赛道B_智能体开发包.zip"
DEFAULT_IMAGE = "docker.io/streetartist/uestc-minecraft-controller"
STAGES = ("woodcraft", "stone-tools", "iron-age")
OVERLAY = ("agent.py", "action_items.json", "config.json", "minecraft_actions.py",
           "model_api.py", "planner.py", "vision.py", "technical-route.md")

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_PACKAGE = 10
EXIT_DOCKER = 20
EXIT_RUN = 40
EXIT_VALIDATE = 30


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def safe_extract(archive: zipfile.ZipFile, target: Path) -> None:
    for entry in archive.infolist():
        member = Path(entry.filename)
        if member.is_absolute() or ".." in member.parts:
            raise ValueError(f"unsafe archive path: {entry.filename}")
    archive.extractall(target)


def overlay_agent(package_dir: Path) -> None:
    missing = [name for name in OVERLAY if not (ROOT / "agent" / name).is_file()]
    if missing:
        raise FileNotFoundError("missing agent files: " + ", ".join(missing))
    for name in OVERLAY:
        shutil.copy2(ROOT / "agent" / name, package_dir / name)
    config_path = package_dir / "config.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config["model"] = {"name": "offline", "api_url": "", "api_key": ""}
    config_path.write_text(json.dumps(config), encoding="utf-8")


def package(args: argparse.Namespace) -> int:
    source = Path(args.source).resolve()
    package_dir = Path(args.package_dir).resolve()
    output = Path(args.output).resolve()
    if not source.is_file():
        print(f"RUNNER_ERROR source archive not found: {source}", file=sys.stderr)
        return EXIT_PACKAGE
    try:
        if package_dir.exists() and any(package_dir.iterdir()) and not args.force:
            raise ValueError(f"package directory is not empty: {package_dir}")
        package_dir.mkdir(parents=True, exist_ok=True)
        output.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(source) as archive:
            safe_extract(archive, package_dir)
        overlay_agent(package_dir)
        pack_agent = package_dir / "pack_agent.py"
        if not pack_agent.is_file():
            raise FileNotFoundError(f"pack_agent.py missing in {package_dir}")
        result = subprocess.run(
            [sys.executable, str(pack_agent), "--policy", "offline", "--output", str(output),
             "--extra", "planner.py", "vision.py"],
            cwd=package_dir,
            check=False,
        )
        if result.returncode:
            return EXIT_PACKAGE
    except (OSError, ValueError, zipfile.BadZipFile, json.JSONDecodeError) as error:
        print(f"RUNNER_ERROR package failed: {error}", file=sys.stderr)
        return EXIT_PACKAGE
    print(f"RUNNER_PACKAGE_OK package={output} sha256={sha256(output)}")
    return EXIT_OK


def docker_mount_path(path: Path) -> str:
    value = str(path.resolve())
    return value.replace("\\", "/")


def write_metadata(output: Path, payload: dict) -> None:
    output.mkdir(parents=True, exist_ok=True)
    (output / "runner.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def run_stage(args: argparse.Namespace) -> int:
    output = Path(args.output).resolve()
    package_dir = Path(args.package_dir or output / "dev").resolve()
    package_path = Path(args.package or output / "agent.zip").resolve()
    scene_path = (package_dir / "practice-scenes.json").resolve()
    try:
        container_output = "/workspace/" + output.relative_to(ROOT).as_posix()
        container_package = "/workspace/" + package_path.relative_to(ROOT).as_posix()
        container_dev = "/workspace/" + package_dir.relative_to(ROOT).as_posix()
        scene_path.relative_to(ROOT)
        if output == ROOT or (output.exists() and any(output.iterdir())):
            raise ValueError("use a new evidence directory under the repository")
    except (OSError, ValueError) as error:
        print(f"RUNNER_ERROR invalid practice path: {error}", file=sys.stderr)
        return EXIT_USAGE
    if args.package is None or not scene_path.is_file():
        build = argparse.Namespace(source=DEV_PACKAGE, package_dir=package_dir,
                                   output=output / "agent.zip", force=False)
        code = package(build)
        if code:
            return code
    if not package_path.is_file() or not scene_path.is_file():
        print("RUNNER_ERROR package or official scene file is missing", file=sys.stderr)
        return EXIT_USAGE
    mount = docker_mount_path(ROOT)
    command = [
        args.docker, "run", "--rm", "--init", "--platform", "linux/amd64",
        "--cpus", "4", "--memory", "4g", "--memory-swap", "4g",
        "--pids-limit", "512", "--shm-size", "512m", "--network", "none",
        "--mount", f"type=bind,source={mount},target=/workspace",
        "--workdir", "/tmp", "-e", "PYTHONPATH=" + container_dev,
        "-e", "PYTHONDONTWRITEBYTECODE=1", "--entrypoint", "xvfb-run", args.image,
        "-a", "python3", "-u", container_dev + "/practice.py",
        "--package", container_package,
        "--scenes", container_dev + "/practice-scenes.json",
        "--output", container_output, "--only", args.stage, "--no-video",
    ]
    metadata = {
        "runner": 1,
        "stage": args.stage,
        "package": str(package_path),
        "package_sha256": sha256(package_path),
        "scenes": str(scene_path),
        "image": args.image,
        "platform": platform.platform(),
        "command": command,
        "started_at": datetime.now(timezone.utc).isoformat(),
    }
    write_metadata(output, metadata)
    try:
        result = subprocess.run(command, cwd=ROOT, check=False)
    except OSError as error:
        print(f"RUNNER_ERROR docker unavailable: {error}", file=sys.stderr)
        return EXIT_DOCKER
    if result.returncode:
        print(f"RUNNER_ERROR official run failed code={result.returncode}", file=sys.stderr)
        return EXIT_RUN
    code = validate(args)
    if code == EXIT_OK:
        print(f"RUNNER_RUN_OK stage={args.stage} evidence={output}")
    return code


def validate(args: argparse.Namespace) -> int:
    validator = ROOT / "scripts" / "validate_practice.py"
    result = subprocess.run(
        [sys.executable, str(validator), "--output", str(Path(args.output).resolve()),
         "--stage", args.stage], check=False
    )
    return EXIT_OK if result.returncode == 0 else EXIT_VALIDATE


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description=__doc__)
    sub = root.add_subparsers(dest="command", required=True)
    p = sub.add_parser("package", help="extract official package, overlay agent, and zip offline")
    p.add_argument("--source", default=str(DEV_PACKAGE))
    p.add_argument("--package-dir", default="practice-package")
    p.add_argument("--output", default="agent.zip")
    p.add_argument("--force", action="store_true")
    p.set_defaults(handler=package)
    r = sub.add_parser("run", help="run one official stage in Docker and preserve evidence")
    r.add_argument("--stage", choices=STAGES, required=True)
    r.add_argument("--package", help="reuse a previously built offline ZIP")
    r.add_argument("--package-dir", help="reuse an extracted official developer package")
    r.add_argument("--output", required=True)
    r.add_argument("--image", default=DEFAULT_IMAGE)
    r.add_argument("--docker", default="docker")
    r.set_defaults(handler=run_stage)
    v = sub.add_parser("validate", help="validate an existing evidence directory")
    v.add_argument("--stage", choices=STAGES, required=True)
    v.add_argument("--output", required=True)
    v.set_defaults(handler=validate)
    return root


if __name__ == "__main__":
    try:
        args = parser().parse_args()
        raise SystemExit(args.handler(args))
    except KeyboardInterrupt:
        raise SystemExit(EXIT_RUN)
