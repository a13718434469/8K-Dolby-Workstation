# 运动压力测试

2 秒的原创测试片包含 48 张 384 × 216 的输入帧。圆弧和细栅横移，圆盘高速穿过前景栅栏，最后三个镜头快速切换。运动方程已公开，可以独立画出任一中间时刻应有的画面。[24 fps 原片](https://github.com/a13718434469/8K-Dolby-Workstation/releases/download/v3.3.0/motion-lab-source.mp4) · [8K120 完整成片](https://github.com/a13718434469/8K-Dolby-Workstation/releases/download/v3.3.0/motion-lab-8k120.mp4) · [逐帧核验](verification.json)

| 素材时间 | 并排播放 | 观察位置 |
| --- | --- | --- |
| 0–0.750 秒 | [细线横移](https://github.com/a13718434469/8K-Dolby-Workstation/releases/download/v3.3.0/motion-lab-pan-comparison.mp4) | 注意圆弧边缘和密集斜线之间的间距 |
| 0.750–1.417 秒 | [高速遮挡](https://github.com/a13718434469/8K-Dolby-Workstation/releases/download/v3.3.0/motion-lab-occlusion-comparison.mp4) | 注意圆盘从栅栏背后露出时的轮廓 |
| 1.417–2 秒 | [连续硬切](https://github.com/a13718434469/8K-Dolby-Workstation/releases/download/v3.3.0/motion-lab-cuts-comparison.mp4) | 逐帧比较斜条纹换向的时刻 |

每段并排视频以四分之一速度播放，左侧显示原片在该时刻的上一张输入帧，右侧显示同一时刻的成片。网页预览把 HLG 转为 SDR，再以源片宽高展示。完整成片可按 8K 原尺寸查看。导出选择保留源音频，AAC 为无声参考轨。

## 哪一帧最难

![两个运动镜头中边缘偏差最大的插帧局部](worst-frames.png)

在各镜头的所有中间帧上，将成片缩回 384 × 216，用底部六枚灰阶块校准亮度，然后在 x=12–371、y=8–177 的区域比较亮度梯度超过 25 级/源像素的边缘。F1 是 0–1 的无量纲分数，同时计入缺失和多余边缘，允许横纵各 1 个源像素的偏差。图中每行都取该镜头得分最低的一帧，截取差异最集中的 112 × 64 区域，以最近邻放大 3 倍。右列为程序按该时刻重画的参考图。[分析代码](inspect_chart.py)

| 镜头 | 检查的中间帧 | 原片保持时的平均 F1 | 8K120 成片平均 F1 | 成片最低 F1 |
| --- | ---: | ---: | ---: | --- |
| 细线平移 | 72 | 0.9876 | 0.9986 | 0.9782，第 89 帧 |
| 快速遮挡 | 64 | 0.8830 | 0.9607 | 0.8901，第 169 帧 |

两处最低分都出现在切点前最后一帧。切镜保护沿用旧镜头最后一张输入帧，几何参考图中的圆盘在剩余的 1/30 秒仍在向右移动。下一张图另取镜头内部的最低分帧，首尾各排除一个源帧间隔，可观察实际插帧时的边缘误差。此指标专门测边缘位置，色彩、振铃和观看时的主观流畅度需另看原视频。

![排除首尾保护区间后的两组最差镜内插帧裁切](interior-frames.png)

第 147 帧（1.225 秒）的遮挡处可见红色残影，栅栏旁的圆盘边缘比右侧参考图更宽。第 58 帧（0.483 秒）的细线位置接近参考，线条外观更软。完整成片中的 Real-ESRGAN 实际推理至 1536 × 864，随后适配到 7680 × 4320。

## 切点时间

![连续切镜前后的原片及成片帧号](cut-strip.png)

右下的灰阶标记随镜头交替明暗。分别解码两个 MP4，从成片实测标记翻转的帧号，并回读显示时间戳。此检查刻画本片的四个已知切点，其他素材的检测表现需要按实际镜头核对。

| 原片帧号 | 成片首次切入新镜头的帧号 | 两片实测 PTS（秒） |
| ---: | ---: | ---: |
| 18 | 90 | 0.750000 |
| 34 | 170 | 1.416667 |
| 39 | 195 | 1.625000 |
| 44 | 220 | 1.833333 |

按第 0 帧起算，四个已知硬切的偏移均为 0 帧。标记区在所有 240 帧中只落在明、暗两侧，未检出中间灰阶。全片实际触发了 **5 次**切镜保护。横移细线从输入第 0 帧走到第 1 帧时，FFmpeg 的 `scdet` 分数达到 13.791，高于当前阈值 10。这个连续运动区间被额外保持，开头可能有短暂停顿。真实动画的结果见 [Big Buck Bunny 逐帧对比](../comparison/README.md)。

## 实际花了多久

每次导出从同一 SHA-256 的原片开始，以便携包 CLI 执行 `--master-8k120 --audio-mode copy`，写出 MP4、质量报告并等待子进程退出。表中的时间涵盖解码、插帧、模型推理、编码、封装和程序自检。2 秒测试包含固定启动开销，长片可按自己的硬件复测。

| 显卡和 CPU | 总耗时 | 整卡显存起始 → 采样峰值 | 工作盘采样峰值 |
| --- | ---: | ---: | ---: |
| RTX 3070 Ti Laptop 8 GiB · Core i9-12900H | 18 分 51 秒 | 2608 → 4411 MiB | 76.5 MiB |
| RTX 5090 32 GB · Core Ultra 9 285K | 6 分 38 秒 | 25916 → 27659 MiB | 76.4 MiB |

发布的对比成片来自 3070 Ti Laptop 测试。该次导出使用前一版界面的便携构建，5090 使用 v3.3.0 候选便携包。已逐文件核对两包中本测试使用的 CLI、插帧与超分模块、模型权重、FFmpeg 和杜比工具，它们的 SHA-256 相同。5090 测试时另有 GPU 负载在运行。两个时间均为整机端到端的单次实测。[原始计时、容量和组件哈希](benchmarks.json)

显存值以 0.5 秒为目标间隔读取 NVIDIA GPU 0 整卡占用，包含桌面及其他进程。工作盘以约 0.5 秒间隔统计独立工作目录内文件的逻辑大小，模型、软件、源片和最终输出另计。两项采样都可能错过瞬时峰值。[计时代码](benchmark.py)

## 复现

下载此版本的原片和 Windows 便携包，解压后从本目录运行。最后一个参数指定新的导出目录。下载源片的 SHA-256 为 `2540deeca56eb03606213eabccb4b870026623fb2411bfa302092f05fe7d1f95`。

```powershell
python benchmark.py "D:\Apps\B站投稿助手" ".\motion-lab-source.mp4" ".\run-01"
```

生成测试片需要 NumPy 和 FFmpeg。复查画面另需 Pillow、ffprobe，以及带 zscale 和 tonemap 的 FFmpeg。下面的命令把视频写入当前目录，核验图和 JSON 写入已有的 `inspection` 目录。

```powershell
python chart.py motion-lab-source.mp4
New-Item -ItemType Directory inspection
python inspect_chart.py motion-lab-source.mp4 ".\run-01\motion-lab-8k120.mp4" inspection --clips previews
```

本项目原创测试图、测试片及其对比裁切以 [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/) 公开。脚本遵循仓库 MIT 许可。另有真实动画 [Big Buck Bunny 对比](../comparison/README.md)，授权及署名见该页。
