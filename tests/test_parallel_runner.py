# -*- coding: utf-8 -*-
# F4 병렬 실행기(cps/services/parallel_runner.py) 단위 테스트
#
# 실행 방법 (저장소 맨 위 폴더에서):
#     python -m pytest tests/test_parallel_runner.py -v
#
# 실제 제공처에는 요청하지 않는다. 일부러 느리거나 고장 난 가짜 제공처를 쓴다.
import time

from cps.services.parallel_runner import (
    STATUS_ERROR,
    STATUS_OK,
    STATUS_TIMEOUT,
    run_providers,
)


class FakeProvider:
    """제공처를 흉내 내는 가짜. delay초 늦게 답하거나, error를 던질 수 있다."""

    def __init__(self, provider_id, results=None, delay=0, error=None):
        self.__id__ = provider_id
        self.__name__ = provider_id.title()
        self._results = results or []
        self._delay = delay
        self._error = error

    def search(self, query, cover="", locale="en"):
        if self._delay:
            time.sleep(self._delay)
        if self._error:
            raise self._error
        return self._results


def _by_id(statuses):
    return {s["id"]: s for s in statuses}


def test_all_providers_ok():
    providers = [
        FakeProvider("a", [{"title": "A책"}]),
        FakeProvider("b", [{"title": "B책"}]),
    ]
    records, statuses = run_providers(providers, "q", "cover", "en")
    assert sorted(r["title"] for r in records) == ["A책", "B책"]
    assert [s["status"] for s in statuses] == [STATUS_OK, STATUS_OK]
    assert [s["count"] for s in statuses] == [1, 1]


def test_no_providers():
    assert run_providers([], "q", "cover", "en") == ([], [])


def test_error_is_isolated():
    # 한 제공처가 에러를 내도 나머지 결과는 그대로 나와야 한다
    providers = [
        FakeProvider("bad", error=RuntimeError("고장")),
        FakeProvider("good", [{"title": "좋은 책"}]),
    ]
    records, statuses = run_providers(providers, "q", "cover", "en")
    assert [r["title"] for r in records] == ["좋은 책"]
    by_id = _by_id(statuses)
    assert by_id["bad"]["status"] == STATUS_ERROR
    assert by_id["bad"]["error"] == "RuntimeError"
    assert by_id["good"]["status"] == STATUS_OK


def test_serialize_error_is_isolated():
    # 결과를 변환하다 에러가 나도 그 제공처만 오류로 처리되어야 한다
    def serialize(records):
        if records and records[0].get("bad"):
            raise ValueError("변환 실패")
        return list(records or [])

    providers = [
        FakeProvider("weird", [{"bad": True}]),
        FakeProvider("good", [{"title": "좋은 책"}]),
    ]
    records, statuses = run_providers(providers, "q", "cover", "en", serialize=serialize)
    assert [r["title"] for r in records] == ["좋은 책"]
    assert _by_id(statuses)["weird"]["status"] == STATUS_ERROR


def test_timeout_returns_other_results_in_time():
    # 한 제공처가 아주 느려도 시간 제한 + 1초 안에 나머지 결과가 나와야 한다
    timeout = 0.3
    providers = [
        FakeProvider("slow", [{"title": "늦은 책"}], delay=1.5),
        FakeProvider("fast", [{"title": "빠른 책"}]),
    ]
    started = time.monotonic()
    records, statuses = run_providers(providers, "q", "cover", "en", timeout=timeout)
    elapsed = time.monotonic() - started

    assert elapsed < timeout + 1
    assert [r["title"] for r in records] == ["빠른 책"]
    by_id = _by_id(statuses)
    assert by_id["slow"]["status"] == STATUS_TIMEOUT
    assert by_id["fast"]["status"] == STATUS_OK


def test_m7_repeat_10_times():
    # 지표 M7: 제공처 1곳을 지연시켜도 시간 제한 + 1초 안에 나머지 결과, 10회 중 10회
    # (실제 시험은 30초 지연이지만, 테스트가 오래 걸리지 않게 줄여서 반복한다)
    timeout = 0.2
    for _ in range(10):
        providers = [
            FakeProvider("slow", [{"title": "늦은 책"}], delay=1.0),
            FakeProvider("fast", [{"title": "빠른 책"}]),
        ]
        started = time.monotonic()
        records, _ = run_providers(providers, "q", "cover", "en", timeout=timeout)
        assert time.monotonic() - started < timeout + 1
        assert [r["title"] for r in records] == ["빠른 책"]


def test_status_has_expected_fields():
    providers = [FakeProvider("a", [{"title": "A책"}])]
    _, statuses = run_providers(providers, "q", "cover", "en")
    assert set(statuses[0]) == {"id", "name", "status", "elapsed", "count", "error"}
    assert statuses[0]["id"] == "a"
    assert statuses[0]["name"] == "A"
    assert statuses[0]["elapsed"] >= 0


def test_default_returns_raw_records_without_none():
    # F3 순위화는 변환 전 원본 기록이 필요하므로, 기본값은 None만 걸러 그대로 돌려준다.
    class Raw(FakeProvider):
        def search(self, query, cover="", locale="en"):
            return [object_a, None, object_b]

    object_a, object_b = object(), object()
    records, statuses = run_providers([Raw("raw")], "q", "cover", "en")
    assert records == [object_a, object_b]
    assert statuses[0]["count"] == 2


def test_none_result_is_reported_as_error_and_others_still_returned():
    # 제공처가 실패를 None으로 알리면 상태는 error(0건), 나머지 제공처 결과는 그대로 돌려준다.
    class Failing(FakeProvider):
        def search(self, query, cover="", locale="en"):
            return None

    good = FakeProvider("good", results=["a"])
    records, statuses = run_providers([Failing("none"), good], "q", "cover", "en")
    by_id = {s["id"]: s for s in statuses}
    assert by_id["none"]["status"] == "error"
    assert by_id["none"]["count"] == 0
    assert by_id["good"]["status"] == "ok"
    assert records == ["a"]
