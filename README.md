# 朝闻道 · DawnPapers

个人 AI 技术前沿日报和本地资料库。用 3～5 分钟浏览研究、开源项目、模型发布和 AI 产品动态，按需回到原文核对。

<p align="center">
  <a href="https://chengyuwang0807.github.io/DawnPapers/#promo"><img width="48%" src="docs/video/promo-preview.jpg" alt="播放 36 秒横屏宣传片，看看朝闻道如何筛选消息"></a>
  <a href="https://chengyuwang0807.github.io/DawnPapers/#guide"><img width="48%" src="docs/video/guide-preview.jpg" alt="播放 3 分 04 秒云健配音教程，从首次设置到核对论文原文"></a>
</p>

[宣传片 · 36 秒](https://chengyuwang0807.github.io/DawnPapers/#promo) · [使用教程 · 3 分 04 秒](https://chengyuwang0807.github.io/DawnPapers/#guide) · [下载两部横屏视频（1080p，含片尾二维码、中文字幕和离线播放页）](https://github.com/ChengyuWang0807/DawnPapers/releases/download/v1.0.3/DawnPapers-Videos-1.0.3-QR.zip)

**[下载 Windows 1.0.4（x64 ZIP）](https://github.com/ChengyuWang0807/DawnPapers/releases/download/v1.0.4/DawnPapers-1.0.4-windows-x64.zip)** · [更新说明和校验文件](https://github.com/ChengyuWang0807/DawnPapers/releases/tag/v1.0.4)

完整解压后双击「朝闻道.exe」。首次选择一个空文件夹或已有朝闻道资料库，保存后进入日报，点击「生成今日日报」。从 1.0.4 或更早版本手动升级时，请保留资料库，解压到新目录。若已开启定时出刊且更换了程序路径，请在个人设置中点「同步到本机」。详见[使用说明](docs/使用说明.md)和[系统验收](docs/系统验收.md)。

- 阅读、收藏、检索和导出均在本地完成。出刊和追加需要联网并使用已登录、有可用额度的 Codex CLI。
- 默认首批 10 条，按一次「再加」补充 5 条。两项各可设置 1～50 条，普通卡片没有每期总上限。核验合格的 AI 产品短讯另计，最多 3 条。没有合格原文时宁可少发。
- 默认同一轮按原始信息源合并写卡，每个来源完成后立即展示。可在「个人设置 → 高级设置」开启逐条生成，通常会使用更多 Codex 额度和网络流量。小红点表示未读，打开文章或证据后消失。日报和资料库使用同一份阅读状态。
- 「检查更新」补首批缺额、更新公开线索和短讯。「再加」优先从现有候选中挑选，必要时按主题补查。选用的论文附本地 PDF 及关键页，全部入选条目都有独立 Markdown。
- 按时生成仅处理当前资料库。在个人设置中保存本库偏好后，点「在本机开启」才会自动运行。可选 [Codex 对话入口](skills/dawn-papers/SKILL.md)与页面共用同一套程序。解压、阅读和测试不会注册计划或接管现有设置。
- 从 1.0.5 起，正式 Windows 桌面版在「个人设置 → 程序更新」支持一键升级。打开应用时每天匿名检查 GitHub 正式版，不调用 Codex。点「立即更新」才会下载、校验、备份和重启，失败时尝试恢复旧版。1.0.4 及以前版本需先手动升级一次。

## 查找和标记资料

打开日报右上角的「资料库」。搜索框可同时输入多个词，例如「北京大学 ESPA」，匹配作品名、作者、机构、来源、标签、摘要和深入总结等已保存的文字。可叠加反馈、方向、收录日期和本地 PDF 条件。每页 10 条。点击标题看深入总结，点击日期回到原卡。页脚统计当前匹配内容的 PDF 和证据预览，共用文件只计算一次。

日报和资料库使用同一份本地反馈。收藏独立，感兴趣和不感兴趣互斥，重复点选可撤销。不感兴趣的卡片放到本期最后，撤销恢复顺序。搜索不读取 PDF 内文，不联网或调用模型。切换资料库后，收藏和兴趣留在各自库内。详见[资料库方案](docs/DEV-002-资料库检索与反馈.md)。

## 保存离线版

出刊和追加会更新离线副本。如需重新生成，在「资料库」点击「保存离线版」，然后点「打开资料库目录」。操作覆盖当前库的全部已刊日期，不受搜索、筛选和页码影响。空库没有此按钮。

- 双击 `reports/YYYY-MM-DD.html` 即可翻期、切换日夜和展开详细内容。单独带走一个 HTML 也可以读该期全文。
- 点击卡片上的「Markdown 总结」可找到对应的 `summary.md`。复制离线内容时，将 `reports` 和 `files` 两个目录一起放在同一个文件夹中，保留相对位置，才能继续打开本地 PDF、证据图和总结。部分浏览器会下载 Markdown 或 PDF，不能跳页时按文内页码核对。
- 同一库可再次保存，补齐缺失的导出文件。原附件缺失需先找回。若你改写过同名导出文件，先将个人修改稿另存并移出原位置，再重新保存。页面会列出需要重试的日期。
- 离线日报保留原刊顺序，不包含个人标记。收藏和反馈请在本机服务操作，外部原文需要联网。保存不触发新一轮采集或模型调用。

## 在 Windows 上从源码启动

准备好下方的独立环境后，双击 [启动朝闻道.cmd](启动朝闻道.cmd)。浏览器会打开[朝闻道首页](http://127.0.0.1:8765/)。首次使用将进入设置，已关联时进入最近一期。使用期间保留命令窗口，结束时在窗口按 Ctrl+C。若端口已占用，可在仓库根目录运行以下命令，自动选择空闲端口。

```powershell
.\.venv\Scripts\python.exe -E -X utf8 -m dawn_papers.cli serve --port 0 --open
```

选择程序目录外的空文件夹新建资料库，或选择已有朝闻道资料库。个人设置中的「更换资料库」允许直接编辑目标库的设置，点「保存并切换」生效，取消则回到原库。切换不会复制或合并资料。当前版本尚未开放搬家功能。选中旧版试刊目录不会自动导入。

首次设置和个人设置底部的「高级设置」默认收起。新库首批展示 10 条，每次追加 5 条，两个数量均可调为 1～50 条。已有库沿用保存的数量，选定文件夹后即可修改数量和研究偏好。普通卡片每期总数不限，AI 产品短讯单独计数。设置保存在所选文件夹的 `dawn.sqlite3`，本机通过 `%LOCALAPPDATA%\DawnPapers\location.json` 记录位置与库标识。遇到资料库失联，请恢复原盘再点「重新读取」。自动任务仅允许正式入口当前使用的资料库执行。仅保存自动运行偏好不会注册系统计划。

## 翻阅已收录的日报

新资料库初始为空，不会自动导入样刊。体验库通过仓库外的专用入口启动。使用普通入口时，可点右上角齿轮进入[个人设置](http://127.0.0.1:8765/?settings=1)。

点击左上角日期选择期次。方向和来源可以叠加筛选。点击摘要里带红色虚线的数字核对原文。论文提供本地 PDF、页码和原页预览，其他内容可跳到网页出处。按 Esc 逐层返回。使用交互版请保留本机服务，已保存的离线版可以独立打开。

## 本机开发

首次使用请按[代码骨架及运行环境](docs/代码骨架及运行环境.md)在仓库根目录同步独立环境，需要 uv 和 uv 管理的 Python 3.11。准备好后在 PowerShell 中运行自检和测试。

```powershell
.\.venv\Scripts\python.exe -E -X utf8 -m dawn_papers.cli check
.\.venv\Scripts\python.exe -E -X utf8 -m unittest discover -s tests -v
```

构建 Windows 独立程序时，使用带 Tk 的 Windows x64 Python 3.11 和 .NET Framework 自带 C# 编译器。在新输出路径构建，保留旧版。

```powershell
.\.venv\Scripts\python.exe -E -B -X utf8 tools\build_windows.py --output dist\DawnPapers --zip dist\DawnPapers-1.0.5-windows-x64.zip
```

用独立测试配置打开时，在命令前传入 `--config`。试用库与正式库应使用不同的配置目录和资料目录。

```powershell
.\.venv\Scripts\python.exe -E -B -X utf8 -m dawn_papers.cli --config "$env:TEMP\DawnPapers-demo" open
```

## 项目文档

- [产品规划书](docs/产品规划书.md) 记录产品行为和待定问题
- [开发手册](docs/开发手册.md) 记录当前任务、决策与验证进度
- [首次设置](docs/设计稿/首次设置-桌面版-v1.png) · [日报首页](docs/设计稿/日报首页-桌面版-v2.png) · [资料库](docs/设计稿/资料库-桌面版-v2.png)
