"""Install or verify a private, content-addressed local MCP snapshot."""

import hashlib
import os
import shutil
import stat
import sys
import tempfile
from pathlib import Path

MODULES = (
    "__init__",
    "bronze",
    "checkpoints",
    "extras",
    "locations",
    "personal",
    "retention",
    "smile_handoff",
    "store",
    "traces",
    "vault",
)
SITE = ".venv/lib/python3.14/site-packages"


def _directory(path, private=False):
    info = path.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_mode & (0o077 if private else 0o022)
    ):
        raise PermissionError("Unsafe MCP directory.")


def _tree(folder, *, source=False):
    _directory(folder, private=not source)
    for path in folder.iterdir():
        if path.is_symlink():
            raise PermissionError("MCP dependencies must be self-contained.")
        if source:
            if path.name in {"__pycache__", "_virtualenv.pth"} or path.suffix == ".pyc":
                continue
            if path.suffix in {".pth", ".egg-link"} or path.name.startswith("__editable__"):
                raise ValueError("Use a non-editable delulu virtual environment.")
        if path.is_dir():
            yield from _tree(path, source=source)
        else:
            yield path


def _digest(files, private=False):
    result = hashlib.sha256()
    for key, path in sorted(files.items()):
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as file:
            info = os.fstat(file.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_mode & (0o077 if private else 0o022)
                or (private and info.st_nlink != 1)
            ):
                raise PermissionError("Unsafe MCP source or installed file.")
            result.update(os.fsencode(key) + b"\0")
            result.update(hashlib.file_digest(file, "sha256").digest())
    return result.hexdigest()


class Snapshot:
    def __init__(self, app: Path, data: Path):
        self.base = data / "mcp"
        self.python = (app / ".venv/bin/python").resolve(strict=True)
        if (
            self.python != Path(sys.executable).resolve(strict=True)
            or self.python.is_relative_to(app)
            or not self.python.is_file()
            or not os.access(self.python, os.X_OK)
            or self.python.stat().st_mode & 0o022
            or self.python.stat().st_uid not in (0, os.getuid())
        ):
            raise PermissionError(
                "Run setup with the delulu venv and a base Python outside the checkout."
            )
        site = app / SITE
        for folder in (site, app / "delulu", app / "ops"):
            if folder.resolve(strict=True) != folder:
                raise PermissionError("Refusing linked MCP sources.")
        self.files = {f"delulu/{name}.py": app / f"delulu/{name}.py" for name in MODULES}
        self.files.update(
            {name: app / name for name in ("tools_server.py", "uv.lock", "pyproject.toml")}
        )
        self.files["serve.py"] = app / "ops/serve.py"
        for path in _tree(site, source=True):
            self.files[f"deps/{path.relative_to(site)}"] = path
        if "deps/mcp/__init__.py" not in self.files:
            raise ValueError("Run the frozen delulu setup first. The MCP dependency is missing.")
        self.path = self.base / _digest(self.files)
        self.args = ["-IBS", str(self.path / "serve.py")]

    def verify(self, path=None):
        path = path or self.path
        if path.resolve(strict=True) != path:
            raise PermissionError("Refusing a linked MCP snapshot.")
        _directory(self.base.parent, private=True)
        _directory(self.base, private=True)
        installed = {str(item.relative_to(path)): item for item in _tree(path)}
        if (
            installed.keys() != self.files.keys()
            or _digest(installed, private=True) != self.path.name
        ):
            raise ValueError("Installed MCP snapshot differs from the expected files.")

    def publish(self):
        if self.base.resolve() != self.base:
            raise PermissionError("Refusing a linked MCP destination.")
        for folder in (self.base.parent, self.base):
            folder.mkdir(mode=0o700, exist_ok=True)
            _directory(folder, private=True)
        if self.path.exists():
            self.verify()
            return
        with tempfile.TemporaryDirectory(dir=self.base) as work:
            staging = Path(work) / "snapshot"
            staging.mkdir(mode=0o700)
            for item, source in self.files.items():
                target = staging / item
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                shutil.copyfile(source, target, follow_symlinks=False)
                if target.is_symlink():
                    raise PermissionError("Refusing a linked MCP source.")
                target.chmod(0o600)
            for directory, _, _ in staging.walk():
                directory.chmod(0o700)
            self.verify(staging)
            staging.rename(self.path)
