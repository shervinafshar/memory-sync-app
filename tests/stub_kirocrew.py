"""A stand-in for the `kirocrew` command, driven by a JSON file in $STUB_DB.

It understands only what memory-sync runs: memory export, import, backup, audit,
forget, create-store.
"""

import json
import os
import sys


def load():
    with open(os.environ["STUB_DB"], encoding="utf-8") as fh:
        return json.load(fh)


def save(db):
    with open(os.environ["STUB_DB"], "w", encoding="utf-8") as fh:
        json.dump(db, fh)


def store_of(db, name):
    return db["stores"].setdefault(name or "", {"semantic": [], "episodic": []})


def main(argv):
    db = load()
    args = [a for a in argv if a != "-v"]
    if args[:1] != ["memory"]:
        print("unsupported", file=sys.stderr)
        return 2
    cmd = args[1]
    rest = args[2:]
    store = None
    if "--store" in rest:
        i = rest.index("--store")
        store = rest[i + 1]
        del rest[i : i + 2]
    if cmd == "export":
        warn = db.get("export_warning")
        if warn:
            print(warn, file=sys.stderr)
        st = store_of(db, store)
        print(json.dumps({"semantic": st["semantic"], "episodic": st["episodic"], "events": []}))
        return 0
    if cmd == "import":
        path = rest[-1]
        db.setdefault("import_calls", []).append(store or "")
        if db.get("import_exit") and (store or "") in db.get("import_exit_stores", [store or ""]):
            # a hard failure: nothing is written, nothing is said about skipped rows
            save(db)
            print("Error: the store could not be opened.", file=sys.stderr)
            return db["import_exit"]
        with open(path, encoding="utf-8") as fh:
            payload = json.load(fh)
        st = store_of(db, store)
        sem = epi = skipped = 0
        for row in payload.get("semantic", []):
            key = row["key"]
            prefixes = ("pref.", "project.", "user.", "lesson.")
            import re
            bad_key = not re.match(r"^[a-z][a-z0-9_.]*[a-z0-9]$", key) or len(key) > 100
            if key in db.get("import_deleted", []):  # Kiro Crew keeps a deleted key and saves a proposal
                skipped += 1
                db["proposals"] = db.get("proposals", 0) + 1
                print("WARNING kiro_crew.vector_memory: Semantic write rejected for '%s': Conflicting update "
                      "saved for review (proposal %d); current fact retained" % (key, db["proposals"]), file=sys.stderr)
                continue
            if key in db.get("import_skip", []) or not key.startswith(prefixes) or bad_key:
                skipped += 1
                print("WARNING kiro_crew.vector_memory: Semantic write rejected for '%s': Value contains blocked content patterns" % key, file=sys.stderr)
                continue
            new = {
                "key": key,
                "value_json": row["value_json"],
                "confidence": row.get("confidence", 0.9),
                "source": row.get("source", "import"),
                "updated_at": "IMPORT-TIME",
                "is_deleted": 0,
            }
            st["semantic"] = [r for r in st["semantic"] if r["key"] != key] + [new]
            sem += 1
        for row in payload.get("episodic", []):
            text = row["text"].strip()
            if any(e["text"].strip() == text for e in st["episodic"]):
                skipped += 1
                continue
            st["episodic"].append(
                {"id": "id-%d" % len(st["episodic"]), "text": row["text"], "tags": row.get("tags"),
                 "importance": row.get("importance", 0.5), "created_at": "IMPORT-TIME"}
            )
            epi += 1
        db.setdefault("import_calls", []).append(sorted(r["key"] for r in payload.get("semantic", [])))
        save(db)
        print("Import complete:\n  Semantic: %d\n  Episodic: %d\n  Skipped:  %d" % (sem, epi, skipped))
        if skipped:
            print("Skipped %d row(s). A semantic row is written only with an allowed prefix." % skipped, file=sys.stderr)
        if skipped and not (sem or epi):
            print("Error: no row in %s was imported." % path, file=sys.stderr)  # as the real command does
            return 1
        return 0
    if cmd == "backup":
        if db.get("fail_backup"):
            print("backup failed", file=sys.stderr)
            return 1
        db["backups"] = db.get("backups", 0) + 1
        save(db)
        return 0
    if cmd == "audit":
        for code, name in db.get("audit", []):
            print("  [%s] %s" % (code, name))
        return 0
    if cmd == "forget":
        key = rest[-1]
        for st in db["stores"].values():
            st["semantic"] = [r for r in st["semantic"] if r["key"] != key]
        save(db)
        print("Forgotten.")
        return 0
    if cmd == "create-store":
        store_of(db, rest[-1])
        save(db)
        return 0
    print("unsupported memory command", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
