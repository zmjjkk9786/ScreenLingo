# ScreenLingo 1.3.0 Verification (in progress)

- 验证日期：2026-08-09
- 系统：Windows 11，20 逻辑处理器
- Python：3.14.6
- OCR：RapidOCR 3.7.0 / ONNX Runtime 1.28.0
- 测试游戏画面：`Fate/stay night REMASTERED Ver 1.4.2.391` 的已保存标题页与菜单页

## 当前状态

**后台门禁通过，真实连续台词验收待完成。** 本轮按用户要求完全在后台进行：没有捕获当前桌面、切换窗口、发送按键、移动窗口或启动可见界面。现阶段不把 1.3.0 标记为正式发布版。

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
Ran 65 tests
OK

.venv\Scripts\python.exe -m compileall -q screenlingo scripts tests
compileall: OK

git diff --check
PASS
```

新增回归覆盖线程预算、实际传给 RapidOCR 的 ONNX Runtime 参数，以及窄字幕条/完整窗口/裁剪文本带三种预热形状。离线保存截图还完成了两次端到端 OCR 冒烟测试，均未调用 API。

## 发布前仍需完成

1. 在真实 Fate 对话页连续推进 ADV/NVL 台词，比较完整窗口、学习后的 560 像素文本带和回退扫描。
2. 验证游戏运行时 CPU 占用与帧率不因 OCR 发生可感知抖动。
3. 使用用户实际选择的模型复测三句翻译延迟、完整性、否定和多分句修复；当前后台进程没有可用 API Key，因此本轮没有发出网络请求。
4. 完成上述实机步骤后再更新版本号、稳定版说明与发布结论。
