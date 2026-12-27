# 朝闻道 · DawnPapers

个人 AI 技术前沿日报和本地资料库。用 3～5 分钟浏览研究、开源项目、模型发布和 AI 产品动态，按需回到原文核对。

当前可用的是首次设置、独立资料库和个人设置。日报阅读、采集、推荐和定时运行还未开放。原型样刊及个人数据独立保存。

## 在 Windows 上打开

准备好下方的独立环境后，双击 [启动朝闻道.cmd](启动朝闻道.cmd)。浏览器会打开 [本机设置页](http://127.0.0.1:8765/)。使用期间保留命令窗口，结束时在窗口按 Ctrl+C。若端口已占用，可在仓库根目录运行以下命令，自动选择空闲端口。

```powershell
.\.venv\Scripts\python.exe -E -X utf8 -m dawn_papers.cli serve --port 0 --open
```

选择程序目录外的空文件夹新建资料库，或选择已有朝闻道资料库原样关联。先核对位置，再点保存。当前版本尚未开放搬家功能。选中旧版试刊目录不会自动导入。

首次设置后可修改研究偏好、首批与追加数量（每次各 1～15 条）。普通卡片每期总数不限，AI 产品短讯单独计数。当前可保存设置，出刊和追加功能待开发。设置保存在所选文件夹的 `dawn.sqlite3`，本机通过 `%LOCALAPPDATA%\DawnPapers\location.json` 记录位置与库标识。遇到资料库失联，请恢复原盘再点「重新读取」。自动运行和通知仅保存选择。

## 本机开发

首次使用请按[代码骨架及运行环境](docs/代码骨架及运行环境.md)在仓库根目录同步独立环境，需要 uv 和 uv 管理的 Python 3.11。准备好后在 PowerShell 中运行自检和测试。

```powershell
.\.venv\Scripts\python.exe -E -X utf8 -m dawn_papers.cli check
.\.venv\Scripts\python.exe -E -X utf8 -m unittest discover -s tests -v
```

## 项目文档

- [产品规划书](docs/产品规划书.md) 记录产品行为和待定问题
- [开发手册](docs/开发手册.md) 记录当前任务、决策与验证进度
- [首次设置](docs/设计稿/首次设置-桌面版-v1.png) · [日报首页](docs/设计稿/日报首页-桌面版-v2.png) · [资料库](docs/设计稿/资料库-桌面版-v2.png)
