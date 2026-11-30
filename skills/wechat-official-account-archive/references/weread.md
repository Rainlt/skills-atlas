# WeRSS 采集与验收

## 准备授权实例

本方法实际跑通过 [rachelos/we-mp-rss 固定源码](https://github.com/rachelos/we-mp-rss/tree/8fe5bf93874383b5956026f3747885e3674b1857) 的微信读书模式，并在 macOS 上用 Python 3.12 与 SQLite 运行。运行前检查项目当前安装文档及采集实现，尤其是 `_get_mp_cover`、`_get_mp_articles_page`、`_get_mp_content` 和 `parse_mp_articles`。已有 WeRSS 实例时复用其运行目录、配置及 Python 环境。首次部署时按项目文档安装依赖和启动本机实例，在管理界面的微信读书入口由用户扫码授权。为手工采集关闭同一实例的定时采集和正文补抓任务，避免两边同时发请求。脚本在保存授权的 WeRSS 运行目录执行，能够导入 `core.wx.model.weread_mp`。

扫码后先用一个已核实账号的首屏验证会话。`-2041` 属于项目当作访问限制处理的响应之一；同一码的具体缘由须由实际响应和对照检查确认。新账号首次列表请求曾被拒绝，随后同一授权的单次复测成功。因而保留登录、列表和正文三种实际状态。 [上游记录](https://github.com/rachelos/we-mp-rss/pull/475)

## 标题、正文及归档

1. 创建列表输入 JSON，形如 `[{"book_id":"MP_WXS_1234567890","names":["某已核实账号"]}]`。标识可依据已核实的微信读书分享页获得，或者从已知原文的 `__biz` URL 参数解码出公众号数字 ID，再以 `MP_WXS_` 为前缀；数字标识是查找候选，展示名须再核对。对于仅有公众号名称的未核实记录，保留出处和候选匹配结果。
2. 用 `list` 模式读日期窗口。示例中的日期、脚本路径和输出路径替换为当前任务值。默认时区 `Asia/Shanghai`，日期两端均包含；首屏探测可用 `--max-pages 1`。当列表按发布时间有序并跨过起点、或能确认到达末尾时，可计算完整窗口的发文频率。缺失时间、反复页、页数上限及失败须在覆盖中反映。

   ```sh
   PYTHONPATH=/path/to/we-mp-rss /path/to/python /path/to/skill/scripts/collect.py list accounts.json run/titles.json --from-date 2026-11-01 --through-date 2026-11-25
   ```

3. 先筛标题，再从 `articles` 复制入选条目，写成新的 JSON 数组。使用相同日期窗口调用 `body`，只取这一数组内的正文。结果 JSON 逐项保存。后续批次从未完成条目继续，以 `book_id` 和 `review_id` 对账；已出现验证或限制时先停止并报告。状态为 `image_only` 的内容需要通过图片确认主题；列表返回链接可标注来源，未实测能直达时据实说明。

   ```sh
   PYTHONPATH=/path/to/we-mp-rss /path/to/python /path/to/skill/scripts/collect.py body selected.json run/bodies.json --from-date 2026-11-01 --through-date 2026-11-25
   ```

4. 用 `export` 将一个或多个正文结果导出为 UTF-8 HTML、索引及原始 ZIP。对已有本地 HTML 或 Markdown 归档，可直接执行图片步骤。脚本读取 HTML 的 `img`、行内样式背景及 Markdown 内嵌图片，保存指定微信图片域名的 HTTPS 图像，并写入 `图片清单.json`。依赖 `beautifulsoup4` 和 `requests`，可复用 WeRSS 环境。图片下载与列表采集使用各自的请求间隔。需要同一频率时把图片脚本设为 `--jobs 1 --interval 6`。下载目录使用任务临时路径。

   ```sh
   /path/to/python /path/to/skill/scripts/collect.py export text.zip run/bodies.json
   /path/to/python /path/to/skill/scripts/localize_images.py text.zip offline.zip --asset-store run/image-cache
   /path/to/python /path/to/skill/scripts/localize_images.py offline.zip --verify
   ```

5. 复核 ZIP 可解压、图片数量和相对路径，抽查 HTML、Markdown 和背景图，确认图片字节在本地且正文可用。`localize_images.py` 在部分图片不可用时保留其余成果并返回非零状态，缺失原因与涉及文章见清单；首次成包时更新归档说明，写清图片状态。归档索引按文章提供日期、来源、质量与本地位置。采集记录按账号保留身份、列表覆盖、发文日、浏览与归档数量和实际停止原因。
