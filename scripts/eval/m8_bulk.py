# -*- coding: utf-8 -*-
"""M8 (F6 50권 일괄 처리) 측정, 이어서 M9 (F7 되돌리기)도 실제 데이터로 확인.

계획서 지표
  M8: 50권 일괄 처리 3분 이내, 자동 적용 정밀도 98% 이상
  M9: 되돌리기 후 원래 값과 100% 일치

사용법 (자세한 순서는 eval/README.md의 "M8·M9" 절)
  1) 시험 서재 만들기 (평가용 50권, 제목·저자만 있고 나머지는 빈 칸)
       python scripts/eval/m8_bulk.py make-library ../m8-library
  2) 서버를 켜고 관리자 화면에서 그 폴더를 서재로 연결
  3) 측정
       python scripts/eval/m8_bulk.py run --library ../m8-library --revert

자동 적용이 맞았는지 판정 (F9 evallib 규칙 그대로)
  - F6가 ISBN을 채웠으면: 정답표 isbn13 또는 isbn13_alt와 같으면 정답, 아니면 오답
  - ISBN 없이 적용됐으면: 채운 출판사가 정답표와 같으면 정답, 다르면 오답, 비교할 것이 없으면 판정 불가
정밀도 = 정답 / (정답 + 오답). 판정 불가는 따로 센다.
"""

import argparse
import csv
import datetime
import getpass
import json
import os
import pathlib
import shutil
import sqlite3
import sys
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import evallib  # noqa: E402
from collect import Client, read_samples, EVAL_DIR, REPO_DIR  # noqa: E402

MAP_FILE = "m8_books.json"          # 서재 book id -> 표본 id
TIME_LIMIT_S = 180                   # M8: 3분
PRECISION_TARGET = 0.98              # M8: 98%
FINISHED = {1, 3, 4, 5}              # STAT_FAIL, STAT_FINISH_SUCCESS, STAT_ENDED, STAT_CANCELLED


# ---------------------------------------------------------------------------
# 1) 시험 서재
# ---------------------------------------------------------------------------

def make_library(target, samples):
    if os.path.exists(os.path.join(target, "metadata.db")):
        raise SystemExit("{} 에 이미 서재가 있음. 새 폴더를 지정하세요.".format(target))
    os.makedirs(target, exist_ok=True)
    shutil.copy(os.path.join(REPO_DIR, "library", "metadata.db"), os.path.join(target, "metadata.db"))
    db = sqlite3.connect(os.path.join(target, "metadata.db"))
    db.create_function("title_sort", 1, lambda t: t)
    db.create_function("uuid4", 0, lambda: str(uuid.uuid4()))
    mapping = {}
    for sample in samples:
        title, author = sample["title"].strip(), sample["authors"].split("&")[0].strip() or "Unknown"
        book_id = db.execute("INSERT INTO books (title, author_sort, pubdate, path, has_cover, last_modified) "
                             "VALUES (?, ?, '0101-01-01 00:00:00+00:00', '', 0, ?)",
                             (title, author, "2026-01-01 00:00:00+00:00")).lastrowid
        path = "{}/{} ({})".format(_safe(author), _safe(title), book_id)
        db.execute("UPDATE books SET path=? WHERE id=?", (path, book_id))
        os.makedirs(os.path.join(target, path), exist_ok=True)
        for name in [a.strip() for a in sample["authors"].split("&") if a.strip()] or ["Unknown"]:
            row = db.execute("SELECT id FROM authors WHERE name=?", (name,)).fetchone()
            author_id = row[0] if row else db.execute("INSERT INTO authors (name, sort) VALUES (?, ?)",
                                                      (name, name)).lastrowid
            db.execute("INSERT INTO books_authors_link (book, author) VALUES (?, ?)", (book_id, author_id))
        mapping[str(book_id)] = sample["id"]
    db.commit()
    db.close()
    with open(os.path.join(target, MAP_FILE), "w", encoding="utf-8") as f:
        json.dump(mapping, f, ensure_ascii=False, indent=1)
    return mapping


def _safe(text):
    return "".join(c if c not in '\\/:*?"<>|' else "_" for c in text)[:60].strip() or "_"


# ---------------------------------------------------------------------------
# 서재 읽기 (서버가 켜져 있어도 읽기만 하므로 안전)
# ---------------------------------------------------------------------------

