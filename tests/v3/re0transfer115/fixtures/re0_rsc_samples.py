"""脱敏的 re0.me Next.js __next_f RSC 与 HTML 测试夹具（不含任何真实 Cookie 或账号信息）。"""

from __future__ import annotations

import json


def build_detail_html_with_resources() -> str:
    """构造包含 groupData['115'] 与其他网盘资源的 re0.me 详情页 HTML（含 $hex 引用）。"""
    rsc_lines = [
        '1a:{"nickname":"影巢官组"}',
        '1b:{"nickname":"测试分享者"}',
        (
            '20:{"slug":"free115slug01","website":"115","remark":"沙丘2 2160p Remux 杜比视界 中字",'
            '"user":"$1a","submitted_at":"2026-12-20 12:00:00","share_size":"62.4 GB",'
            '"video_resolution":["2160p"],"source":["Remux"],"subtitle_language":["中字"],'
            '"subtitle_type":["内封"],"unlock_points":0,"is_official":true}'
        ),
        (
            '21:{"slug":"paid115slug02","website":"115","remark":"沙丘2 4K 原盘 DIY简繁特效",'
            '"user":"$1b","submitted_at":"2026-12-21 09:30:00","share_size":"88.1 GB",'
            '"video_resolution":["4K"],"source":["原盘"],"subtitle_language":["简繁"],'
            '"subtitle_type":["特效"],"unlock_points":20,"is_official":false}'
        ),
        (
            '22:{"slug":"aliother99","website":"aliyun","remark":"阿里云盘资源应被忽略",'
            '"unlock_points":0}'
        ),
        '23:["$20","$21","$22"]',
        '24:{"115":"$23","aliyun":["$22"]}',
        '25:["$","div",null,{"groupData":"$24"}]',
    ]
    payload = json.dumps([1, "\n".join(rsc_lines)], ensure_ascii=False)
    return f"<!doctype html><html><body><script>self.__next_f.push({payload})</script></body></html>"


def build_detail_html_with_media_and_resources() -> str:
    """构造同时包含无关榜单条目、目标影片元数据（含未解析子引用）与 groupData 的详情页 HTML。"""
    rsc_lines = [
        (
            '10:{"trendingList":[{"tmdb_id":"999999","type":"movie","title":"无关热门电影",'
            '"poster_path":"/unrelated.jpg","overview":"不应误命中"}]}'
        ),
        (
            '11:{"tmdb_id":"438631","type":"movie","title":"沙丘","original_title":"Dune",'
            '"release_date":"2021-09-15","poster_path":"/d5NXSklXo0qyIYkgV94XAgMIckC.jpg",'
            '"overview":"保罗·厄崔迪随家族前往宇宙最危险的星球厄拉科斯。","credits":"$99"}'
        ),
        '1a:{"nickname":"影巢官组"}',
        (
            '20:{"slug":"free115slug01","website":"115","remark":"沙丘 2160p Remux",'
            '"user":"$1a","submitted_at":"2026-12-20 12:00:00","share_size":"58.2 GB",'
            '"video_resolution":["2160p"],"unlock_points":0,"is_official":true}'
        ),
        '23:["$20"]',
        '24:{"115":"$23"}',
        '25:["$","div",null,{"groupData":"$24"}]',
    ]
    payload = json.dumps([1, "\n".join(rsc_lines)], ensure_ascii=False)
    return f"<!doctype html><html><body><script>self.__next_f.push({payload})</script></body></html>"


def build_search_html_with_media() -> str:
    """构造包含电影与剧集搜索条目的 re0.me 搜索页 HTML。"""
    rsc_lines = [
        (
            '10:{"results":['
            '{"tmdb_id":693134,"media_type":"movie","title":"沙丘2","original_title":"Dune: Part Two",'
            '"release_date":"2024-02-27","poster_path":"/dune2.jpg","overview":"续集"},'
            '{"tmdb_id":1399,"media_type":"tv","name":"权力的游戏","original_name":"Game of Thrones",'
            '"first_air_date":"2011-04-17","poster_path":"/got.jpg"}'
            "]}"
        )
    ]
    payload = json.dumps([1, "\n".join(rsc_lines)], ensure_ascii=False)
    return f"<!doctype html><html><body><script>self.__next_f.push({payload})</script></body></html>"


CLOUDFLARE_CHALLENGE_HTML = """<!doctype html>
<html>
<head><title>Just a moment...</title></head>
<body><div class="cf-turnstile">Verify you are human</div></body>
</html>
"""

UNLOCKED_RESOURCE_HTML = """<!doctype html>
<html>
<body>
  <a href="https://115cdn.com/s/sw3testunlocked1?password=abcd">打开 115 分享</a>
</body>
</html>
"""

LOCKED_RESOURCE_HTML = """<!doctype html>
<html>
<body>
  <button>确认解锁</button>
</body>
</html>
"""


def build_next_redirect_html(target_path: str) -> str:
    """构造 Next.js App Router 流式软跳转页面（与 re0.me /tmdb/{type}/{id} 真实格式一致）。"""
    # 故意内嵌 ]) 以验证 JSONDecoder 不会被提前截断
    prefix_chunk = json.dumps([1, '0:{"note":"contains_bracket_paren([0])_safely"}'])
    redirect_chunk = json.dumps(
        [1, f'5:E{{"digest":"NEXT_REDIRECT;replace;{target_path};307;"}}']
    )
    return (
        "<!doctype html><html><body>"
        f"<script>self.__next_f.push({prefix_chunk})</script>"
        f"<script>self.__next_f.push({redirect_chunk})</script>"
        "</body></html>"
    )

