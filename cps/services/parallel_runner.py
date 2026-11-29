# -*- coding: utf-8 -*-

#  This file is part of the Calibre-Web fork of 공개SW실무 4조
#  (https://github.com/janeczku/calibre-web)
#
#  This program is free software: you can redistribute it and/or modify
#  it under the terms of the GNU General Public License as published by
#  the Free Software Foundation, either version 3 of the License, or
#  (at your option) any later version.
#
#  This program is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU General Public License for more details.
#
#  You should have received a copy of the GNU General Public License
#  along with this program. If not, see <http://www.gnu.org/licenses/>.

# F4 병렬 실행기: 메타데이터 제공처 여러 곳을 동시에 부르되
#  - 정해진 시간 안에 끝나지 않은 제공처는 기다리지 않고 건너뛰고(시간 제한),
#  - 한 제공처에서 에러가 나도 나머지 결과는 그대로 돌려주고(예외 격리),
#  - 제공처마다 성공·오류·시간 초과와 걸린 시간을 함께 알려 준다(상태 반환).
import concurrent.futures
import time

from cps import logger

log = logger.create()

DEFAULT_TIMEOUT = 8  # 전체 기한 (초)

STATUS_OK = "ok"
STATUS_ERROR = "error"
STATUS_TIMEOUT = "timeout"


def _default_serialize(records):
    # 변환하지 않고 None(빈 값)만 걸러 원본 기록을 그대로 돌려준다.
    return [record for record in (records or []) if record]


def _run_one(provider, query, cover, locale, serialize):
    """제공처 하나를 실행한다. 어떤 에러가 나도 밖으로 던지지 않고 상태로 돌려준다."""
    started = time.monotonic()
    try:
        found = provider.search(query, cover, locale)
        if found is None:
            # 제공처가 실패를 None으로 알린 경우(예: 요청 오류)는 "결과 0건"과 구분해 오류로 표시한다.
            records, status, error = [], STATUS_ERROR, "NoResponse"
        else:
            records, status, error = serialize(found), STATUS_OK, ""
    except Exception as e:
        records, status, error = [], STATUS_ERROR, type(e).__name__
    return records, status, error, time.monotonic() - started


def run_providers(
    providers, query, cover, locale, serialize=_default_serialize, timeout=DEFAULT_TIMEOUT
):
    """제공처들을 동시에 실행하고 (결과 목록, 제공처별 상태 목록)을 돌려준다.

    - 제공처마다 스레드를 하나씩 쓰므로 느린 제공처가 다른 제공처를 막지 않는다.
    - timeout 초가 지나면 아직 끝나지 않은 제공처는 시간 초과로 처리하고 기다리지 않는다.
    - 결과는 먼저 끝난 제공처의 것부터 나온다.
    """
    if not providers:
        return [], []

    executor = concurrent.futures.ThreadPoolExecutor(max_workers=len(providers))
    futures = {
        executor.submit(_run_one, p, query, cover, locale, serialize): p
        for p in providers
    }
    done, not_done = concurrent.futures.wait(futures, timeout=timeout)
    for future in not_done:
        future.cancel()
    # with 문을 쓰면 느린 제공처가 끝날 때까지 기다리게 되므로 기다리지 않고 닫는다.
    executor.shutdown(wait=False)

    finished = []
    statuses = []
    for future, provider in futures.items():
        if future in done:
            try:
                records, status, error, elapsed = future.result()
            except Exception as e:
                records, status, error, elapsed = [], STATUS_ERROR, type(e).__name__, timeout
        else:
            records, status, error, elapsed = [], STATUS_TIMEOUT, "", timeout

        provider_id = getattr(provider, "__id__", "")
        if status == STATUS_ERROR:
            log.warning("Metadata provider %s failed: %s", provider_id, error)
        elif status == STATUS_TIMEOUT:
            log.warning("Metadata provider %s timed out after %s s", provider_id, timeout)
        else:
            finished.append((elapsed, records))

        statuses.append(
            {
                "id": provider_id,
                "name": getattr(provider, "__name__", ""),
                "status": status,
                "elapsed": round(elapsed, 2),
                "count": len(records),
                "error": error,
            }
        )

    finished.sort(key=lambda item: item[0])
    all_records = [record for _, records in finished for record in records]
    return all_records, statuses
