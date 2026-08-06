# ScreenLingo 1.1.0 Verification

验证日期：2026-08-07
系统：Windows 11，双显示器，Per-Monitor DPI
Python：3.14.6
测试游戏：`Fate/stay night REMASTERED Ver 1.4.2.391`
翻译 API：OpenCode Go；保存选择保持 `qwen3.5-plus`
显示方式：底部字幕；本地 OCR、实时优先、自动最小化均开启

## 目标用户研究

本轮不是按功能清单扩张，而是针对视觉小说实时翻译用户反复出现的体验问题收敛：

- LunaTranslator 文档把“窗口移动后必须重框、翻译窗与截图区互相干扰”列为 OCR 工具的典型烦恼，并用绑定窗口、跟随客户区解决：[Binding Game Window in OCR Mode](https://docs.lunatranslator.org/en/gooduse/gooduseocr.html)。
- 同一项目的 OCR 自动化文档指出：应等待游戏文字渲染稳定，并按 OCR 文本相似度过滤轻微识别波动，否则会重复翻译：[OCR Automation Execution Methods](https://docs.lunatranslator.org/en/ocrparam.html)。
- 视觉小说社区近期反馈集中在 UI 复杂、自动翻译偶尔停止、0.5–1 秒延迟仍明显，以及希望全屏覆盖层无需切出游戏：[LunaTranslator or Textractor discussion](https://www.reddit.com/r/visualnovels/comments/1uzk812/which_is_better_lunatranslator_or_textractor/)。
- Steam 同类工具评论指出动态背景会被误认成不存在的字词，用户更看重“少而可用”和翻译质量，而不是继续堆功能：[Realtime Screen OCR Translator reviews](https://steamcommunity.com/app/3923160/reviews/?browsefilter=toprated)。
- 其他覆盖层用户明确要求鼠标能继续操作游戏，并希望单独隐藏译文而不中止后台识别：[Clickable UI under overlay](https://itch.io/t/5258811/solved-clickable-ui-under-overlay)。
- 视觉小说 LLM 用户实践表明，人物名、性别、称呼、术语表和最近多句上下文会直接改善姓名与代词一致性：[character-name/context discussion](https://www.reddit.com/r/visualnovels/comments/1itjthy/why_are_ml_translations_still_looked_down_upon_in/)。

据此确定 1.1 优先级：窗口绑定与跟随 > 稳定后识别和 OCR 去抖 > 上下文/术语一致性 > 随时隐藏译文 > 降低首屏设置负担。

## 发布门禁

```text
.venv\Scripts\python.exe -m unittest discover -s tests -v
Ran 56 tests
OK

.venv\Scripts\python.exe -m compileall -q main.py screenlingo scripts tests
compileall: OK

git diff --check
PASS
```

新增回归覆盖：逐字画面稳定等待、OCR 空格/标点/单字符抖动、六句上下文上限、旧上下文淘汰、术语表数据边界、窗口标题变化后的进程级重连、schema 11 配置修复，以及原有 1.0 全部测试。

## 真实缺陷复现与窗口绑定

1.0 保存的绝对选区为 `1680 × 360 @ (503, 386)`。本轮游戏窗口已经移动到 `1936 × 1119 @ (436, 113)`，当前 NVL 台词位于客户区顶部。旧选区只截到灰色背景：截图成功，但热 OCR 为 377 ms 且没有任何活动文字。

改用 1.1 的窗口解析后，客户区为 `1920 × 1080 @ (444, 144)`，成功识别：

```text
That was ten years ago.
```

实际覆盖层译文：

```text
那是十年前的事了。
```

字幕窗口为 `960 × 112 @ (924, 1232)`，位于游戏下方，不遮挡原文；覆盖层保持鼠标穿透。

把游戏临时移动 `(+60, +30)` 后触发 F9：字幕位置从 `(924, 1232)` 精确移动到 `(984, 1262)`，观察增量也是 `(+60, +30)`。恢复游戏原位后，字幕恢复到 `(924, 1232)`。

## OCR 与端到端延迟

全客户区 960 长边基线：

```text
capture=960×540
hot OCR=1240 ms
text translation=2370 ms（冷连接）
total=3790 ms
```

同一画面只做本地 OCR 的分辨率对照：

```text
800×450: 1090 ms，文字正确
720×405:  884 ms，文字正确
640×360: 1029 ms，文字正确
560×315:  839 ms，文字正确
480×270:  567 ms，文字正确
```

1.1 对绑定的完整游戏窗口采用 720 长边快速首轮；若没有可用 OCR 行，自动用 960 长边回退。没有选择更激进的 480，是为了保留小字号游戏的可靠性。

最终以 schema 11 保存的进程级绑定再次运行 `--ocr-only`：程序自动找到 `fsn2-win64vc14-release.exe`，在 `720×405` 正确认出同一句，热 OCR 为 1227 ms。该值说明 CPU OCR 存在明显运行波动，因此发布记录保留原始测量而不只报告最佳值。

当前保存模型 `qwen3.5-plus` 的同连接热文本请求为 1491 ms、1703 ms。`gpt-5.6-luna` 同一句热请求记录为 1243 ms，`deepseek-v4-flash` 为 1554 ms；`glm-5` 未通过完整性质量门禁。程序保留完整模型列表和用户选择，没有为了基准结果静默换模型。

同一 OCR 文本再次 F9、窗口移动后 F9 和恢复后 F9 均命中规范化文本缓存；控制面板明确显示“命中缓存，未调用 API”。

## 翻译连续性与术语

- 上下文从最近两句扩展到最近六句，并在语言对变化或清除会话时重置。
- 人物/术语表支持固定原名、译名、性别、代词、称呼和专有名词。
- 术语表被放在明确的数据标签中，提示模型忽略其中的指令，只按映射使用。
- 单句实时输出预算调整为 64–180 tokens；短句不再预留 120 tokens，长句仍按源文长度增加。
- 原有目标文字系统、假名、英文残片、否定、数字和可疑截断门禁继续生效。

## 覆盖层与控制面板

- 游戏前台第一次按 F11 后，字幕窗口不可见；第二次 F11 后恢复可见。实时识别状态不变。
- F8/F9/F10/F11 均由低层全局监听处理，按下和抬起不会传给游戏。
- 高级捕获参数默认折叠，首屏保留模型、API Key、语言、人物/术语表、游戏绑定、手动区域、F8/F9/F11。
- 第二次布局验收中，窗口为 `776 × 889`，所有按钮完整可见；发现并修复了第一版折叠布局底部按钮被裁切的问题。

## 发布判断

**PASS**。窗口移动和 NVL 顶部台词导致旧绝对选区失效的问题已在同一 Steam 游戏上复现、修复并反向验证；翻译、缓存、覆盖层、快捷键和界面均有实际运行证据。

## 已知边界

- 窗口绑定跟随位置与大小，但 GDI 仍读取实际可见的屏幕内容；窗口被其他程序完全遮挡、全屏独占、反作弊或受保护画面可能无法捕获。
- 云端模型热态约 1.2–1.7 秒、冷态更慢；客户端无法消除服务端排队。缓存命中不会再次调用 API。
- 完整窗口方便 ADV/NVL 混合布局，手动只框固定对白区仍然是最低 OCR 延迟方案。
