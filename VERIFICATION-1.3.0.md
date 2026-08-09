# ScreenLingo 1.3.0 Verification (in progress)

- 验证日期：2026-08-09
- 系统：Windows 11，20 逻辑处理器
- Python：3.14.6
- OCR：RapidOCR 3.7.0 / ONNX Runtime 1.28.0
- 测试游戏画面：`Fate/stay night REMASTERED Ver 1.4.2.391` 的已保存标题页与菜单页

## 当前状态

**后台门禁与第一轮真实 Fate 验收通过，焦点修复的重启复测待完成。** 2026-08-09 的性能开发完全在后台进行；2026-08-10 经用户允许启动可见测试实例、推进台词并检查悬浮字幕。现阶段仍不把 1.3.0 标记为正式发布版。

## 问题与依据

RapidOCR 的检测和识别均使用 ONNX Runtime。库默认把 `intra_op_num_threads` 与 `inter_op_num_threads` 设为自动值；在逻辑处理器较多的交互式 Windows 电脑上，短而频繁的 OCR 任务可能因过度并行而更慢，并与游戏争抢 CPU。

官方参数文档允许分别控制两个线程数；官方优化说明也明确指出线程不是越多越快，应在目标机器实测。本轮因此没有继续降低截图清晰度，而是固定画面、固定模型，逐项比较线程数：

