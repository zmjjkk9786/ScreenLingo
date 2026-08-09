# ScreenLingo 1.3.0 Verification (in progress)

- 验证日期：2026-08-09
- 系统：Windows 11，20 逻辑处理器
- Python：3.14.6
- OCR：RapidOCR 3.7.0 / ONNX Runtime 1.28.0
- 测试游戏画面：`Fate/stay night REMASTERED Ver 1.4.2.391` 的已保存标题页与菜单页

## 当前状态

**本轮后台门禁与真实 Fate 验收通过。** 2026-08-09 的性能开发完全在后台进行；2026-08-10 经用户允许启动测试实例、推进台词并检查悬浮字幕。焦点恢复、控制面板自动暂停、自动模式 HUD 过滤、空白转场保留、长句完整性和同背景换句均已复测。1.3.0 仍保持 Draft，等待更长时间人工游玩与发布打包门禁。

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
- 手动/首次捕获始终扫描完整绑定窗口；自动最小化后等待 500 ms 再取第一帧，避免把仍在退出的控制面板带入截图。
- 局部变化判定忽略最大单点闪烁并统计随后八个分散采样点；逐字动画需连续两次稳定才进入 OCR/API。
- HUD-only、菜单和空白转场保留上一条有效字幕；请求期间换页允许短暂显示已完成的上一句，并立即追赶最新帧。
- 翻译质量门禁会识别“英文多分句、中文却直接以而且/但是等承接词起句”的末半段漏译，并用精确原文自动纠偏一次。

## 自动化门禁

```text
.venv\Scripts\python.exe -m unittest discover -s tests
Ran 76 tests
OK

.venv\Scripts\python.exe -m compileall -q screenlingo scripts tests
compileall: OK

git diff --check
PASS
```

新增回归覆盖线程预算、实际传给 RapidOCR 的 ONNX Runtime 参数、窄字幕条/完整窗口/裁剪文本带三种预热形状、绑定游戏焦点恢复、控制面板恢复自动暂停、启动连接预热条件、右上角短 HUD 与顶部正文的区分、空转场字幕保留、过期结果追赶、强制全窗口扫描、分散细文字变化和末半段漏译纠偏。离线保存截图还完成了两次端到端 OCR 冒烟测试，均未调用 API。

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
4. Fate 自动模式的转场帧可能只剩右上角 `Auto Mode x1`。旧逻辑会把这个高亮短 HUD 当正文，并让自适应 OCR 文本带永久漂移到屏幕顶部。修复后极右上角的短状态标签不会参与正文亮度竞争；HUD-only 帧返回空文本并触发完整窗口回退，同时保留上一条有效正文的焦点带。
5. 多分句长台词曾只显示末半句。`Making someone younger than me do all the work would be embarrassing, and I feel bad for Sakura coming here so early in the morning.` 的直接 OCR/翻译结果应为“让比我小的人干所有的活太丢人了，而且樱花这么一大早就过来，我也觉得过意不去。”；新增结构门禁后实机重新捕获显示完整两部分。
6. 全屏签名的全局均值对同背景换句不够敏感：`But I'm too late.` 换成 `Breakfast looks to be done already.` 的旧算法差异只有 6.04，低于默认阈值 12。新算法对同一组真实截图得到 12.625；重启后 4 秒样本已更新为“早餐似乎已经做好了。”，10 秒样本保持稳定。
7. 转场黑帧和逐字显示期间保留上一句；`But I'm too late.` 完整出现后更新为“但我已经太迟了。”。菜单出现时也没有把 `Save / Load` 覆盖到字幕层。

重启复测结果：启动连接预热在 1212 ms 内恢复完整 25 模型列表，用户选择仍为 `qwen3.5-plus`；后台 F8 启动后主窗口成功最小化，系统前台句柄直接回到已绑定 Fate，无需人工 Alt 切换；运行中恢复控制面板后状态明确显示自动暂停，未继续捕获面板。HUD-only 转场始终保留旧字幕且未显示 `Auto Mode x1`，下一条正文可以恢复。测试中误触发的 Fate 自动模式已用游戏菜单暂停，没有确认跳过、存档或读取操作；验收结束后 ScreenLingo 已关闭，Fate 留在暂停菜单。

## 发布前仍需完成

1. 用正常人工游玩连续跑至少 30 分钟 ADV/NVL 混合场景，记录服务端长尾延迟、误触发率与任何漏句；不要依赖窗口消息模拟 Fate 操作。
2. 在干净 Windows 环境执行安装/静默启动/单实例/升级配置回归，并验证发布包不包含本地密钥、缓存或测试截图。
3. 上述门禁通过后再更新版本号、稳定版说明与正式发布结论；Draft PR 不提前合并或发布。
