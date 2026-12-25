"""测试 re0.me RSC 解析、搜索、解锁与风控熔断（100% 离线回放）。"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Dict, List

import pytest

from app.plugins.re0transfer115.config import Re0TransferConfig
from app.plugins.re0transfer115.re0_client import (
    Re0AuthError,
    Re0ChallengeError,
    Re0WebClient,
    extract_next_f_chunks_from_html,
    extract_share_link_from_resource_page,
    normalize_poster_url,
    parse_detail_media_from_rsc_chunks,
    parse_direct_tmdb_query,
    parse_resources_from_rsc_chunks,
    parse_search_media_from_rsc_chunks,
)
from tests.v3.re0transfer115.fixtures.re0_rsc_samples import (
    CLOUDFLARE_CHALLENGE_HTML,
    LOCKED_RESOURCE_HTML,
    UNLOCKED_RESOURCE_HTML,
    build_detail_html_with_media_and_resources,
    build_detail_html_with_resources,
    build_next_redirect_html,
    build_search_html_with_media,
)


class _FakeResp:
    def __init__(
        self,
        status_code: int = 200,
        text: str = "",
        headers: Dict[str, str] | None = None,
        url: str = "https://re0.me/",
    ) -> None:
        self.status_code = status_code
        self.text = text
        self.headers = headers or {"content-type": "text/html; charset=utf-8"}
        self.url = url


class _FakeHttpClient:
    def __init__(self, responses: List[_FakeResp], calls: List[str]) -> None:
        self._responses = responses
        self._calls = calls

    def __enter__(self) -> "_FakeHttpClient":
        return self

    def __exit__(self, *args: Any) -> None:
        pass

    def get(self, url: str, **_kwargs: Any) -> _FakeResp:
        self._calls.append(url)
        return self._responses.pop(0)


def test_parse_detail_rsc_filters_only_115() -> None:
    html = build_detail_html_with_resources()
    chunks = extract_next_f_chunks_from_html(html)
    resources = parse_resources_from_rsc_chunks(chunks)
    assert resources is not None
    assert len(resources) == 2
    assert resources[0].slug == "free115slug01"
    assert resources[0].is_free is True
    assert resources[0].unlock_points == 0
    assert "官组" in resources[0].tags
    assert resources[1].slug == "paid115slug02"
    assert resources[1].is_free is False
    assert resources[1].unlock_points == 20


def test_parse_search_rsc_and_direct_tmdb() -> None:
    html = build_search_html_with_media()
    items = parse_search_media_from_rsc_chunks(extract_next_f_chunks_from_html(html))
    assert len(items) == 2
    assert items[0].tmdb_id == "693134"
    assert items[0].media_type == "movie"
    assert items[1].tmdb_id == "1399"
    assert items[1].media_type == "tv"

    direct = parse_direct_tmdb_query("tv:1399")
    assert len(direct) == 1
    assert direct[0].media_type == "tv"
    assert direct[0].tmdb_id == "1399"


def test_cloudflare_challenge_trips_circuit_breaker() -> None:
    calls: List[str] = []
    responses = [
        _FakeResp(
            status_code=403,
            text=CLOUDFLARE_CHALLENGE_HTML,
            headers={"cf-mitigated": "challenge", "content-type": "text/html"},
        )
    ]
    cfg = Re0TransferConfig(re0_cookie="session=secret_test_value_never_leak")
    client = Re0WebClient(cfg, http_client_factory=lambda: _FakeHttpClient(responses, calls))

    with pytest.raises(Re0ChallengeError) as exc_info:
        client.get_resources("movie", 693134)
    assert "secret_test_value_never_leak" not in str(exc_info.value)
    assert client.circuit_open is True
    assert len(calls) == 1

    # 熔断开启后，后续请求必须短路，不再发出网络请求
    with pytest.raises(Re0ChallengeError):
        client.get_resources("movie", 693134)
    assert len(calls) == 1

    # 更新 Cookie 后自动解除熔断
    client.update_config(Re0TransferConfig(re0_cookie="session=refreshed_cookie"))
    assert client.circuit_open is False


def test_login_redirect_raises_auth_error_without_leaking_cookie() -> None:
    calls: List[str] = []
    responses = [
        _FakeResp(status_code=200, text="<html></html>", url="https://re0.me/login")
    ]
    cfg = Re0TransferConfig(re0_cookie="token=super_secret_cookie_123")
    client = Re0WebClient(cfg, http_client_factory=lambda: _FakeHttpClient(responses, calls))

    with pytest.raises(Re0AuthError) as exc_info:
        client.get_resources("movie", 693134)
    assert "super_secret_cookie_123" not in str(exc_info.value)


def test_unlock_already_owned_via_http_redirect_and_html() -> None:
    calls: List[str] = []
    responses = [
        _FakeResp(
            status_code=302,
            headers={"location": "https://115cdn.com/s/sw3direct302?password=abcd"},
        )
    ]
    cfg = Re0TransferConfig(re0_cookie="token=ok")
    client = Re0WebClient(cfg, http_client_factory=lambda: _FakeHttpClient(responses, calls))
    outcome = client.unlock_resource("free115slug01")
    assert outcome.already_owned is True
    assert outcome.share_url == "https://115cdn.com/s/sw3direct302?password=abcd"

    # HTML 内联 115 链接
    responses2 = [
        _FakeResp(status_code=200, text=UNLOCKED_RESOURCE_HTML),
        _FakeResp(status_code=200, text=UNLOCKED_RESOURCE_HTML),
    ]
    client2 = Re0WebClient(cfg, http_client_factory=lambda: _FakeHttpClient(responses2, calls))
    outcome2 = client2.unlock_resource("free115slug01")
    assert outcome2.already_owned is True
    assert outcome2.share_url == "https://115cdn.com/s/sw3testunlocked1?password=abcd"


def test_unlock_via_sdk_browser_clicks_confirm_and_blocks_cf() -> None:
    calls: List[str] = []
    responses = [
        _FakeResp(status_code=200, text=LOCKED_RESOURCE_HTML),
        _FakeResp(status_code=200, text=LOCKED_RESOURCE_HTML),
    ]

    class _FakeBtn:
        def __init__(self, page: "_FakePage") -> None:
            self._page = page

        @property
        def first(self) -> "_FakeBtn":
            return self

        def is_visible(self) -> bool:
            return True

        def click(self, timeout: int = 10000) -> None:
            self._page.url = "https://115cdn.com/s/sw3unlocked99?password=efgh"

    class _FakePage:
        def __init__(self) -> None:
            self.url = "https://re0.me/resource/115/free115slug01"

        def goto(self, url: str, **_kwargs: Any) -> None:
            self.url = url

        def content(self) -> str:
            return LOCKED_RESOURCE_HTML

        def get_by_role(self, *_args: Any, **_kwargs: Any) -> _FakeBtn:
            return _FakeBtn(self)

        def wait_for_timeout(self, _ms: int) -> None:
            pass

    added_cookies: List[Dict[str, Any]] = []

    class _FakeCtx:
        def __init__(self) -> None:
            self.pages = [_FakePage()]

        def add_cookies(self, items: List[Dict[str, Any]]) -> None:
            added_cookies.extend(items)

    @contextmanager
    def _fake_launcher(*, headless: bool = True):
        assert headless is True
        yield _FakeCtx()

    cfg = Re0TransferConfig(re0_cookie="token=ok; __Host-sid=abc", re0_enable_browser_unlock=True)
    client = Re0WebClient(
        cfg,
        http_client_factory=lambda: _FakeHttpClient(responses, calls),
        browser_context_launcher=_fake_launcher,
    )
    outcome = client.unlock_resource("free115slug01")
    assert outcome.already_owned is False
    assert outcome.share_url == "https://115cdn.com/s/sw3unlocked99?password=efgh"
    assert len(added_cookies) == 2
    assert added_cookies[1]["name"] == "__Host-sid"
    assert added_cookies[1]["url"] == "https://re0.me/"


def test_get_resources_follows_next_redirect_and_handles_embedded_bracket_paren() -> None:
    calls: List[str] = []
    responses = [
        _FakeResp(
            status_code=200,
            text=build_next_redirect_html("/movie/9cc95e4ddcdc11edb0c00242ac190003"),
            url="https://re0.me/tmdb/movie/438631",
        ),
        _FakeResp(
            status_code=200,
            text=build_detail_html_with_resources(),
            url="https://re0.me/movie/9cc95e4ddcdc11edb0c00242ac190003",
        ),
    ]
    cfg = Re0TransferConfig(re0_cookie="token=ok")
    client = Re0WebClient(cfg, http_client_factory=lambda: _FakeHttpClient(responses, calls))

    resources = client.get_resources("movie", 438631)
    assert calls == [
        "https://re0.me/tmdb/movie/438631",
        "https://re0.me/movie/9cc95e4ddcdc11edb0c00242ac190003",
    ]
    assert len(resources) == 2
    assert resources[0].slug == "free115slug01"


def test_unlock_follows_resource_next_redirect_to_short_slug_path() -> None:
    calls: List[str] = []
    responses = [
        _FakeResp(status_code=200, text=build_next_redirect_html("/resource/free115slug01")),
        _FakeResp(status_code=200, text=build_next_redirect_html("/resource/free115slug01")),
        _FakeResp(status_code=200, text=UNLOCKED_RESOURCE_HTML),
    ]
    cfg = Re0TransferConfig(re0_cookie="token=ok")
    client = Re0WebClient(cfg, http_client_factory=lambda: _FakeHttpClient(responses, calls))

    outcome = client.unlock_resource("free115slug01")
    assert outcome.already_owned is True
    assert outcome.share_url == "https://115cdn.com/s/sw3testunlocked1?password=abcd"
    assert "https://re0.me/resource/free115slug01" in calls


def test_normalize_poster_url_respects_custom_tmdb_domain() -> None:
    assert (
        normalize_poster_url("/dune2.jpg", tmdb_image_domain="img.mirror.example")
        == "https://img.mirror.example/t/p/w342/dune2.jpg"
    )
    assert (
        normalize_poster_url(
            "https://image.tmdb.org/t/p/w500/abc.jpg",
            tmdb_image_domain="https://cdn.tmdb.local/",
        )
        == "https://cdn.tmdb.local/t/p/w500/abc.jpg"
    )
    assert (
        normalize_poster_url(
            "https://images.tmdb.org/t/p/original/xyz.jpg?v=1",
            tmdb_image_domain="cdn.tmdb.local",
        )
        == "https://cdn.tmdb.local/t/p/original/xyz.jpg?v=1"
    )
    assert (
        normalize_poster_url(
            "https://img.other-cdn.com/cover.webp",
            tmdb_image_domain="cdn.tmdb.local",
        )
        == "https://img.other-cdn.com/cover.webp"
    )
    assert normalize_poster_url("", tmdb_image_domain="cdn.tmdb.local") == ""


def test_parse_detail_media_and_get_resources_with_media_zero_extra_requests() -> None:
    html = build_detail_html_with_media_and_resources()
    chunks = extract_next_f_chunks_from_html(html)
    media = parse_detail_media_from_rsc_chunks(
        chunks,
        media_type="movie",
        tmdb_id="438631",
        tmdb_image_domain="tmdb-img.test",
    )
    assert media is not None
    assert media.tmdb_id == "438631"
    assert media.title == "沙丘"
    assert media.original_title == "Dune"
    assert media.year == "2021"
    assert media.poster == "https://tmdb-img.test/t/p/w342/d5NXSklXo0qyIYkgV94XAgMIckC.jpg"
    assert "厄拉科斯" in media.overview

    calls: List[str] = []
    responses = [_FakeResp(status_code=200, text=html, url="https://re0.me/movie/dune")]
    cfg = Re0TransferConfig(re0_cookie="token=ok")
    client = Re0WebClient(cfg, http_client_factory=lambda: _FakeHttpClient(responses, calls))
    resources, detail_media = client.get_resources_with_media("movie", 438631)
    assert len(calls) == 1
    assert len(resources) == 1
    assert detail_media is not None
    assert detail_media.title == "沙丘"
    assert detail_media.poster.endswith("/d5NXSklXo0qyIYkgV94XAgMIckC.jpg")


def test_unlock_extracts_clean_receive_code_from_next_f_rsc_and_split_access_code() -> None:
    import json

    # Case A: Next.js __next_f 内嵌 JSON 转义的 ?password=k9m2\" 不得粘连反斜杠
    rsc_a = json.dumps(
        [1, '1a:{"url":"https://115cdn.com/s/swlo58o33q6?password=k9m2"}\n'],
        ensure_ascii=False,
    )
    html_a = f"<!doctype html><html><body><script>self.__next_f.push({rsc_a})</script></body></html>"
    calls: List[str] = []
    client_a = Re0WebClient(
        Re0TransferConfig(re0_cookie="token=ok"),
        http_client_factory=lambda: _FakeHttpClient(
            [_FakeResp(status_code=200, text=html_a), _FakeResp(status_code=200, text=html_a)],
            calls,
        ),
    )
    out_a = client_a.unlock_resource("4bb89250a1864ae292ffcd78424060cd")
    assert out_a.already_owned is True
    assert out_a.receive_code == "k9m2"
    assert out_a.share_url == "https://115cdn.com/s/swlo58o33q6?password=k9m2"

    # Case B: URL 与 access_code 分离字段（且存在无关对象的 code 字段）
    rsc_b = json.dumps(
        [
            1,
            '10:{"code":"zhCN","label":"简体中文"}\n'
            '11:{"url":"https://115cdn.com/s/swlo58o33q6","access_code":"x7y8"}\n',
        ],
        ensure_ascii=False,
    )
    html_b = f"<!doctype html><html><body><script>self.__next_f.push({rsc_b})</script></body></html>"
    extracted_b = extract_share_link_from_resource_page(
        extract_next_f_chunks_from_html(html_b),
        html_b,
    )
    assert extracted_b is not None
    assert extracted_b.share_code == "swlo58o33q6"
    assert extracted_b.receive_code == "x7y8"
    assert extracted_b.normalized_url == "https://115cdn.com/s/swlo58o33q6?password=x7y8"

    # Case C: 忽略 <script> 中的无关 code=2000，正确从可视 HTML 提取访问码 p3q4
    html_c = (
        '<html><head><script>window.__cfg={code:"2000"};</script></head>'
        '<body><a href="https://115cdn.com/s/swlo58o33q6">打开115</a>'
        "<div><span>访问码：</span><span>p3q4</span></div></body></html>"
    )
    extracted_c = extract_share_link_from_resource_page([], html_c)
    assert extracted_c is not None
    assert extracted_c.receive_code == "p3q4"

    # Case D: 浏览器提取返回 {url, code} 对象时补齐访问码
    class _FakeEvalPage:
        url = "https://re0.me/resource/slug1"

        def evaluate(self, _script: str) -> Dict[str, str]:
            return {"url": "https://115cdn.com/s/swlo58o33q6", "code": "m4n5"}

        def content(self) -> str:
            return "<html></html>"

    assert (
        client_a._extract_share_url_from_page(_FakeEvalPage())
        == "https://115cdn.com/s/swlo58o33q6?password=m4n5"
    )