def snapshot(library):
    """book id -> 비교할 수 있는 메타데이터 (M9 확인용)."""
    # 읽기 전용으로 연다. as_uri()는 윈도우 경로(C:\...)와 한글 폴더 이름도 올바른 주소로 바꾼다
    db = sqlite3.connect(pathlib.Path(library, "metadata.db").resolve().as_uri() + "?mode=ro", uri=True)
    out = {}
    for book_id, title, pubdate, has_cover, path in db.execute(
            "SELECT id, title, pubdate, has_cover, path FROM books ORDER BY id"):
        q = lambda sql: [r[0] for r in db.execute(sql, (book_id,))]  # noqa: E731
        cover = os.path.join(library, path, "cover.jpg")
        out[str(book_id)] = {
            "title": title,
            "authors": q("SELECT a.name FROM authors a JOIN books_authors_link l ON l.author=a.id WHERE l.book=?"),
            "publisher": q("SELECT p.name FROM publishers p JOIN books_publishers_link l ON l.publisher=p.id "
                           "WHERE l.book=?"),
            "pubdate": (pubdate or "")[:10],
            "comments": q("SELECT text FROM comments WHERE book=?"),
            "identifiers": sorted(db.execute("SELECT type, val FROM identifiers WHERE book=?", (book_id,)).fetchall()),
            "tags": sorted(q("SELECT t.name FROM tags t JOIN books_tags_link l ON l.tag=t.id WHERE l.book=?")),
            "has_cover": bool(has_cover),
            "cover_size": os.path.getsize(cover) if os.path.isfile(cover) else None,
        }
    db.close()
    return out


def judge(state, gold):
    """자동 적용된 책 하나: ('correct' | 'wrong' | 'unknown', 근거)."""
    isbns = [v for t, v in state["identifiers"] if t.lower() == "isbn"]
    record = {"title": state["title"], "authors": state["authors"],
              "publisher": state["publisher"][0] if state["publisher"] else "",
              "identifiers": {"isbn": isbns[0]} if isbns else {}}
    if isbns:
        kind = evallib.match_kind(record, gold)
        return ("correct", kind) if kind in ("isbn", "isbn_alt") else ("wrong", "isbn " + isbns[0])
    if record["publisher"]:
        same = evallib.field_correct(record, gold, "publisher")
        if same is not None:
            return ("correct", "publisher") if same else ("wrong", "publisher " + record["publisher"])
    return "unknown", "ISBN·출판사 없음"


# ---------------------------------------------------------------------------
# 2) 측정
# ---------------------------------------------------------------------------

