"""复制标准 Python 和指定公开依赖，供免安装版进程直接运行。"""

from importlib import metadata
from pathlib import Path
import shutil
import sys

from pip._vendor.packaging.requirements import Requirement
from pip._vendor.packaging.utils import canonicalize_name


IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", "test", "tests", "site-packages", "ensurepip", "idlelib")


def copy_runtime(source, target):
    target.mkdir(parents=True, exist_ok=True)
    for path in source.iterdir():
        if path.name in {"python.exe", "pythonw.exe", "LICENSE.txt"} or path.suffix.lower() == ".dll":
            shutil.copy2(path, target / path.name)
    for name in ("Lib", "DLLs", "tcl"):
        shutil.copytree(source / name, target / name, ignore=IGNORE)


def copy_dependencies(packages, requirements, target):
    installed = Path(sys.base_prefix) / "Lib" / "site-packages"
    found = {canonicalize_name(dist.metadata["Name"]): dist for dist in
             metadata.distributions(path=[str(installed), str(packages)])}
    pending = [Requirement(line) for line in requirements.read_text(encoding="utf8").splitlines() if line.strip()]
    copied = set()
    while pending:
        request = pending.pop()
        key = canonicalize_name(request.name)
        dist = found.get(key)
        if dist is None or not request.specifier.contains(dist.version):
            raise RuntimeError(f"缺少已固定的公开依赖 {request}")
        if key in copied:
            continue
        copied.add(key)
        for raw in dist.requires or ():
            dep = Requirement(raw)
            if dep.marker is None or dep.marker.evaluate({"extra": ""}):
                pending.append(dep)
        for relative in dist.files or ():
            # wheel 的 Scripts 入口位于包目录外，发行包直接调用应用脚本。
            if any(part in {"..", "__pycache__", "tests"} for part in relative.parts) or relative.suffix == ".pyc":
                continue
            source = Path(dist.locate_file(relative))
            if source.is_file():
                destination = target / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, destination)
    print(f"已打包标准 Python、Tcl/Tk 与 {len(copied)} 个公开依赖")


if __name__ == "__main__":
    output, libs, req = map(Path, sys.argv[1:])
    copy_runtime(Path(sys.base_prefix), output)
    copy_dependencies(libs, req, output / "Lib" / "site-packages")
