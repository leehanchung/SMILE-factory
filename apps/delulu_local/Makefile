PY = .venv/bin/python
APP = delulu.app/Contents
SWIFT_SOURCES = Desk.swift Checkpoints.swift Timeline.swift

.PHONY: setup app check
setup:
	uv sync --frozen --python 3.14
	$(PY) codex_project.py
	$(PY) -m delulu.store

app:
	mkdir -p $(APP)/MacOS
	cp Info.plist $(APP)
	swiftc -parse-as-library -target arm64-apple-macos14.0 $(SWIFT_SOURCES) -o $(APP)/MacOS/delulu
	codesign --force --sign - delulu.app

check:
	.venv/bin/ruff check .
	$(PY) -m unittest discover -s tests
	$(PY) verify_local.py
	swiftc -parse-as-library -typecheck $(SWIFT_SOURCES)
