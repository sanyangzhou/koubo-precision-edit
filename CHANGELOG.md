# Changelog

## 1.3.0 - 2026-11-29

### Added
- 字幕烧录可逆（铁律级）：烧录前归档「未烧字幕定稿片 + .ass + 词级时间轴」三件套；改样式 = 改 .ass 从定稿片重烧，分钟级零画质损失
- 带字幕输入形态检测（软字幕/外挂字幕/烧录字幕三分法）：禁止见带字幕视频就判"做不了"，按形态给字幕层权限
- whisper.cpp 自动兜底（`fallback_whispercpp.py`）：ctranslate2 segfault 时自动下载预编译主程序 + ggml 模型（走 hf-mirror 镜像）继续转写，产出与主路线同构
- 转写 `--model auto`：按 CPU 核数自动选档（≥12 核 medium / ≥6 核 small / 其余 base），低配机器速度换精度
- 转写进度可视化：百分比进度逐行刷新 + 素材时长/预计耗时预告，不再"以为卡死"
- SKILL.md「首次使用预期」表：模型下载体积、CPU 转写耗时、兜底下载的等待量与告知话术

### Fixed
- **跨平台字体崩溃**：gen_cover.py 写死 `C:/Windows/Fonts` 在 Mac 直接崩 → Noto Sans SC（OFL）子集化（ASCII+GB2312+常用符号，2.2MB）打包进 `scripts/fonts/`，加载改四级兜底（技能内 → Windows 系统 → Mac/Linux 系统 → 报错指引）；标题含子集外生僻字时自动整段切系统字体，防豆腐块（cmap 手动解析，不依赖 fontTools）
- 技能包体积压缩至 1.4MB（全量字体 10.5MB 超出平台 3MB 上限）
- **模型缓存写死盘符**：HF_HOME 固定 E:/ 在无 E 盘机器失效 → 有 E 盘才启用，否则默认用户缓存目录

## 1.2.0 - 2026-11-18

### Added
- 素材展示智能穿插（画中画 contain 安全缩放模板）
- ffmpeg 自动定位（PATH → imageio-ffmpeg）+ 缺失时智能体自动安装
- faster-whisper 原生层 segfault 降级路径（whisper.cpp 兜底 / 段级模式）
- gen_cover.py 封面标题字号自适应（超画布 92% 宽自动缩，防裁切）
- verify_sync.py 内置 349 字繁简兜底映射（opencc 缺失时生效）
- 文档：ASS 两大静默失败坑（绝对路径误解析 / 裸秒时间戳静默丢字幕）、BGM amix 音量档位、PIP contain 缩放模板

### Changed
- 能力介绍全面改版：免人工修字、表情体检、素材穿插等卖点前置
- 触发词扩充至 16 个

## 1.1.0 - 2026-11-18

### Added
- 停顿区表情体检：RMS 实测语音边界 + Haar 级联闭眼检测，区分表情动作与自然眨眼（≤0.15s 放行）
- pause_expression_scan.py 实测 8 处停顿精确命中 1 处真表情、零误杀
- cut-rules 停顿默认档 0.30s → 0.15s（用户既定呼吸偏好）
- 字幕实测校准（先变速后烧字幕 + 成片回转写模糊对齐）
- gen_cover.py 封面生成（选帧打分 + 顶部锚定 3:4 裁切 + 底部渐变暗带）

### Fixed
- verify_sync.py 繁体回转写拉低比对分数 → opencc 归一化

## 1.0.0 - 2026-11-17

- 首版：词级体检（全片词级转写 + 实测静音 silencedetect + 切片探针重转）、剪映草稿路线、
  决策单闸门、9 步流程框架
