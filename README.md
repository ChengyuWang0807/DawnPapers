# 朝闻道 · DawnPapers

个人 AI 技术前沿日报和本地资料库。用 3～5 分钟浏览研究、开源项目、模型发布和 AI 产品动态，按需回到原文核对。

当前提供开发环境自检和离线样本测试。已有实验原型及个人数据独立保存。正式阅读界面和资料库尚待开发。

## 本机开发

首次使用请按[代码骨架及运行环境](docs/代码骨架及运行环境.md)在仓库根目录同步独立环境，需要 uv 和 uv 管理的 Python 3.11。准备好后在 PowerShell 中运行自检和测试。

```powershell
.\.venv\Scripts\python.exe -E -X utf8 -m dawn_papers.cli check
.\.venv\Scripts\python.exe -E -X utf8 -m unittest discover -s tests -v
```

## 项目文档

- [产品规划书](docs/产品规划书.md) 记录产品行为和待定问题
- [开发手册](docs/开发手册.md) 记录当前任务、决策与验证进度
- [首次设置](docs/设计稿/首次设置-桌面版-v1.png) · [资料库](docs/设计稿/资料库-桌面版-v1.png)
