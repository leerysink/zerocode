# 首次安装操作版 · 制作工程

源片：`C:\Users\leerysink\Videos\2026-11-27 16-12-15.mp4`（OBS，30:04，1920×1080@60fps）。
成片：`out/zerocode-install-walkthrough.mp4`（9:08，1920×1080@30fps，中文旁白 + 短句烧录字幕）。
成片不入库，本目录的工程文件入库（ADR-0064 / ADR-0074）。

## 文件

| 文件 | 作用 |
| --- | --- |
| `narration.md` | 分幕旁白文稿，一句一行；只讲操作、选择和注意事项 |
| `plan.json` | 每幕的源区间、原速片段、章节卡与等待卡；`maxSpeed` 为 3 |
| `timeline.md` | 源片到成片的分段表，供核对操作与画面是否对应 |
| `build.py` | 装配线：TTS → 时长求解 → 原速片段 → 卡片 → ASS → 合成 |
| `pronounce.mjs` | 复用 demo-video-agent 插件的多音字词典（纯文本，不需要 ffmpeg） |
| `audio/*.vtt` | edge-tts 句级时间戳，字幕与对齐的唯一来源（入库） |

## 重跑

```bash
cd docs/video/install-walkthrough
python build.py tts        # 改完文稿：重配音 + 重出 VTT + durations.json
python build.py report     # 查看片段、等待卡与总时长，不出片
python build.py render     # 全量出片
python build.py render --dry
python build.py burn       # 只重烧字幕与终遍，复用已渲染片段
```

依赖：`imageio_ffmpeg`（自带 ffmpeg 7.1，不需要系统装 ffmpeg/ffprobe）、`edge-tts`、`Pillow`、`node`。

## 剪辑口径

- 九步问答全部保留，但只展示关键提示、作答和结果，不逐秒播放全部日志。
- 关键操作和完成清单保持 1×。
- Docker 安装、镜像构建、沙箱准备三段长等待，先展示真实开头，再切换为「请勿关闭窗口」等待卡。
- 四张章节卡分隔下载、上传、安装、验收；问答段另用操作提示卡收束源录屏中反复切窗的段落。
- 源片音轨整条静音，成片只有中文旁白。
