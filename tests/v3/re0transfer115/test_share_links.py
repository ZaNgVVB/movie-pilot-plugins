"""测试 115 分享链接多域名提取、混排提取码与去重逻辑。"""

from __future__ import annotations

from app.plugins.re0transfer115.share_links import (
    extract_115_share_links,
    parse_single_share_link,
)


def test_parse_single_share_link_variants() -> None:
    a = parse_single_share_link("https://115cdn.com/s/sw3abc12345?password=wxyz")
    assert a is not None
    assert a.share_code == "sw3abc12345"
    assert a.receive_code == "wxyz"
    assert a.normalized_url == "https://115cdn.com/s/sw3abc12345?password=wxyz"

    b = parse_single_share_link("https://anxia.com/s/sw3anxia99#1a2b。")
    assert b is not None
    assert b.share_code == "sw3anxia99"
    assert b.receive_code == "1a2b"
    assert b.domain == "anxia.com"

    c = parse_single_share_link("https://115.com/s/sw3plain88", receive_code="qwer")
    assert c is not None
    assert c.receive_code == "qwer"

    assert parse_single_share_link("https://example.com/s/not115") is None
    assert parse_single_share_link("https://115.com/not_share/123") is None


def test_extract_multiline_mixed_text_and_dedup() -> None:
    text = """
    【电影】沙丘2 https://115.com/s/sw3dup001
    【电影重复但带密码】https://115cdn.com/s/sw3dup001 提取码：k9m2
    【剧集】https://v.anxia.com/s/sw3tv002）
    访问码：z7x8
    【其他网盘】https://www.alipan.com/s/ali123456
    """
    items, invalid = extract_115_share_links(text)
    assert len(items) == 2
    assert items[0].share_code == "sw3dup001"
    assert items[0].receive_code == "k9m2"
    assert items[1].share_code == "sw3tv002"
    assert items[1].receive_code == "z7x8"
    assert len(invalid) == 1
    assert "alipan.com" in invalid[0]


def test_strip_json_escaped_backslash_html_entities_and_long_prefix_noise() -> None:
    escaped_html = (
        r'self.__next_f.push([1, "{\"url\":\"https://115cdn.com/s/swlo58o33q6?password=k9m2\"}"])'
    )
    items, _ = extract_115_share_links(escaped_html)
    assert len(items) == 1
    assert items[0].share_code == "swlo58o33q6"
    assert items[0].receive_code == "k9m2"
    assert items[0].normalized_url == "https://115cdn.com/s/swlo58o33q6?password=k9m2"

    # HTML &amp; 实体与显式脏提取码清洗
    entity_parsed = parse_single_share_link(
        "https://115cdn.com/s/swlo58o33q6?password=ab12&amp;foo=bar\\"
    )
    assert entity_parsed is not None
    assert entity_parsed.receive_code == "ab12"

    dirty_code_parsed = parse_single_share_link(
        "https://115cdn.com/s/swlo58o33q6",
        receive_code="ab12\\",
    )
    assert dirty_code_parsed is not None
    assert dirty_code_parsed.receive_code == "ab12"

    # 超长单行前面出现无关 code=true 不应污染 80 字符窗口外的无密码链接
    noisy_line = f'var code=true; {"x" * 120} https://115cdn.com/s/sw3nopwd123'
    noisy_items, _ = extract_115_share_links(noisy_line)
    assert len(noisy_items) == 1
    assert noisy_items[0].share_code == "sw3nopwd123"
    assert noisy_items[0].receive_code == ""
