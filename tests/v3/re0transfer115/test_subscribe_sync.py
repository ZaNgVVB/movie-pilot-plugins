"""测试 MP 订阅自动搜转的积分守卫、画质排序、季数过滤、幂等去重与熔断保护。"""

from __future__ import annotations

from typing import Any, Dict, List

from app.plugins.re0transfer115.config import Re0TransferConfig
from app.plugins.re0transfer115.re0_client import Re0ChallengeError, Re0UnlockOutcome
from app.plugins.re0transfer115.schemas import Re0ResourceItem, SingleShareTransferResult
from app.plugins.re0transfer115.subscribe_sync import (
    SubscribeAutoTransferEngine,
    normalize_subscription,
    select_best_resource,
)


def test_normalize_subscription_v3_identity_and_anime_category() -> None:
    row = {
        "id": 7,
        "name": "进击的巨人",
        "type": "电视剧",
        "media_source": "themoviedb",
        "media_id": "1429",
        "season": 4,
        "save_path": "/媒体库/动漫",
    }
    sub = normalize_subscription(row)
    assert sub is not None
    assert sub.media_type == "tv"
    assert sub.category == "anime"
    assert sub.tmdb_id == "1429"
    assert sub.media_identity == "themoviedb:1429:s4"


def test_select_best_resource_respects_points_quality_and_season() -> None:
    cfg = Re0TransferConfig(auto_max_points=0, exclude_keywords="TC,枪版")
    resources = [
        Re0ResourceItem(
            slug="paid_4k",
            href="/resource/115/paid_4k",
            title="剧集 S02 2160p Remux",
            unlock_points=10,
            is_free=False,
        ),
        Re0ResourceItem(
            slug="wrong_season",
            href="/resource/115/wrong_season",
            title="剧集 S01 2160p Remux",
            unlock_points=0,
            is_free=True,
        ),
        Re0ResourceItem(
            slug="tc_junk",
            href="/resource/115/tc_junk",
            title="剧集 S02 2160p TC 枪版",
            unlock_points=0,
            is_free=True,
        ),
        Re0ResourceItem(
            slug="free_1080p",
            href="/resource/115/free_1080p",
            title="剧集 S02 1080p 中字",
            unlock_points=0,
            is_free=True,
        ),
        Re0ResourceItem(
            slug="free_4k",
            href="/resource/115/free_4k",
            title="剧集 S02 2160p 杜比视界",
            tags=["官组", "免费"],
            unlock_points=0,
            is_free=True,
        ),
    ]
    best, reason = select_best_resource(resources, cfg, season=2)
    assert best is not None
    assert reason == ""
    assert best.slug == "free_4k"


def test_subscribe_sync_dedup_and_never_closes_subscription() -> None:
    sub_row = {
        "id": 11,
        "name": "沙丘2",
        "type": "电影",
        "media_source": "themoviedb",
        "media_id": "693134",
        "state": "R",
    }
    dedup_store: set[str] = set()
    recorded: List[Dict[str, Any]] = []
    notifies: List[tuple[str, str]] = []

    class _StubRe0:
        def __init__(self) -> None:
            self.get_calls = 0
            self.unlock_calls = 0

        def get_resources(self, media_type: str, tmdb_id: str) -> List[Re0ResourceItem]:
            self.get_calls += 1
            return [
                Re0ResourceItem(
                    slug="paid_only_other",
                    href="/resource/115/paid_only_other",
                    title="付费原盘",
                    unlock_points=30,
                    is_free=False,
                ),
                Re0ResourceItem(
                    slug="free_remux",
                    href="/resource/115/free_remux",
                    title="2160p Remux",
                    unlock_points=0,
                    is_free=True,
                ),
            ]

        def unlock_resource(self, slug: str) -> Re0UnlockOutcome:
            self.unlock_calls += 1
            return Re0UnlockOutcome(
                share_url=f"https://115cdn.com/s/sw3{slug}?password=abcd",
                already_owned=True,
                receive_code="abcd",
            )

    class _StubP115:
        def transfer_share(self, url: str, **_kwargs: Any) -> SingleShareTransferResult:
            return SingleShareTransferResult(
                success=True,
                share_code="sw3free_remux",
                normalized_url=url,
                target_dir="/我的接收/Re0转存/电影",
                target_cid=12345,
                selected_count=1,
                message="转存成功",
            )

    def _is_deduped(media_identity: str, slug: str) -> bool:
        if slug:
            return f"slug:{slug}" in dedup_store
        return f"sub:{media_identity}" in dedup_store

    def _record(**kwargs: Any) -> None:
        recorded.append(kwargs)
        dedup_store.add(f"slug:{kwargs['slug']}")
        dedup_store.add(f"sub:{kwargs['media_identity']}")

    re0_stub = _StubRe0()
    engine = SubscribeAutoTransferEngine(
        Re0TransferConfig(auto_max_points=0),
        re0_stub,  # type: ignore[arg-type]
        _StubP115(),  # type: ignore[arg-type]
        subscriptions_loader=lambda: [sub_row],
        is_deduped=_is_deduped,
        record_transfer=_record,
        notifier=lambda t, m: notifies.append((t, m)),
    )

    # 首次巡检命中并转存，绝不改动订阅 state
    run1 = engine.run_sync()
    assert run1.transferred == 1
    assert run1.failed == 0
    assert sub_row["state"] == "R"
    assert len(recorded) == 1
    assert len(notifies) == 1

    # 二次巡检命中去重，零网络请求
    run2 = engine.run_sync()
    assert run2.transferred == 0
    assert run2.skipped == 1
    assert re0_stub.get_calls == 1
    assert re0_stub.unlock_calls == 1


def test_subscribe_sync_circuit_breaks_on_challenge() -> None:
    notifies: List[tuple[str, str]] = []

    class _ChallengeRe0:
        def get_resources(self, *_args: Any) -> List[Re0ResourceItem]:
            raise Re0ChallengeError("Cloudflare 挑战")

    engine = SubscribeAutoTransferEngine(
        Re0TransferConfig(auto_max_points=0),
        _ChallengeRe0(),  # type: ignore[arg-type]
        object(),  # type: ignore[arg-type]
        subscriptions_loader=lambda: [
            {"id": 1, "name": "影片A", "type": "电影", "tmdbid": 100},
            {"id": 2, "name": "影片B", "type": "电影", "tmdbid": 200},
        ],
        notifier=lambda t, m: notifies.append((t, m)),
    )
    res = engine.run_sync()
    assert res.circuit_broken is True
    assert res.checked == 1
    assert len(notifies) == 1
