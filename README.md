# MixFleet

**批量混剪 × 多平台多账号发布** —— 把「素材文件夹 → 批量出多版本 → 扫码登录多账号 → 抖音 / 小红书 / 视频号定时发布」收进一条本地流水线。Windows 优先，MIT 开源，素材与 Cookie 都只留在本机。

## 它是什么

- **混剪**：把素材按「钩子 / 正文 / 结尾」分文件夹放好，一次组合出 N 条互不相同的成片。可选项：转场拼接、9:16 裁切、标题/字幕表（TXT 逐行）、BGM，以及变体开关（镜像 / 轻微调色 / 变速）。
- **发布**：界面里扫码登录，多平台、多账号别名管理，批量发布与定时，失败重试与回执记录。发布底座使用 [`social-auto-upload`](https://github.com/dreammis/social-auto-upload)（MIT）。
- **形态**：双击启动的本地 Web 界面，只监听 `127.0.0.1`，不需要装 Python、不看命令行。绿色包解压即用。

> 状态：规范阶段（见 [SPEC.md](./SPEC.md)），v1 正在实现中。

## 合规边界（请先读）

- 仅用于**自有内容**的批量生产与分发；请遵守各平台服务条款与当地法律法规。
- 不提供去水印、去 AI 标识、「去重 / 过原创 / 过查重」类功能，也不建议高频发布或多账号频繁切换。
- 自动化发布存在账号风险（登录态过期、二次验证、限流、封禁），后果由使用者自行承担。

## 许可与致谢

- 本项目：MIT，见 [LICENSE](./LICENSE)。
- 发布底座：[`social-auto-upload`](https://github.com/dreammis/social-auto-upload)（MIT）。
- 混剪模板思路参考：[`kk-mix`](https://github.com/jaikydota/kk-mix)（MIT）。
- 媒体处理：FFmpeg（LGPL/GPL，随包附带时保留其许可声明）。

## 定制 / 二次开发

> 联系：`<CONTACT_PLACEHOLDER>`（闲鱼 / 微信 / GitHub）
