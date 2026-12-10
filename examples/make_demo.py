"""Build a demo decision queue in a folder, for trying the Orca panel or taking screenshots.

    uv run --no-project python examples/make_demo.py /tmp/dq-demo [--lang en|ko]

Every card goes through the queue tool (in, add, submit, event), so the log is a real, healthy queue.
Times are relative to now, so deadlines and waiting times look fresh. The folder must be empty or missing.
"""

import argparse
import json
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
QUEUE = HERE.parent / "skills" / "decision-queue" / "scripts" / "queue.py"

TEXT = {
    "en": {
        "cache": {
            "ask": "Can we put Redis in front of /v1/search before Friday's load test?",
            "title": "API response cache: Redis or not",
            "why": "The load test starts at 18:00 and the cache has to be decided before the config freeze",
            "person": "Accepting search results up to 5 minutes stale is a product call, not a code call",
            "rec_why": "72% of searches repeat within 10 minutes, so a 5 minute TTL takes most of the load the test will hit",
            "who": "backend lead",
            "facts": [
                ("p95 of /v1/search is 840 ms at 200 rps", "load test report from last week"),
                ("72% of search calls repeat a query from the last 10 minutes", "access log sample, 50k requests"),
            ],
            "unknown": ["how stale results may be for the pricing filter"],
            "options": [
                ("redis", "Add Redis, 5 min TTL", "adds a Redis cache in front of /v1/search with a 5 minute TTL"),
                ("memory", "In-process cache only", "adds a 60 s in-memory cache in each API instance, no new service"),
                ("none", "No cache this release", "leaves search as it is and runs the load test without a cache"),
            ],
            "recommended": "redis",
            "due": "load test",
        },
        "notes": {
            "ask": "Can someone post the 2.8 release notes in the announcements channel?",
            "title": "Post the 2.8 release notes",
            "why": "Support is answering questions about the new export button",
            "person": "It goes out in the announcements channel under your name",
            "rec_why": "The draft matches the 2.8 milestone, and support needs it today",
            "who": "support lead",
            "facts": [("the draft lists all 6 merged changes", "compared with the 2.8 milestone")],
            "options": [
                ("post", "Post as drafted", "posts the drafted notes in the announcements channel"),
                ("hold", "Hold until the docs ship", "keeps the draft and posts after the docs update"),
            ],
        },
        "previews": {
            "ask": "There are 14 preview environments older than 30 days.",
            "title": "Delete 14 stale preview environments",
            "why": "They cost about $210 a month and none had traffic in 30 days",
            "person": "Deleting environments and their databases cannot be undone",
            "rec_why": "None had a request in 30 days, and they cost about $210 a month",
            "who": "infra watch",
            "facts": [("no requests to any of the 14 in 30 days", "load balancer metrics")],
            "unknown": ["whether anyone keeps test data in them"],
            "options": [
                ("delete", "Delete all 14", "deletes the 14 preview environments and their databases"),
                ("keep", "Keep for now", "leaves them and asks again in two weeks"),
            ],
        },
        "merge": {
            "ask": "PR #42 (rate limiter) is approved and green.",
            "title": "Merge PR #42: per-key rate limiter",
            "why": "Approved by two reviewers, CI passed",
            "person": "Merging to main ships with the next deploy, and the load test is still pending",
            "rec_why": "Two approvals and green CI on the last commit",
            "who": "review bot",
            "facts": [("CI passed on the last commit", "checks on PR #42")],
            "options": [
                ("merge", "Squash and merge", "squash-merges PR #42 into main"),
                ("wait", "Wait for the load test", "merges after the load test results"),
            ],
        },
        "running": ("Rotate the staging API keys", "rotates the staging keys"),
        "done": ("Pin Node to 22 in CI", "pins Node 22 in the CI image"),
        "working": "rotating keys",
        "finished": "pinned and CI is green",
    },
    "ko": {
        "cache": {
            "ask": "금요일 부하 시험 전에 /v1/search 앞에 Redis 를 둘까요?",
            "title": "API 응답 캐시: Redis 를 둘지",
            "why": "부하 시험이 18:00 에 시작하고 설정 동결 전에 캐시를 정해야 한다",
            "person": "검색 결과가 최대 5분 늦어도 되는지는 코드가 아니라 제품이 정할 일이다",
            "rec_why": "검색의 72% 가 10분 안에 같은 질의를 되풀이해서, 5분 TTL 로 부하 시험의 대부분을 받아 낸다",
            "who": "백엔드 리드",
            "facts": [
                ("/v1/search 의 p95 는 200 rps 에서 840 ms", "지난주 부하 시험 보고서"),
                ("검색 호출의 72% 가 10분 안의 같은 질의", "접근 로그 표본 5만 건"),
            ],
            "unknown": ["가격 필터 결과가 얼마나 오래된 값이어도 되는지"],
            "options": [
                ("redis", "Redis 추가, TTL 5분", "/v1/search 앞에 TTL 5분 Redis 캐시를 둔다"),
                ("memory", "프로세스 안 캐시만", "API 인스턴스마다 60초 메모리 캐시를 둔다. 새 서비스 없음"),
                ("none", "이번 릴리스는 캐시 없음", "검색은 그대로 두고 캐시 없이 부하 시험을 한다"),
            ],
            "recommended": "redis",
            "due": "부하 시험",
        },
        "notes": {
            "ask": "2.8 릴리스 노트를 공지 채널에 올려 줄 수 있나요?",
            "title": "2.8 릴리스 노트 게시",
            "why": "지원 팀이 새 내보내기 버튼 문의에 답하고 있다",
            "person": "당신 이름으로 공지 채널에 나간다",
            "rec_why": "초안이 2.8 마일스톤과 맞고, 지원 팀이 오늘 필요로 한다",
            "who": "지원 리드",
            "facts": [("초안에 머지된 변경 6건이 모두 있다", "2.8 마일스톤과 대조")],
            "options": [
                ("post", "초안대로 게시", "초안을 공지 채널에 올린다"),
                ("hold", "문서가 나올 때까지 보류", "초안을 두고 문서 갱신 뒤 올린다"),
            ],
        },
        "previews": {
            "ask": "30일 넘은 미리보기 환경이 14개 있습니다.",
            "title": "오래된 미리보기 환경 14개 삭제",
            "why": "한 달에 약 $210 가 들고 30일 동안 트래픽이 없었다",
            "person": "환경과 데이터베이스를 지우면 되돌릴 수 없다",
            "rec_why": "30일 동안 요청이 한 건도 없었고 한 달에 약 $210 가 든다",
            "who": "인프라 감시",
            "facts": [("14개 모두 30일 동안 요청이 없다", "로드 밸런서 지표")],
            "unknown": ["누가 시험 데이터를 두고 쓰는지"],
            "options": [
                ("delete", "14개 모두 삭제", "미리보기 환경 14개와 그 데이터베이스를 지운다"),
                ("keep", "지금은 둔다", "그대로 두고 2주 뒤 다시 묻는다"),
            ],
        },
        "merge": {
            "ask": "PR #42(속도 제한)가 승인됐고 CI 가 통과했습니다.",
            "title": "PR #42 머지: 키별 속도 제한",
            "why": "리뷰어 두 명이 승인했고 CI 가 통과했다",
            "person": "main 에 머지하면 다음 배포에 실리는데 부하 시험이 아직이다",
            "rec_why": "리뷰어 두 명이 승인했고 마지막 커밋의 CI 가 통과했다",
            "who": "리뷰 봇",
            "facts": [("마지막 커밋의 CI 가 통과했다", "PR #42 의 체크")],
            "options": [
                ("merge", "스쿼시 머지", "PR #42 를 main 에 스쿼시 머지한다"),
                ("wait", "부하 시험 뒤", "부하 시험 결과를 보고 머지한다"),
            ],
        },
        "running": ("스테이징 API 키 교체", "스테이징 키를 교체한다"),
        "done": ("CI 의 Node 를 22 로 고정", "CI 이미지에서 Node 22 로 고정한다"),
        "working": "키 교체 중",
        "finished": "고정했고 CI 통과",
    },
}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("dir")
    ap.add_argument("--lang", choices=("en", "ko"), default="en")
    a = ap.parse_args()
    t = TEXT[a.lang]
    root = Path(a.dir).resolve()
    if root.exists() and any(root.iterdir()):
        sys.exit(f"refused: {root} is not empty")
    (root / ".agent").mkdir(parents=True, exist_ok=True)
    (root / ".agent" / "decision-queue.toml").write_text('queue_dir = ".decision-queue"\n')
    now = datetime.now().astimezone().replace(microsecond=0)
    ago = lambda m: (now - timedelta(minutes=m)).isoformat()
    later = lambda m: (now + timedelta(minutes=m)).isoformat()
    tmp = Path(tempfile.mkdtemp(prefix="dq-demo-"))

    def q(*args: str) -> str:
        r = subprocess.run([sys.executable, str(QUEUE), "--project", str(root), *args], capture_output=True, text=True)
        if r.returncode != 0:
            sys.exit(f"queue {' '.join(args)}: {r.stderr.strip()}")
        return r.stdout.strip()

    def body(name: str, data: dict) -> str:
        f = tmp / f"{name}.json"
        f.write_text(json.dumps(data, ensure_ascii=False))
        return str(f)

    def put(cid: str, kind: str, risk: str, c: dict, mins: int, via: str = "watch", **extra) -> None:
        where = f"chat://team/{cid}"
        n = int(q("in", body(f"in-{cid}", {"via": via, "who": c["who"], "where": where, "at": ago(mins), "text": c["ask"]})))
        recommended = c.get("recommended", c["options"][0][0])
        card = {
            "id": cid, "kind": kind, "risk": risk, "title": c["title"], "why_now": c["why"],
            "why_person": c.get("person") or c["why"],
            "source": {"who": c["who"], "where": where, "in": n, "via": via, "at": ago(mins)},
            "context": {
                "quote": {"text": c["ask"], "link": where},
                "checked": [{"fact": f, "how": h, "at": ago(mins)} for f, h in c.get("facts", [])],
                "unknown": [{"what": u} for u in c.get("unknown", [])],
            },
            "options": [{"key": k, "label": lb, "effect": ef,
                         **({"recommended": True, "why": c.get("rec_why") or c["why"]} if k == recommended else {})}
                        for k, lb, ef in c["options"]],
            "target": {"key": f"demo#{cid}", "value": c["title"], "observed": "demo"},
            **extra,
        }
        q("add", body(cid, card))

    put("api-cache", "choice", "internal", t["cache"], 35,
        due={"at": later(50), "what": t["cache"]["due"], "from": t["cache"]["why"]}, blocks=["load-test"])
    put("release-notes", "post", "external", t["notes"], 52, waiting={"who": t["notes"]["who"], "since": ago(52)})
    put("stale-previews", "delete", "irreversible", t["previews"], 180)
    put("merge-42", "merge", "irreversible", t["merge"], 95)

    # one card handed to a working session and one the hub finished, so the board shows all three groups
    for cid, (title, effect), mins in (("rotate-keys", t["running"], 40), ("pin-node", t["done"], 300)):
        put(cid, "todo", "internal", {"ask": title, "title": title, "why": title, "who": t["cache"]["who"],
                                       "options": [("go", title, effect)]}, mins)
        card = json.loads((root / ".decision-queue" / "cards" / f"{cid}.json").read_text())
        q("submit", cid, "go", "--hash", card["hashes"]["go"], "--by", "orca-panel")
        if cid == "pin-node":
            q("event", "running", cid, body(f"g-{cid}", {"text": t["working"]}))
            q("event", "result", cid, body(f"d-{cid}", {"outcome": "done", "text": t["finished"], "by": "hub"}))
        else:
            q("event", "handoff", cid, body(f"h-{cid}", {"session": "infra", "text": t["working"]}))
    total = sum(1 for _ in (root / ".decision-queue" / "events.jsonl").open())
    q("ack", str(total))
    print(root)


if __name__ == "__main__":
    main()