- [RapidOCR 参数说明](https://rapidai.github.io/RapidOCRDocs/v3.4.5/install_usage/rapidocr/parameters/)
- [RapidOCR ONNX Runtime CPU 优化说明](https://rapidai.github.io/RapidOCRDocs/v2.1.0/blog/2022/09/23/onnxruntime-cpu%E6%8E%A8%E7%90%86%E4%BC%98%E5%8C%96/)
- [RapidOCR 文本检测耗时讨论](https://github.com/RapidAI/RapidOCR/issues/514)

## 可复现基准

命令：

```powershell
.\.venv\Scripts\python.exe scripts\benchmark_ocr.py <game-frame.png> --runs 5 --warmups 2 --threads=-1,1,2,4,6,8 --no-arena
```

菜单页，960×540，识别结果均为 9 行：

| intra-op 线程 | OCR 中位数 | P90 / 最大值 |
| ---: | ---: | ---: |
| 自动 | 2822 ms | 2924 ms |
| 1 | 1620 ms | 1646 ms |
| 2 | 940 ms | 989 ms |
| **4** | **569 ms** | **586 ms** |
| 6 | 1060 ms | 1120 ms |
| 8 | 1500 ms | 1520 ms |

标题页，960×540，识别结果均为 4 行：

| intra-op 线程 | OCR 中位数 | P90 / 最大值 |
| ---: | ---: | ---: |
| 自动 | 1965 ms | 2157 ms |
| 2 | 519 ms | 564 ms |
| **4** | **368 ms** | **374 ms** |
| 6 | 711 ms | 775 ms |

两张画面中 4 线程均保留完全相同的 OCR 文本，并比自动线程快约 4.9～5.3 倍。CPU 内存池复测存在负载双峰，持续热态收益有限，因此本轮保持 RapidOCR 默认的关闭状态，不用更高内存占用换取不稳定的低样本数字。

## 实现决定

- RapidOCR 3 的 intra-op 线程上限设为 `min(4, os.cpu_count())`，低核心机器不会创建超过可用逻辑处理器的工作线程。
- inter-op 固定为 1；OCR 模型按顺序执行，无需让多个图算子同时争抢线程池。
- 后台预热补齐绑定窗口常用的 720×405 完整画面形状，再预热裁剪文本带；同一标题页的首次完整窗口 OCR 由旧流程的 365～386 ms 降至 296～298 ms。继续增加多行预热只能再节省约 34 ms，却会增加启动期 CPU 工作，因此没有采用。
- 旧版 `rapidocr_onnxruntime` 兼容路径保持不变。
- 用户模型下拉框、完整 `/models` 列表和已保存模型选择均未改动。
- `scripts/benchmark_ocr.py` 保留为可复现性能工具。
- `scripts/live_smoke.py --image ... --ocr-only` 可在完全不读取当前桌面的情况下执行真实 `LocalOCREngine` 路径。

## 自动化门禁

```text
.venv\Scripts\python.exe -m unittest discover -s tests
Ran 68 tests
OK

.venv\Scripts\python.exe -m compileall -q screenlingo scripts tests
compileall: OK

git diff --check
PASS
```

新增回归覆盖线程预算、实际传给 RapidOCR 的 ONNX Runtime 参数、窄字幕条/完整窗口/裁剪文本带三种预热形状、绑定游戏焦点恢复、控制面板恢复自动暂停和启动连接预热条件。离线保存截图还完成了两次端到端 OCR 冒烟测试，均未调用 API。

## 真实 Fate 验收

测试窗口：1920×1080 客户区，低延迟路径捕获为 720×405；本地 OCR、底部字幕、窗口绑定均开启。

第一屏：

```text
SOURCE: "Huh...what?"
完整窗口 OCR: 72 ms
学习后文本带: 46 / 37 / 37 / 37 / 35 ms，中位数 37 ms
TRANSLATION: “哈……什么？”
文本翻译: 4230 ms（云端冷态离群值）
```

推进一条台词后：

```text
SOURCE: As my eyes adjusted, I woke, alarmed.
完整窗口 OCR: 297 ms
学习后文本带: 121 / 39 / 39 / 38 / 39 ms，中位数 39 ms
TRANSLATION: 当我的眼睛逐渐适应光线时，我惊醒了。
文本翻译: 5985 ms（云端冷态离群值）
```

视觉检查确认暗色历史 `"Huh...what?"` 被过滤，只翻译当前亮色行；字幕条位于游戏窗口下方，没有遮挡当前台词或 Windows 任务栏，长宽与字号可读。

### 模型与连接实测

所有候选均来自该账户 `/models` 返回的完整 25 项列表，测试只临时覆盖模型参数，没有修改保存的 `qwen3.5-plus`：

| 模型 | 短句/后续语料表现 | 结论 |
| --- | --- | --- |
| `deepseek-v4-flash` | 首句超过实时模式 15 秒上限 | 不适合当前服务线路 |
| `mimo-v2.5` | 短句 21855 ms | 不适合实时翻译 |
| `minimax-m2.5` | 质量修复阶段未返回可解析 JSON | 不稳定 |
| `qwen3.6-plus` | 短句 7546 ms | 慢于当前模型 |
| `gpt-5.6-luna` | 冷态 4196 ms；后续 1556 / 2338 ms | 可用，但整体未胜出 |
| `qwen3.5-plus` | 冷态 2894 ms；后续 1118 / 1453 ms | 当前综合最优，继续保留 |

先调用 `/models` 建立同一 HTTPS 连接后，`qwen3.5-plus` 同一句首轮降至 1388 ms。由此新增启动后台连接预热：仅在环境变量或加密配置中存在 Key、选择直连且未启用演示模式时执行；它恢复完整模型列表、不调用生成模型、不改模型选择，并把每次预热等待限制为 5 秒。

### 实机发现并修复的交互问题

1. 点击开始后控制面板虽然自动最小化，Windows 仍可能把已最小化面板保留为前台。修复后会解析已绑定游戏句柄并主动恢复游戏焦点。
2. 运行中从任务栏恢复控制面板会遮挡屏幕式游戏捕获区域。修复后控制面板映射时立即暂停实时翻译、废弃正在返回的请求并保留旧字幕。
3. 第一次后台 `/models` 遇到网络重连时曾耗时 22750 ms。预热超时已由 20 秒收紧为 5 秒；失败只显示紧凑提示，正常翻译仍可稍后自行重试。

## 发布前仍需完成

1. 关闭旧测试实例并重启当前代码，确认自动最小化后 Fate 无需人工 Alt 切换即可接回焦点。
2. 运行中恢复控制面板，确认立即自动暂停且不再把面板 OCR 后发往 API。
3. 再连续推进至少三条 ADV/NVL 台词，确认文本带命中、旧句回退与字幕更新都稳定。
4. 完成上述实机步骤后再更新版本号、稳定版说明与发布结论。
