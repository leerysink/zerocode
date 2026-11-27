# 首次安装实录 · 制作工程

源片：`C:\Users\leerysink\Videos\2026-11-27 16-12-15.mp4`（OBS，30:04，1920×1080@60fps）。
成片：`out/zerocode-install-walkthrough.mp4`（14:28，1920×1080@30fps，旁白 + 烧录字幕 + 倍速角标）。
成片不入库，本目录的工程文件入库（ADR-0064 / ADR-0073）。

## 文件

| 文件 | 作用 |
| --- | --- |
| `narration.md` | 分幕旁白文稿，一句一行；时长以 `audio/durations.json` 为准 |
| `plan.json` | 每幕的源区间与倍速策略（`1` 为关键行原速，`auto` 由旁白时长反推） |
| `timeline.md` | 分段表与删掉的画面，供核对「成片讲的是不是实录里真发生的」 |
| `build.py` | 装配线：TTS → 时长求解 → 分段变速 → 卡片 → ASS → 合成 |
| `pronounce.mjs` | 复用 demo-video-agent 插件的多音字词典（纯文本，不需要 ffmpeg） |
| `audio/*.vtt` | edge-tts 句级时间戳，字幕与对齐的唯一来源（入库） |

## 重跑

```bash
cd docs/video/install-walkthrough
python build.py tts        # 改完文稿：重配音 + 重出 VTT + durations.json
python build.py report     # 只看倍速分配与无人声快进时长，不出片
python build.py render     # 全量出片（约十几分钟）
python build.py render --dry
```

依赖：`imageio_ffmpeg`（自带 ffmpeg 7.1，不需要系统装 ffmpeg/ffprobe）、`edge-tts`、`Pillow`、`node`。

## 为什么不走插件的 compose

插件要求 PATH 上有 `ffmpeg` 与 `ffprobe`，本机没有；且素材幕用冻帧补齐时长，
与 ADR-0073 的「缺口用过渡卡填、不冻帧」冲突。所以这里只借它的词典与文稿约定，
装配自己用 ffmpeg 做：`setpts` 分段变速、`apad` 对齐幕长、libass 一把烧字幕与角标。
