# -*- coding: utf-8 -*-
# 지표 M7 장애 내성 시험 (F4)
#   제공처 1곳을 30초 지연시켰을 때, 시간 제한 + 1초 이내에 나머지 결과가 나오는지
#   10회 반복해서 확인한다. (계획서 표 2, 이슈 #6 완료 기준)
#
# 실행 방법 (저장소 맨 위 폴더에서, 약 1분 20초 걸린다):
#     python tests/m7_fault_injection.py
# 결과를 증빙으로 남기려면:
#     python tests/m7_fault_injection.py > m7_result.txt
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cps.services.parallel_runner import (  # noqa: E402
    DEFAULT_TIMEOUT,
    STATUS_OK,
    STATUS_TIMEOUT,
    run_providers,
)

RUNS = 10
DELAY = 30  # 일부러 늦게 만들 시간 (초)


class FakeProvider:
    def __init__(self, provider_id, results, delay=0):
        self.__id__ = provider_id
        self.__name__ = provider_id
        self._results = results
        self._delay = delay

    def search(self, query, cover="", locale="en"):
        if self._delay:
            time.sleep(self._delay)
        return self._results


def main():
    limit = DEFAULT_TIMEOUT + 1
    print("M7 장애 주입 시험: 제공처 1곳을 {}초 지연, 시간 제한 {}초, 기준 {}초 이내, {}회".format(
        DELAY, DEFAULT_TIMEOUT, limit, RUNS))
    passed = 0
    for run in range(1, RUNS + 1):
        providers = [
            FakeProvider("slow", [{"title": "늦은 책"}], delay=DELAY),
            FakeProvider("fast", [{"title": "빠른 책"}]),
        ]
        started = time.monotonic()
        records, statuses = run_providers(providers, "q", "cover", "en")
        elapsed = time.monotonic() - started

        by_id = {s["id"]: s["status"] for s in statuses}
        ok = (
            elapsed < limit
            and [r["title"] for r in records] == ["빠른 책"]
            and by_id["fast"] == STATUS_OK
            and by_id["slow"] == STATUS_TIMEOUT
        )
        passed += ok
        print("{:2d}회: {:.2f}초, 나머지 결과 {}개, slow={}, fast={} -> {}".format(
            run, elapsed, len(records), by_id["slow"], by_id["fast"], "통과" if ok else "실패"))
        sys.stdout.flush()

    print("결과: {}회 중 {}회 통과 ({})".format(RUNS, passed, "M7 충족" if passed == RUNS else "M7 미충족"))
    sys.stdout.flush()
    # 30초 지연 스레드가 끝나길 기다리지 않고 바로 종료한다.
    os._exit(0 if passed == RUNS else 1)


if __name__ == "__main__":
    main()