def run(args):
    with open(os.path.join(args.library, MAP_FILE), encoding="utf-8") as f:
        mapping = json.load(f)
    gold = {g["id"]: g for g in csv.DictReader(open(os.path.join(EVAL_DIR, "gold.csv"), encoding="utf-8-sig"))}
    before = snapshot(args.library)
    if set(before) != set(mapping):
        raise SystemExit("서재가 make-library로 만든 상태가 아님 (책 목록이 다름)")
    filled = [b for b, s in before.items() if s["publisher"] or s["identifiers"] or s["comments"] or s["has_cover"]]
    if filled:
        raise SystemExit("이미 정보가 채워진 책이 {}권 있음. 새 서재로 다시 측정하세요.".format(len(filled)))

    password = os.environ.get("EVAL_PASSWORD") or getpass.getpass("{} 비밀번호: ".format(args.user))
    client = Client(args.server)
    client.login(args.user, password)
    wanted = [p.strip() for p in args.providers.split(",") if p.strip()]
    available = client.providers()
    missing = [p for p in wanted if p not in {p["id"] for p in available}]
    if missing:
        raise SystemExit("서버에 없는 제공처: {}".format(", ".join(missing)))
    original = {p["id"]: p["active"] for p in available}
    for provider in available:
        client.set_provider(provider["id"], provider["id"] in wanted)

    try:
        book_ids = sorted(int(b) for b in mapping)
        started = time.monotonic()
        r = client.http.post(client.server + "/metadata/bulk", json={"book_ids": book_ids},
                             headers={"X-CSRFToken": client.csrf}, timeout=60)
        if r.status_code != 202:
            raise SystemExit("일괄 가져오기 시작 실패: HTTP {} {}".format(r.status_code, r.text[:200]))
        task_id = r.json()["task_id"]
        print("작업 시작: {}권, task {}".format(len(book_ids), task_id))
        status = {}
        while True:
            status = client.http.get(client.server + "/metadata/bulk/" + task_id, timeout=60).json()
            print("\r  진행 {:3.0f}%  {:5.1f}초".format(status["progress"] * 100, time.monotonic() - started), end="")
            if status["status"] in FINISHED:
                break
            time.sleep(1)
        elapsed = time.monotonic() - started
        print()
    finally:
        for provider_id, active in original.items():
            client.set_provider(provider_id, active)

    after = snapshot(args.library)
    rows = []
    for entry in status["results"]:
        book_id = str(entry["book_id"])
        sample_id = mapping[book_id]
        verdict, why = ("", "")
        if entry["result"] == "applied":
            verdict, why = judge(after[book_id], gold[sample_id])
        rows.append({"id": sample_id, "book_id": book_id, "title": before[book_id]["title"],
                     "result": entry["result"], "score": entry.get("score"), "source": entry.get("source", ""),
                     "fields": ",".join(entry.get("fields") or []), "verdict": verdict, "why": why,
                     "error": entry.get("error", "")})
    correct = sum(r["verdict"] == "correct" for r in rows)
    wrong = sum(r["verdict"] == "wrong" for r in rows)
    judged = correct + wrong
    precision = correct / judged if judged else None
    summary = {
        "task_id": task_id, "books": len(book_ids), "providers": wanted, "elapsed_s": round(elapsed, 1),
        "counts": status["counts"], "auto_applied": sum(r["result"] == "applied" for r in rows),
        "correct": correct, "wrong": wrong, "unknown": sum(r["verdict"] == "unknown" for r in rows),
        "precision": round(precision, 4) if precision is not None else None,
        "covers_saved": sum(1 for b in after if after[b]["has_cover"]),
        "m8_time_ok": elapsed <= TIME_LIMIT_S,
        "m8_precision_ok": precision is not None and precision >= PRECISION_TARGET,
    }

    if args.revert:
        r = client.http.post(client.server + "/metadata/bulk/{}/revert".format(task_id),
                             headers={"X-CSRFToken": client.csrf}, timeout=120)
        undo = r.json()
        restored = snapshot(args.library)
        differ = [mapping[b] for b in before if restored[b] != before[b]]
        summary["m9"] = {"reverted_fields": undo.get("reverted"), "skipped": undo.get("skipped"),
                         "failed": undo.get("failed"), "books_differ": differ,
                         "match_rate": round(1 - len(differ) / len(before), 4), "ok": not differ}

    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = os.path.join(EVAL_DIR, "results", "m8")
    os.makedirs(out_dir, exist_ok=True)
    base = os.path.join(out_dir, "m8_" + stamp)
    summary["measured_at"] = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    summary["git_commit"] = os.environ.get("EVAL_SERVER_COMMIT", "")
    with open(base + ".json", "w", encoding="utf-8", newline="\n") as f:
        json.dump({"summary": summary, "books": rows}, f, ensure_ascii=False, indent=1)
    with open(base + ".csv", "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    print_summary(summary)
    print("저장: {}.json, .csv".format(os.path.relpath(base, REPO_DIR)))
    return 0 if summary["m8_time_ok"] and summary["m8_precision_ok"] else 1


def print_summary(s):
    mark = lambda ok: "통과" if ok else "미달"  # noqa: E731
    c = s["counts"]
    print("\n== M8: F6 {}권 일괄 처리 ==".format(s["books"]))
    print("시간       {}초 (목표 {}초 이하) -> {}".format(s["elapsed_s"], TIME_LIMIT_S, mark(s["m8_time_ok"])))
    print("결과       적용 {} / 검토 대기 {} / 변경 없음 {} / 결과 없음 {} / 실패 {}".format(
        c["applied"], c["pending"], c["unchanged"], c["no_match"], c["failed"]))
    precision = "-" if s["precision"] is None else "{:.1%}".format(s["precision"])
    print("정밀도     {} (정답 {} / 오답 {}, 판정 불가 {}) 목표 98% 이상 -> {}".format(
        precision, s["correct"], s["wrong"], s["unknown"], mark(s["m8_precision_ok"])))
    print("표지 저장  {}권".format(s["covers_saved"]))
    if "m9" in s:
        m9 = s["m9"]
        print("\n== M9: F7 되돌리기 ==")
        print("복원 {}칸, 건너뜀 {}, 실패 {}".format(m9["reverted_fields"], m9["skipped"], m9["failed"]))
        print("원래 값과 일치 {:.1%} -> {}{}".format(m9["match_rate"], mark(m9["ok"]),
                                               "" if m9["ok"] else " (다른 책: {})".format(", ".join(m9["books_differ"]))))


def main(argv=None):
    parser = argparse.ArgumentParser(description="M8 (F6 일괄 처리)·M9 (F7 되돌리기) 측정")
    sub = parser.add_subparsers(dest="command", required=True)
    make = sub.add_parser("make-library", help="평가용 50권으로 시험 서재 만들기")
    make.add_argument("target", help="만들 폴더 (비어 있어야 함)")
    make.add_argument("--samples", default=os.path.join(EVAL_DIR, "samples_test.csv"))
    measure = sub.add_parser("run", help="일괄 가져오기 실행·채점")
    measure.add_argument("--library", required=True, help="make-library로 만든 폴더 (서버에 연결한 서재)")
    measure.add_argument("--providers", default="kakao,nlgo", help="켤 제공처 (기본: 국내 제공처)")
    measure.add_argument("--server", default="http://127.0.0.1:8083")
    measure.add_argument("--user", default="admin")
    measure.add_argument("--revert", action="store_true", help="측정 뒤 되돌리기까지 해서 M9도 확인")
    args = parser.parse_args(argv)

    if args.command == "make-library":
        mapping = make_library(args.target, read_samples(args.samples))
        print("{}권 서재를 만들었습니다: {}".format(len(mapping), os.path.abspath(args.target)))
        print("관리자 > 데이터베이스 설정에서 이 폴더를 서재로 연결하세요.")
        return 0
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
