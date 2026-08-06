# ScreenLingo 1.2.0 Verification

验证日期：2026-08-07  
系统：Windows 11，双显示器，Per-Monitor DPI  
Python：3.14.6  
测试游戏：`Fate/stay night REMASTERED Ver 1.4.2.391`  
翻译 API：OpenCode Go；用户选择保持 `qwen3.5-plus`  
显示方式：底部字幕；本地 OCR、实时优先、窗口绑定均开启

## 本轮依据

- 2026 年仍有实时翻译用户反馈 OCR 区域在 DPI 缩放下偏移、无法跟上视觉小说文字：[Thaluna support thread](https://itch.io/t/6000440/not-working)。
- 同类工具对逐字台词采用“等待稳定后再翻译”，避免半句话反复闪烁：[Playto typewriter dialogue](https://playto.dev/blog/typewriter-dialogue/)。
- 近期实时翻译流程把“画面变化且稳定后再 OCR”作为自动化的第一步：[BasicCAT workflow](https://www.basiccat.org/real-time-screen-translator/)。
- Steam 同类产品最常见的差评仍是 1–2 秒延迟、移动背景误识别、译文布局和质量不稳定：[Steam reviews](https://steamcommunity.com/app/3923160/reviews/?browsefilter=toprated)。

因此 1.2 没有增加外围功能，优先处理完整窗口 OCR 延迟、细字变化漏检、缓存碰撞和漏译分句。

## 自动化门禁

```text
.venv\Scripts\python.exe -m unittest discover -s tests -v
Ran 62 tests
OK

.venv\Scripts\python.exe -m compileall -q screenlingo scripts tests
compileall: OK

git diff --check
PASS
```

新增覆盖包括：文本带生成与坐标缩放、裁剪后 OCR 框回映射、文本带失配/旧句回退、历史行过滤、画面缓存禁用、多分句漏译检测与本地文本路径自动纠偏。模型下拉框完整保留的回归测试继续通过。

## 实机发现并修复的缓存碰撞

游戏从 `That was ten years ago.` 推进到下一条 NVL 台词后，旧单点画面签名只报告变化 `0.1`，并按相同签名命中上一句缓存；这是“游戏已经换句但译文不动”的真实原因。

修复包含两层：

1. 本地 OCR 路径不再按画面签名取译文缓存，只按规范化后的真实 OCR 文本缓存。
2. 64×36 签名的每格从一个中心点改为 3×3 面积采样，减少细字落在采样间隙造成的漏检。

修复后连续推进得到 `Miraculously, in the midst of all that, I was saved.`、`My physical body survived.`、`But everything else was scorched... Reduced to ash.` 和 `And so, everything other than my body perished.`；候选版均进入新的 OCR/翻译链，没有再次复用 `That was ten years ago.`。

## 自适应文本带

首次绑定窗口仍以 720×405 扫描完整客户区。识别当前亮显行后，保存覆盖完整宽度并向上下扩展的纵向文本带；下一屏优先裁剪该带，并把 OCR 坐标映射回完整画面。若文本带为空，或画面变化后仍只读到上一句，会立刻重扫全窗口；全窗口仍无字才使用 960 长边高清回退。

真实 Fate 画面测得：

```text
完整窗口：969 ms
同一文本带 5 次：822 / 319 / 391 / 377 / 199 ms，中位 377 ms

多行 NVL 画面完整窗口：1792 ms
560 文本带 5 次：1133 / 409 / 404 / 480 / 567 ms，中位 480 ms
识别：My physical body survived.（未夹带淡化历史）

另一页完整窗口：2280 ms
560 文本带 5 次：1187 / 456 / 715 / 311 / 407 ms，中位 456 ms
```

中位热态降幅约 61%–75%。CPU OCR 仍有明显冷抖动：GUI 首次文本带曾记录 2.3–3.1 秒，因此发布记录保留离群值，不把中位数包装成每次保证。480 与 520 文本带在当前小字号画面均返回空结果；最终保留 560，并以可靠回退优先。

## 翻译 Skill 纠偏

自动翻页时，OCR 完整读到：

```text
But everything else was scorched... Reduced to ash.
```

模型曾只返回 `化为灰烬。`，暴露出原质量门禁没有检查多分句覆盖。1.2 增加仅针对显式多分句英文的低误报长度门禁；失败时本地 OCR 纯文本路径会从精确原文自动重译一次，而不是把残缺译文覆盖到游戏上。

更新后的真实 API 冒烟结果：

```text
SOURCE: But everything else was scorched... Reduced to ash.
TRANSLATION: 但其他一切都已烧焦……化为灰烬。
total=2519 ms
```

目标文字系统、否定、数字、残缺英文和可疑截断门禁继续生效；人物/术语表与最近六句上下文保持不变。

## 发布判断

**PASS**。本轮用同一 Steam 游戏真实推进台词，先复现旧译文缓存碰撞和漏译分句，再验证修复后的连续识别、文本带回退、纯文本翻译及完整模型选择。1.2 显著降低热态 OCR 中位耗时，但不宣称消除了 ONNX 冷抖动或云端延迟。

## 已知边界

- 完整窗口首屏和偶发 ONNX 冷态仍可能超过 2 秒；固定布局追求最低延迟时，手动只框对白区仍更快。
- 云端文本翻译实测约 1.7–2.6 秒，取决于模型、网络和服务端排队；缓存命中不会调用 API。
- GDI 读取实际可见屏幕内容；窗口被其他程序遮挡、全屏独占、反作弊或受保护画面可能无法捕获。
