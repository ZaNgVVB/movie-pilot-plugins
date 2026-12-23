"""MoviePilot V3 订阅自动搜转引擎。

职责：
1. 通过 `app.db.oper.subscribe.SubscribeOper` 读取运行中订阅（不直接访问 ORM Model）。
2. 使用完整 V3 媒体身份（`media_source + media_id`）及 TMDB 编号匹配 re0.me 115 资源。
3. 严格执行积分上限守卫（默认 0 积分）、关键词过滤、画质优先级排序与持久化幂等去重。
4. 转存成功后绝不强行关闭 MP 订阅，由 MP 自身入库扫描自然完成。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from .config import Re0TransferConfig
from .p115_service import P115TransferService
from .re0_client import (
    Re0AuthError,
    Re0ChallengeError,
    Re0Error,
    Re0WebClient,
)
from .schemas import (
    Re0ResourceItem,
    SubscribeSyncItemResult,
    SubscribeSyncRunResponse,
)


_SEASON_TAG_PATTERN = re.compile(r"(?:S0?(\d{1,2})\b|第\s*(\d{1,2})\s*季)", re.IGNORECASE)
_ALL_SEASON_PATTERN = re.compile(r"(?:全\s*\d*\s*季|合集|complete|S01-S\d{2})", re.IGNORECASE)


@dataclass
class NormalizedSubscription:
    """从 MP SubscribeOper 行提取的只读订阅快照。"""

    subscribe_id: Optional[int]
    name: str
    media_type: str  # "movie" | "tv"
    category: str  # "movie" | "tv" | "anime"
    media_source: str
    media_id: str
    tmdb_id: str
    season: Optional[int] = None
    year: str = ""

    @property
    def media_identity(self) -> str:
        """规范化 V3 媒体身份键。"""
        base = f"{self.media_source}:{self.media_id}"
        return f"{base}:s{self.season}" if self.season is not None else base


def _extract_attr(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def normalize_subscription(row: Any) -> Optional[NormalizedSubscription]:
    """将 MoviePilot SubscribeOper 返回的订阅对象转换为轻量只读快照。"""
    raw_type = str(_extract_attr(row, "type", "") or "").strip()
    lower_type = raw_type.lower()
    if lower_type in ("电影", "movie", "film"):
        media_type = "movie"
    elif lower_type in ("电视剧", "剧集", "tv", "series"):
        media_type = "tv"
    else:
        return None

    media_source = str(_extract_attr(row, "media_source", "") or "").strip().lower()
    media_id = str(_extract_attr(row, "media_id", "") or "").strip()
    tmdbid = _extract_attr(row, "tmdbid", None)

    tmdb_id = ""
    if tmdbid is not None and str(tmdbid).strip().isdigit():
        tmdb_id = str(tmdbid).strip()
    elif media_source in ("themoviedb", "tmdb") and media_id.isdigit():
        tmdb_id = media_id
    else:
        # 兼容形如 "tmdb:12345" 的旧字段
        legacy_mid = str(_extract_attr(row, "mediaid", "") or "").strip()
        if legacy_mid.startswith("tmdb:") and legacy_mid[5:].isdigit():
            tmdb_id = legacy_mid[5:]

    if not tmdb_id:
        return None

    if not media_source:
        media_source = "themoviedb"
    if not media_id:
        media_id = tmdb_id

    name = str(_extract_attr(row, "name", "") or f"TMDB #{tmdb_id}").strip()
    year = str(_extract_attr(row, "year", "") or "").strip()
    season_raw = _extract_attr(row, "season", None)
    try:
        season = int(season_raw) if season_raw is not None and str(season_raw).strip() != "" else None
    except (TypeError, ValueError):
        season = None

    sub_id_raw = _extract_attr(row, "id", None)
    try:
        sub_id = int(sub_id_raw) if sub_id_raw is not None else None
    except (TypeError, ValueError):
        sub_id = None

    # 若订阅保存目录或关键字显著属于动漫，归入 anime 分类目录
    save_path = str(_extract_attr(row, "save_path", "") or "").lower()
    include_text = str(_extract_attr(row, "include", "") or "").lower()
    is_anime = any(k in save_path or k in include_text for k in ("动漫", "动画", "anime", "番剧"))
    category = "anime" if is_anime else media_type

    return NormalizedSubscription(
        subscribe_id=sub_id,
        name=name,
        media_type=media_type,
        category=category,
        media_source=media_source,
        media_id=media_id,
        tmdb_id=tmdb_id,
        season=season,
        year=year,
    )


def _resource_searchable_text(resource: Re0ResourceItem) -> str:
    parts = [
        resource.title,
        resource.resolution,
        " ".join(resource.video_resolution),
        " ".join(resource.source),
        " ".join(resource.subtitle_language),
        " ".join(resource.subtitle_type),
        " ".join(resource.tags),
        resource.size,
    ]
    return " ".join(p for p in parts if p).lower()


def _season_compatibility(resource_text: str, season: Optional[int]) -> Tuple[bool, int]:
    """评估剧集资源与目标季数的兼容性，返回 `(是否兼容, 加分)`。"""
    if season is None:
        return True, 0
    if _ALL_SEASON_PATTERN.search(resource_text):
        return True, 15

    mentioned_seasons: List[int] = []
    for m in _SEASON_TAG_PATTERN.finditer(resource_text):
        raw_num = m.group(1) or m.group(2)
        if raw_num and raw_num.isdigit():
            mentioned_seasons.append(int(raw_num))

    if not mentioned_seasons:
        return True, 0
    if season in mentioned_seasons:
        return True, 30
    return False, -100


def select_best_resource(
    resources: List[Re0ResourceItem],
    config: Re0TransferConfig,
    *,
    season: Optional[int] = None,
    transferred_slugs: Optional[set[str]] = None,
) -> Tuple[Optional[Re0ResourceItem], str]:
    """按积分上限、关键词、季数与画质优先级挑选最合适的 115 资源。

    返回 `(最佳候选资源或 None, 未命中/跳过说明)`。
    """
    if not resources:
        return None, "re0.me 暂无该作品的 115 资源"

    seen_slugs = transferred_slugs or set()
    include_tokens = config.include_keyword_tokens()
    exclude_tokens = config.exclude_keyword_tokens()
    priority_tokens = config.quality_priority_tokens()
    max_points = int(config.auto_max_points)

    skipped_points = 0
    skipped_dedup = 0
    skipped_filters = 0
    candidates: List[Tuple[Tuple[int, int, int, int, str], Re0ResourceItem]] = []

    for res in resources:
        if res.slug in seen_slugs:
            skipped_dedup += 1
            continue
        if res.unlock_points > max_points:
            skipped_points += 1
            continue

        text = _resource_searchable_text(res)
        if exclude_tokens and any(tok in text for tok in exclude_tokens):
            skipped_filters += 1
            continue
        if include_tokens and not any(tok in text for tok in include_tokens):
            skipped_filters += 1
            continue

        compatible, season_bonus = _season_compatibility(text, season)
        if not compatible:
            skipped_filters += 1
            continue

        # 排序规则（分值越大越优先）：
        # 1. 免费资源优先（积分越低越好）
        # 2. 季数精确匹配加分
        # 3. 画质/规格优先级关键词匹配权重
        # 4. 官组标签加分
        # 5. 发布时间字典序靠后优先
        quality_score = 0
        total_prios = len(priority_tokens)
        for idx, tok in enumerate(priority_tokens):
            if tok in text:
                quality_score = max(quality_score, (total_prios - idx) * 10)
        official_bonus = 5 if "官组" in res.tags else 0
        sort_key = (
            -int(res.unlock_points),
            season_bonus,
            quality_score,
            official_bonus,
            res.posted_at or "",
        )
        candidates.append((sort_key, res))

    if not candidates:
        reasons: List[str] = []
        if skipped_dedup:
            reasons.append(f"{skipped_dedup} 条已转存去重")
        if skipped_points:
            reasons.append(f"{skipped_points} 条超出自动积分上限({max_points})")
        if skipped_filters:
            reasons.append(f"{skipped_filters} 条未通过关键词/季数过滤")
        return None, "；".join(reasons) or "未找到符合条件的 115 资源"

    candidates.sort(key=lambda pair: pair[0], reverse=True)
    return candidates[0][1], ""


class SubscribeAutoTransferEngine:
    """负责执行 MoviePilot 订阅自动搜转巡检。"""

    def __init__(
        self,
        config: Re0TransferConfig,
        re0_client: Re0WebClient,
        p115_service: P115TransferService,
        *,
        subscriptions_loader: Optional[Callable[[], List[Any]]] = None,
        is_deduped: Optional[Callable[[str, str], bool]] = None,
        record_transfer: Optional[Callable[..., None]] = None,
        notifier: Optional[Callable[[str, str], None]] = None,
    ) -> None:
        self._config = config
        self._re0_client = re0_client
        self._p115_service = p115_service
        self._subscriptions_loader = subscriptions_loader
        self._is_deduped = is_deduped
        self._record_transfer = record_transfer
        self._notifier = notifier

    def update_config(self, config: Re0TransferConfig) -> None:
        """热更新配置。"""
        self._config = config

    def _load_active_subscriptions(self) -> List[NormalizedSubscription]:
        if self._subscriptions_loader is not None:
            raw_rows = self._subscriptions_loader() or []
        else:
            from app.db.oper.subscribe import SubscribeOper

            raw_rows = SubscribeOper().list(state="R") or []

        result: List[NormalizedSubscription] = []
        for row in raw_rows:
            item = normalize_subscription(row)
            if item:
                result.append(item)
        return result

    def run_sync(self, *, only_tmdb_id: Optional[str] = None) -> SubscribeSyncRunResponse:
        """执行一次订阅巡检，按批次上限完成匹配、安全解锁与 115 转存。"""
        subscriptions = self._load_active_subscriptions()
        if only_tmdb_id:
            subscriptions = [s for s in subscriptions if s.tmdb_id == str(only_tmdb_id).strip()]

        if not subscriptions:
            return SubscribeSyncRunResponse(
                checked=0,
                message="当前没有可匹配的运行中 MoviePilot 订阅",
            )

        batch_limit = max(1, int(self._config.auto_batch_limit))
        results: List[SubscribeSyncItemResult] = []
        checked = 0
        transferred = 0
        skipped = 0
        failed = 0
        circuit_broken = False
        stop_message = ""

        for sub in subscriptions:
            if transferred >= batch_limit:
                break
            checked += 1

            # 若该订阅已经成功转存过，直接跳过不再重复请求 re0.me
            if self._is_deduped and self._is_deduped(sub.media_identity, ""):
                skipped += 1
                results.append(
                    SubscribeSyncItemResult(
                        subscribe_id=sub.subscribe_id,
                        name=sub.name,
                        media_identity=sub.media_identity,
                        season=sub.season,
                        status="skipped",
                        detail="该订阅已有成功转存记录，已跳过避免重复转存",
                    )
                )
                continue

            try:
                resources = self._re0_client.get_resources(sub.media_type, sub.tmdb_id)
            except (Re0ChallengeError, Re0AuthError) as exc:
                circuit_broken = True
                stop_message = str(exc)
                failed += 1
                results.append(
                    SubscribeSyncItemResult(
                        subscribe_id=sub.subscribe_id,
                        name=sub.name,
                        media_identity=sub.media_identity,
                        season=sub.season,
                        status="failed",
                        detail=str(exc),
                    )
                )
                if self._notifier:
                    self._notifier("Re0 115 转存助手：订阅巡检已熔断暂停", str(exc))
                break
            except Re0Error as exc:
                failed += 1
                results.append(
                    SubscribeSyncItemResult(
                        subscribe_id=sub.subscribe_id,
                        name=sub.name,
                        media_identity=sub.media_identity,
                        season=sub.season,
                        status="failed",
                        detail=str(exc),
                    )
                )
                continue

            already_slugs = {
                res.slug
                for res in resources
                if self._is_deduped and self._is_deduped(sub.media_identity, res.slug)
            }
            best, reason = select_best_resource(
                resources,
                self._config,
                season=sub.season,
                transferred_slugs=already_slugs,
            )
            if best is None:
                skipped += 1
                results.append(
                    SubscribeSyncItemResult(
                        subscribe_id=sub.subscribe_id,
                        name=sub.name,
                        media_identity=sub.media_identity,
                        season=sub.season,
                        status="no_match" if not resources else "skipped",
                        detail=reason,
                    )
                )
                continue

            # 二次积分上限守卫，防止任何路径绕过
            if best.unlock_points > int(self._config.auto_max_points):
                skipped += 1
                results.append(
                    SubscribeSyncItemResult(
                        subscribe_id=sub.subscribe_id,
                        name=sub.name,
                        media_identity=sub.media_identity,
                        season=sub.season,
                        status="skipped",
                        slug=best.slug,
                        unlock_points=best.unlock_points,
                        detail=f"资源需消耗 {best.unlock_points} 积分，超出自动上限 {self._config.auto_max_points}",
                    )
                )
                continue

            try:
                unlock_res = self._re0_client.unlock_resource(best.slug)
            except (Re0ChallengeError, Re0AuthError) as exc:
                circuit_broken = True
                stop_message = str(exc)
                failed += 1
                results.append(
                    SubscribeSyncItemResult(
                        subscribe_id=sub.subscribe_id,
                        name=sub.name,
                        media_identity=sub.media_identity,
                        season=sub.season,
                        status="failed",
                        slug=best.slug,
                        unlock_points=best.unlock_points,
                        detail=str(exc),
                    )
                )
                if self._notifier:
                    self._notifier("Re0 115 转存助手：解锁异常已暂停巡检", str(exc))
                break
            except Re0Error as exc:
                failed += 1
                results.append(
                    SubscribeSyncItemResult(
                        subscribe_id=sub.subscribe_id,
                        name=sub.name,
                        media_identity=sub.media_identity,
                        season=sub.season,
                        status="failed",
                        slug=best.slug,
                        unlock_points=best.unlock_points,
                        detail=str(exc),
                    )
                )
                continue

            target_dir = self._config.resolve_target_dir(category=sub.category)
            transfer_res = self._p115_service.transfer_share(
                unlock_res.share_url,
                receive_code=unlock_res.receive_code,
                target_dir=target_dir,
                category=sub.category,
            )

            if transfer_res.success:
                transferred += 1
                if self._record_transfer:
                    self._record_transfer(
                        source="re0_subscribe",
                        title=f"{sub.name} - {best.title}",
                        media_type=sub.media_type,
                        media_identity=sub.media_identity,
                        slug=best.slug,
                        share_code=transfer_res.share_code,
                        unlock_points=0 if unlock_res.already_owned else best.unlock_points,
                        target_dir=transfer_res.target_dir,
                        status="success",
                        message=transfer_res.message,
                        organized=transfer_res.organized,
                    )
                results.append(
                    SubscribeSyncItemResult(
                        subscribe_id=sub.subscribe_id,
                        name=sub.name,
                        media_identity=sub.media_identity,
                        season=sub.season,
                        status="transferred",
                        slug=best.slug,
                        share_code=transfer_res.share_code,
                        unlock_points=0 if unlock_res.already_owned else best.unlock_points,
                        target_dir=transfer_res.target_dir,
                        detail=transfer_res.message,
                    )
                )
                if self._notifier:
                    self._notifier(
                        f"Re0 115 订阅自动转存成功：{sub.name}",
                        f"资源：{best.title}\n目录：{transfer_res.target_dir}\n消耗积分：{0 if unlock_res.already_owned else best.unlock_points}",
                    )
            else:
                failed += 1
                if self._record_transfer:
                    self._record_transfer(
                        source="re0_subscribe",
                        title=f"{sub.name} - {best.title}",
                        media_type=sub.media_type,
                        media_identity=sub.media_identity,
                        slug=best.slug,
                        share_code=transfer_res.share_code,
                        unlock_points=best.unlock_points,
                        target_dir=transfer_res.target_dir or target_dir,
                        status="failed",
                        message=transfer_res.message,
                        organized=False,
                    )
                results.append(
                    SubscribeSyncItemResult(
                        subscribe_id=sub.subscribe_id,
                        name=sub.name,
                        media_identity=sub.media_identity,
                        season=sub.season,
                        status="failed",
                        slug=best.slug,
                        share_code=transfer_res.share_code,
                        unlock_points=best.unlock_points,
                        target_dir=transfer_res.target_dir or target_dir,
                        detail=transfer_res.message,
                    )
                )
                if transfer_res.error_code in ("cookie_expired", "rate_limited"):
                    circuit_broken = True
                    stop_message = transfer_res.message
                    if self._notifier:
                        self._notifier("Re0 115 转存助手：115 凭据或风控异常", transfer_res.message)
                    break

        summary = stop_message or (
            f"巡检完成：检查 {checked} 条订阅，成功转存 {transferred} 条，跳过 {skipped} 条，失败 {failed} 条"
        )
        return SubscribeSyncRunResponse(
            checked=checked,
            transferred=transferred,
            skipped=skipped,
            failed=failed,
            circuit_broken=circuit_broken,
            message=summary,
            items=results,
        )
