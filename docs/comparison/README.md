# 复现《Big Buck Bunny》8K120 对比

影片版权归 Blender Foundation 所有。节选和改编画面按 CC BY 3.0 分发。[署名和授权](NOTICE.md) · [官方片源](https://download.blender.org/peach/bigbuckbunny_movies/BigBuckBunny_640x360.m4v.zip)

## 取得相同输入

直接下载[用于测试的原片节选](https://github.com/a13718434469/8K-Dolby-Workstation/releases/download/demo-8k120-hardcut-v1/big-buck-bunny-source.mp4)，或从官方包的 `BigBuckBunny_640x360.m4v` 截取下面的区间。节选从 14.750 秒开始，显示原片第 354 到 413 帧，画面和 AAC 都采用码流复制。MP4 含非关键帧起点所需的预读数据，统计显示帧数时用 `ffprobe -count_frames`。

```shell
ffmpeg -ss 14.750 -i BigBuckBunny_640x360.m4v -t 2.500 -map 0:v:0 -map 0:a:0 -c copy -map_metadata -1 -metadata "title=Big Buck Bunny (2008) - excerpt" -metadata "copyright=(c) copyright 2008, Blender Foundation / www.bigbuckbunny.org; CC BY 3.0 https://creativecommons.org/licenses/by/3.0/" -movflags +faststart big-buck-bunny-source.mp4
```

## 制作成片

在[演示版本源码](https://github.com/a13718434469/8K-Dolby-Workstation/tree/demo-8k120-hardcut-v1)目录中运行。命令显式保留影片原声。最终视频轨包含独立生成的 Dolby Vision 8.4 元数据，音轨为 AAC。

```powershell
.\setup.bat -CoreOnly
.\.venv\Scripts\python.exe cli.py --master-8k120 --audio-mode copy -i big-buck-bunny-source.mp4 -o master.mp4 --workspace render --preset veryfast --crf 17
```

工作站在原分辨率估计运动，按原时间戳保护检测到的切镜。Real-ESRGAN x4plus 的 4 倍模型输出为 2560×1436，再缩放至 7680×4308，居中补边到 7680×4320。高频纹理由模型推算。下载完整 MP4 可检查编码结果、实际运动和 HDR 显示效果。[8K120 MP4](https://github.com/a13718434469/8K-Dolby-Workstation/releases/download/demo-8k120-hardcut-v1/big-buck-bunny-8k120.mp4)

## 检查切镜

帧号从零开始。原片第 23 帧仍是溪流，第 24 帧出现小鸟。24→120 插帧时，原片第 23 帧对应输出第 115 帧；第 115–119 帧应停留在溪流，第 120 帧进入鸟的镜头。两个版本的切点都在 1.000 秒。回归测试另覆盖 24000/1001 fps、非整数倍率、单帧闪白、靠近片头和片尾的切点。

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_master_cuts.py -v
```

本片最终解码为 300 帧，切点两侧的显示时间戳为 0.991667 秒和 1.000000 秒。逐帧对照片源的两个镜头，输出 115–119 帧均与旧镜头对应。成片含 Dolby Vision 8.4 Level 13，300 帧 L1 亮度元数据均经封装后回读。两版可播放的 108 个 AAC 包载荷和时间戳一致。[机器可读核验结果及 SHA-256](https://github.com/a13718434469/8K-Dolby-Workstation/releases/download/demo-8k120-hardcut-v1/verification.json)

## 首页预览

动图从节选第 14 帧开始，覆盖 24 张原片帧与同时段的 120 张输出帧。两侧每秒展示 24 张画面，左侧各保持 5 个时间刻度，右侧每个刻度展示下一张成片帧。安装 Pillow 10.1 或更高版本，并确保 FFmpeg 在 PATH 中，然后运行：

```shell
python examples/animation_comparison.py big-buck-bunny-source.mp4 master.mp4 comparison.gif --start-frame 14 --frames 24
```

静态图取自 2.000 秒（原片第 48 帧、成片第 240 帧）。原片从坐标 (238, 12) 裁出 152×112，成片从 (2856, 150) 裁出 1824×1344；纵坐标包含成片上方的 6 像素补边。两个裁区都以 Lanczos 缩放至 456×336。浏览器预览将原片从 SMPTE 170M 色域和矩阵、BT.709 传递函数转为 sRGB，右侧将 HLG 基础层进行 Mobius 色调映射并转为 sRGB。
