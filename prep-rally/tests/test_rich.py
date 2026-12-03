#!/usr/bin/env python3
"""Checks on the question data: python3 tests/test_rich.py (no server needed)."""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import server  # noqa: E402

PUBLIC = os.path.join(os.path.dirname(__file__), "..", "public")
failed = []


def check(name, ok, detail=""):
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" - {detail}" if detail and not ok else ""))
    if not ok:
        failed.append(name)


def picture_names(blocks):
    for b in blocks:
        if b["t"] == "fig":
            yield b["c"][0]
        elif b["t"] in ("list", "quote"):
            for item in b["c"]:
                yield from (s[0] for s in item if not isinstance(s, str))
        elif b["t"] != "table":
            yield from (s[0] for s in b["c"] if not isinstance(s, str))


QS = server.QUESTIONS
rich = [q for q in QS if q.get("rich")]
ids = [q["id"] for q in QS]
check("every question id is unique", len(set(ids)) == len(ids))
check("every multiple-choice question has four choices and a valid answer",
      all(len(q["choices"]) == 4 and 0 <= q["answer"] <= 3 for q in QS if q.get("type") != "spr"))
check("every typed-answer question has an answer", all(q.get("answers") for q in QS if q.get("type") == "spr"))

wrong = [q["id"] for q in QS if q.get("type") == "spr"
         and not all(server.grade_response(q, a) for a in q["answers"])]
check("Lumo's grader accepts every typed answer on file", not wrong, str(wrong[:5]))

missing = set()
for q in rich:
    parts = [q["rich"].get("passage") or [], q["rich"]["question"], q["rich"]["explanation"],
             *(q["rich"].get("choices") or [])]
    for blocks in parts:
        missing |= {n for n in picture_names(blocks) if not os.path.exists(os.path.join(PUBLIC, "qimg", f"{n}.png"))}
check("every picture a question uses is a file in public/qimg", not missing, str(sorted(missing)[:5]))

check("a pictured multiple-choice question has a picture-ready version of each choice",
      all(len(q["rich"]["choices"]) == 4 for q in rich if q.get("type") != "spr"))
check("all math questions are pictured (their equations are pictures)", all(q.get("rich") for q in QS if q["section"] == "math"))
check("what is sent before an answer never includes the explanation",
      all("explanation" not in (server.rich_for_play(q) or {}) for q in rich))
check("plain text is kept for search", all(q["question"].strip() and q["explanation"].strip() for q in QS))

print()
if failed:
    print(f"{len(failed)} failed")
    sys.exit(1)
print("All data checks passed")
