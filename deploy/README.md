# 子路径部署

以下是站点的布置方式。路径、域名、服务账号、TLS 与反向代理策略需按所在主机设置。

- Django 在站点的通配路由之前添加 `path('Tripilot/', include('config.tripilot_urls'))`。将本目录的 `tripilot_urls.py` 放在项目的 config 包中，确认 `portal/index.html` 可读。
- 前端使用相对路径。Nginx 在 http 层加载 `tripilot-zones.conf`，在 HTTPS server 中引用 `tripilot.nginx` 的内容。站点原有的 Django 代理继续接收入口页请求。
- `current` 是包含 backend、frontend、portal、examples 的版本目录。运行目录 runs 和 cache 单独挂到可写 data 目录，不能发布到静态站点。media 目录单独存放 Tripilot.pdf 和 Tripilot.mp4。
- Web 服务与只读 MCP 工具分别绑定回环地址的 8765 和 8766 端口。使用独立服务账户和虚拟环境，分别安装项目依赖和 requirements-mcp.txt。部署模板使用 systemd。
- 服务端环境文件应由管理员持有并限制读取。设置 `TRIPILOT_PUBLIC=1` 后，JS 安全密钥由 Nginx 代理添加。根据[高德官方示例](https://lbs.amap.com/api/javascript-api-v2/guide/abc/jscode)设置本机的 `tripilot-amap.inc`，只允许已登记域名。不要提交该文件或实际密钥。
- 公开应用不要直接运行有文件和命令权限的 CLI。可使用独立的 OpenAI 兼容服务，也可留空使用规则解析。socket 模式是可选的本机受限适配器，未安装时自动回退。
- 检查 `manage.py check`、`nginx -t` 及站点既有页面，再验证入口、PDF、视频、示例、天气和 MCP 工具。独立工具只提供公开样例及试算。
