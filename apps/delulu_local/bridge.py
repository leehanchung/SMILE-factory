"""Private IPC between delulu.app and the local workspace. stdin/stdout only."""

import json
import os
import signal
import sqlite3
import subprocess
import sys
from pathlib import Path

from delulu import chat, checkpoints, cloud, personal, timeline, traces, vault
from delulu.store import DB, VAULT, collect


def history(query):
    out = []
    for item in personal.recent(query, 90):
        tag = "Modal" if item["modal"] else item["provider"]
        headline = ("Cloud · " if item["cloud"] else "") + (item["project"] or tag)
        out.append(
            {
                "id": item["id"],
                "title": item["title"],
                "tag": tag,
                "detail": f"{headline}  ·  {item['when'][:16].replace('T', ' ')}",
            }
        )
    return out


def items(section, query):
    if section == "Notes":
        if not query:
            query = "delulu"
        return [
            {
                "id": n["path"],
                "title": n["title"],
                "tag": "note",
                "detail": n["path"],
                "snippet": n["snippet"],
            }
            for n in personal.search_notes(query, 35)
        ]
    if section == "Briefings":
        brief = personal.briefing(limit=100)
        return [
            {
                "id": str(i),
                "title": b["title"],
                "tag": b["urgency"],
                "detail": b["ts"][:16],
                "body": b["why"] + "\n\n" + b["source"],
            }
            for i, b in enumerate(brief["recent_findings"])
            if query.casefold() in (b["title"] + b["why"]).casefold()
        ]
    return history(query)


def preview(section, key):
    if section == "Notes":
        return {"text": vault.read(VAULT, key)}
    entry = traces.get(DB, key)
    if not entry:
        raise ValueError("Session moved. Refresh to see its current location.")
    source = entry["path"]
    if not Path(source).is_file():
        archive = traces.archive_folder(DB)
        source = str(archive / f"{key}.jsonl.zst") if archive else None
    msgs = entry["messages"]
    lines = [("You" if m["role"] == "user" else entry["provider"]) + "\n" + m["text"] for m in msgs]
    return {
        "text": "\n\n".join(lines)[-50000:],
        "source": source,
        "native": entry["provider"] if chat.native(entry, entry["provider"]) else None,
    }


def main(req):
    action = req["action"]
    if action == "codexProject":
        import codex_project

        return {"text": str(codex_project.install())}
    if action == "projects":
        return cloud.modal()
    if action == "modal":
        return cloud.modal(req["project"])
    if action == "paste":
        return cloud.save_return(req["title"], req["body"])
    if action == "pull":
        result = cloud.pull(req["alias"].strip(), req["link"].strip(), req["provider"])
        return result
    if action == "portable":
        result = personal.context(req["id"], budget=6000)
        lines = ["Original request", result["original_request"], "Recent conversation (partial)"]
        lines.extend(m["role"] + "\n" + m["text"] for m in result["recent_messages"])
        return {"text": "\n\n".join(lines)}
    if action == "scan":
        return collect()
    if action == "status":
        brief = personal.briefing()
        return dict(**personal.health(), last=brief["last_sweep"], running=DB.exists())
    if action == "list":
        return {"items": items(req["section"], req.get("query", ""))}
    if action == "timeline":
        return {"eventsList": timeline.events(DB, req["id"])}
    if action == "preview":
        return preview(req["section"], req["id"])
    if action == "checkpoints":
        return {"checkpoints": checkpoints.listing()}
    if action == "checkpointCreate":
        point = checkpoints.create(req["id"], req["label"], req["note"])
        return {"id": point["id"], "checkpoints": checkpoints.listing()}
    if action == "checkpointLink":
        result = traces.get(DB, req["trace"])
        if not result:
            raise ValueError("Selected session unavailable. Refresh and try again.")
        checkpoints.link(req["id"], result["provider"], req["trace"])
        return {"checkpoints": checkpoints.listing()}
    if action == "checkpointPortable":
        return {"text": checkpoints.portable(req["id"])}
    if action in ("jobs", "ask"):
        from delulu import jobs

        return {"jobs": jobs.listing()} if action == "jobs" else jobs.start(req)
    raise ValueError("Unknown operation")


if __name__ == "__main__":
    os.umask(0o077)
    if sys.argv[1:2] == ["phone"]:
        from delulu.phone import connect

        connect(*sys.argv[2:])
    else:
        signal.signal(signal.SIGTERM, lambda *_: chat.cancel.set())
        try:
            result = main(json.load(sys.stdin))
        except subprocess.CalledProcessError:
            result = {"error": "Check the SSH host, Python 3 and session ID. No import completed."}
        except subprocess.TimeoutExpired:
            result = {"error": "Timed out connecting to the remote machine."}
        except ValueError as exc:
            result = {"error": str(exc)[:300]}
        except (OSError, sqlite3.Error, KeyError, TypeError, StopIteration) as exc:
            result = {
                "error": f"{type(exc).__name__} while reading local data. Refresh and try again."
            }
        print(json.dumps(result, ensure_ascii=False))
