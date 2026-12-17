# 大肥鱼工作室视觉资产目录（零改代码热替换）

前端自动通过 `/api/studio/manifest` 扫描本目录，放入文件刷新页面即生效。

## 1. 自定义空房间背景图
- 放入 `room-base.jpg`（或 `.png` / `.webp`），自动替换内置 `room-base.svg`。
- 要求：`16:9` 宽图、右侧电脑椅为空椅、前景桌面无 Windows 任务栏与水印。

## 2. 固定机位循环短片（放入 `scenes/` 目录）
支持与空房间完全同机位的循环短视频（`.mp4` 或 `.webm`），切换时自动播放蓝白泡泡云团转场：
- `scenes/coding.mp4`：大肥鱼坐在右侧电脑椅前排查敲代码（自动巡检/排查时自动切入）
- `scenes/sleeping.mp4`：大肥鱼躺在左侧床上睡觉（哄睡/休眠时自动切入）
- `scenes/eating.mp4`：大肥鱼在前景桌前捧碗干饭（投喂时自动切入）
- `scenes/greet.mp4`：大肥鱼贴脸打招呼（开场迎宾时自动切入）
- `scenes/tablet.mp4`：大肥鱼坐茶几看平板（业务问答或日常休闲）

## 3. ROBAM 拟物小图标（放入 `props/` 目录）
放入透明底 `.png` / `.webp` 小图标，按 `studio-props.json` 里的 `id` 命名即可自动替换对应槽位：
- `props/mini.png`（老板电器小程序）
- `props/cookery.png`（ROKI 食神 H5）
- `props/web.png`（管理后台）
- `props/kibana.png`、`props/mysql.png`、`props/gitlab.png`
- `props/gateway.png`、`props/user.png`、`props/goods.png`、`props/product.png`、`props/cookbook.png`、`props/service.png`、`props/article.png`、`props/ai.png`
- 位置坐标与大小可直接改 `studio-props.json` 中的 `x`、`y`（百分比）与 `size`。
