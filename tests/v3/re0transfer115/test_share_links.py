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
