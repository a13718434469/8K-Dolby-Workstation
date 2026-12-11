# 8K Dolby Workstation

[中文文档](README.md)

Upscale and interpolate video on Windows, export Dolby Vision Profile 8.4 with a Dolby Atmos soundtrack, and inspect the result in a machine-readable report beside the MP4. The desktop app accepts drag and drop. The CLI uses the same processing code.

![Desktop result showing 7680×4320 at 120 fps, model scale and verified JOC audio](assets/master120-result.png)

This synthetic half-second test started with 12 frames at 24 fps and produced 60 frames at 120 fps. The output signaled Dolby Vision 8.4 Level 13. The pipeline verified all 60 frames of L1 metadata and preserved the encoded payload of the second audio track, an existing E-AC-3 JOC stream.

## Preview your first clip

If Python 3.10+ and FFmpeg's `ffprobe` are on your PATH, open a terminal in the source directory. The included one-second clip contains an FFmpeg test pattern and a sine tone. Preview mode uses the Python standard library and does not download any models.

```powershell
python cli.py --master-8k120 -i assets/preview-24fps.mp4 --plan
```

The preview prints JSON without starting an encode. For the included clip, look for `motion_interpolation`, an output rate of `120` and an audio action of `encode_atmos` for its AAC tone. Try your own clip next. A 24000/1001 fps source targets `120000/1001`, and an existing JOC track can yield `copy_joc`. Actual model use and bitstream checks appear in the final report. For frame-accurate editing, check the synthetic frames around hard cuts.

## Export a master

On Windows with 64-bit Python 3.10+, install the render dependencies. Use a video with an existing E-AC-3 JOC soundtrack, or pass a matching soundtrack separately. Producing a new Atmos stream from ordinary audio requires a configured encoder. The master preset requires a verified Atmos track. [Audio setup](ATMOS_SETUP.md)

```powershell
.\setup.bat -CoreOnly
.\.venv\Scripts\python.exe cli.py --master-8k120 -i "clip.mp4" --audio "soundtrack.eac3" -o "master.mp4"
```

For a picture comparison with the source soundtrack, explicitly add `--audio-mode copy`. This copies the first audio stream from the selected audio source. A source AAC soundtrack remains AAC. During motion interpolation the workstation holds the preceding shot until the first output tick at or after a detected hard cut. The report records the number of detected cuts and protected output frames under `export.cut_protection`.

Open `master.mp4.quality.json` to check the video dimensions, frame rate, Dolby Vision configuration, audio format and processing evidence. Use a compatible playback device to evaluate motion, grading and the spatial mix. A lower-rate HDR or high-bit-depth clip needs the native transcode workflow until high-precision motion interpolation is available.

To open the desktop app, run `.\run.bat`. Select **8K120 双杜比母版（本机）** for a local master. The default Bilibili preset has its own delivery rates and audio choices. Once Bilibili finishes transcoding, inspect the actual playback stream to verify platform delivery.

## Development

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

The application code is distributed under the [MIT license](LICENSE). External tools, models and encoders have their own licenses. [Processing methods](DOLBY_ANALYSIS_NOTICE.md) · [Windows packaging](packaging/BUILD.md)
