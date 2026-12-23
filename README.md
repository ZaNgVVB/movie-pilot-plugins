# MoviePilot V3 第三方插件仓库

本仓库按照 [MoviePilot V3 插件开发规范](https://github.com/jxxghp/MoviePilot-Plugins/blob/main/docs/Plugin_Development.md) 组织。

## 在 MoviePilot V3 中添加本插件源

进入 MoviePilot V3 **插件市场 → 插件源管理**，添加以下仓库地址即可搜索并安装：

```text
https://github.com/ZaNgVVB/movie-pilot-plugins/
```

## 插件清单

| 插件 ID | 名称 | 版本 | 说明 |
| --- | --- | --- | --- |
| `Re0Transfer115` | Re0 115 转存助手 | `1.0.0` | 从 `re0.me` 搜索 115 资源并转存至 115 网盘，优先复用 `P115Disk` / `P115StrmHelper` 凭据，支持 115 链接批量/选文件转存与 MP 订阅自动搜转 |

详细使用说明与 NAS/Docker 宿主验收步骤请查看 [plugins.v3/re0transfer115/README.md](plugins.v3/re0transfer115/README.md)。

## 本地校验门禁

```bash
python -m compileall plugins.v3/re0transfer115
python .github/scripts/check_plugin_versions.py package.v3.json
pytest tests/v3/re0transfer115
python .github/scripts/check_federation_css.py --root .
```
