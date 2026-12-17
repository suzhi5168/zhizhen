# 第三方素材与代码来源

本目录的大肥鱼角色动画和部分运行时思路来自上游项目：

- 仓库：https://github.com/PC2005-cloud/dsh-pet
- 固定 commit：`403ace1c6c0ccede536a9212ac925288940c5839`
- commit 时间：2026-12-11 08:59:49 +0800
- 代码许可：MIT（见 `LICENSE.dsh-pet`）
- 素材许可：CC BY-NC-SA 4.0
  - 角色原型「溟月」出自上善无形（B 站 @上善无形）。
  - 鲸鱼娘版本由 ZipZipPipe 设计（B 站 @ZipZipPipe）。
  - 上游许可说明：https://github.com/PC2005-cloud/dsh-pet#许可
  - 本次仅用于个人本地预览，不用于商业用途。

## 选取的上游模块

- `dsh-pet/src/client/pet/animation/media.ts`
  - 复用思路：WebM VP9-alpha 的透明视频选择；Safari 需要 HEVC-alpha `.mov`。
- `dsh-pet/src/client/pet/css.ts`
  - 复用思路：双 `<video>`、透明通道修正滤镜、命中区与 `pointer-events`。
- `dsh-pet/src/client/pet/card/view.ts`
  - 复用思路：双缓冲 video + 气泡槽 + 悬浮提示的 DOM 分层。
- `dsh-pet/src/client/pet/motion/walk.ts`
  - 复用思路：按视频播放时间把角色平移到目标位置，首尾留出静止段。
- `dsh-pet/src/client/pet/card/animation.ts`
  - 复用思路：动画由状态变化驱动，A/B 双缓冲换源。
- `dsh-pet/assets/config.jsonc`
  - 复用内容：动作池分类（idle / turn / drag / clicks / moves / categories / events）、
    点击回应随机抽取、走位动作池，作为本页素材用途分类的依据。

本目录的 `pet-runtime.js` 与 `pet-play.js` 是上述思路的 vanilla JS 适配层，
不直接依赖 DeepSeek Harness、React 或 Cordis 宿主接口。

## 角色动画素材（全部 115 个 WebM）

上游固定 commit 的 `dsh-pet/assets/webm/` 目录共 115 个 WebM，全部复制到本目录的 `assets/`，
文件名改成英文小写短名。下表每行一个素材。

用途分类只有四种：业务、玩耍、点击回应、走动类。

### 业务（19 个）

| 本地文件 | 上游文件名 | 用途分类 |
| --- | --- | --- |
| `assets/idle.webm` | `待机呼吸休闲.webm` | 业务 |
| `assets/think.webm` | `工作状态-思考冒泡.webm` | 业务 |
| `assets/busy.webm` | `工作状态-忙碌点按.webm` | 业务 |
| `assets/tidy.webm` | `工作状态-清点归档.webm` | 业务 |
| `assets/pace.webm` | `工作状态-原地踱步张望.webm` | 业务 |
| `assets/celebrate.webm` | `工作状态-雀跃庆祝.webm` | 业务 |
| `assets/sigh.webm` | `工作状态-垂头叹气冒汗.webm` | 业务 |
| `assets/balance-full.webm` | `余额-钱袋满溢.webm` | 业务 |
| `assets/balance-jingle.webm` | `余额-金袋叮当.webm` | 业务 |
| `assets/balance-normal.webm` | `余额-钱袋如常.webm` | 业务 |
| `assets/balance-frown.webm` | `余额-数金皱眉.webm` | 业务 |
| `assets/balance-empty.webm` | `余额-袋空如洗.webm` | 业务 |
| `assets/balance-broke.webm` | `余额-分文不剩.webm` | 业务 |
| `assets/whisper-wipe.webm` | `碎碎念-擦桌碎碎念.webm` | 业务 |
| `assets/whisper-daze.webm` | `碎碎念-发呆碎碎念.webm` | 业务 |
| `assets/whisper-screen.webm` | `碎碎念-对屏碎碎念.webm` | 业务 |
| `assets/sleep-start.webm` | `睡觉-开始.webm` | 业务 |
| `assets/sleep-loop.webm` | `睡觉-循环.webm` | 业务 |
| `assets/sleep-end.webm` | `睡觉-起来.webm` | 业务 |

### 玩耍（83 个）

| 本地文件 | 上游文件名 | 用途分类 |
| --- | --- | --- |
| `assets/hum.webm` | `悠闲哼歌.webm` | 玩耍 |
| `assets/stretch.webm` | `超大伸懒腰.webm` | 玩耍 |
| `assets/desk-tap.webm` | `原地敲击桌面互动.webm` | 玩耍 |
| `assets/squat.webm` | `原地重力下蹲压缩.webm` | 玩耍 |
| `assets/yawn.webm` | `哈欠连天.webm` | 玩耍 |
| `assets/nap.webm` | `原地小憩沉眠.webm` | 玩耍 |
| `assets/curtsy.webm` | `女仆屈膝礼仪.webm` | 玩耍 |
| `assets/startled.webm` | `被吓一跳.webm` | 玩耍 |
| `assets/spin.webm` | `小幅度原地360度旋转展示.webm` | 玩耍 |
| `assets/sneak-snack.webm` | `偷吃零食被抓住.webm` | 玩耍 |
| `assets/tail-slap.webm` | `用鲸鱼尾巴拍打地面.webm` | 玩耍 |
| `assets/doze-startle.webm` | `打瞌睡被惊醒.webm` | 玩耍 |
| `assets/mirror.webm` | `照镜子.webm` | 玩耍 |
| `assets/dress-up.webm` | `整体换装试色.webm` | 玩耍 |
| `assets/note-taking.webm` | `轻快记录.webm` | 玩耍 |
| `assets/coding.webm` | `写代码.webm` | 玩耍 |
| `assets/fan.webm` | `摇扇纳凉.webm` | 玩耍 |
| `assets/brush-teeth.webm` | `晨间刷牙.webm` | 玩耍 |
| `assets/rubik.webm` | `原地专心玩魔方.webm` | 玩耍 |
| `assets/toy-car.webm` | `原地蹲下玩玩具汽车.webm` | 玩耍 |
| `assets/bubbles.webm` | `鲸鱼吐泡泡特效.webm` | 玩耍 |
| `assets/jump-grab.webm` | `原地跳跃抓碎头顶物品.webm` | 玩耍 |
| `assets/game-rage.webm` | `玩游戏气急败坏.webm` | 玩耍 |
| `assets/water-gun.webm` | `玩水枪.webm` | 玩耍 |
| `assets/violin.webm` | `小提琴演奏.webm` | 玩耍 |
| `assets/whale.webm` | `蓝鲸现世.webm` | 玩耍 |
| `assets/maid-dance.webm` | `优雅女仆舞.webm` | 玩耍 |
| `assets/swing-dance.webm` | `轻快摇摆舞.webm` | 玩耍 |
| `assets/cute-dance.webm` | `可爱宅舞.webm` | 玩耍 |
| `assets/balloon.webm` | `吹气球.webm` | 玩耍 |
| `assets/animals.webm` | `动物环绕.webm` | 玩耍 |
| `assets/kite.webm` | `放风筝.webm` | 玩耍 |
| `assets/gift.webm` | `拆礼物.webm` | 玩耍 |
| `assets/dove.webm` | `变鸽子.webm` | 玩耍 |
| `assets/card-magic.webm` | `扑克魔术.webm` | 玩耍 |
| `assets/spinning-top.webm` | `抽陀螺.webm` | 玩耍 |
| `assets/flute.webm` | `吹笛子.webm` | 玩耍 |
| `assets/butterfly.webm` | `蝴蝶蜜蜂环绕头顶开花.webm` | 玩耍 |
| `assets/cat.webm` | `撸猫.webm` | 玩耍 |
| `assets/bloom.webm` | `凭空生花.webm` | 玩耍 |
| `assets/hobby-horse.webm` | `骑木马.webm` | 玩耍 |
| `assets/juggle.webm` | `三球抛接.webm` | 玩耍 |
| `assets/shuttlecock.webm` | `踢毽子.webm` | 玩耍 |
| `assets/gomoku.webm` | `下五子棋.webm` | 玩耍 |
| `assets/swing.webm` | `荡秋千.webm` | 玩耍 |
| `assets/eat-rice.webm` | `吃白饭.webm` | 玩耍 |
| `assets/snack-bite.webm` | `大口吃零食.webm` | 玩耍 |
| `assets/eat-token.webm` | `吃Token.webm` | 玩耍 |
| `assets/breakfast.webm` | `吃早餐.webm` | 玩耍 |
| `assets/lunch.webm` | `吃午餐.webm` | 玩耍 |
| `assets/dinner.webm` | `吃晚餐.webm` | 玩耍 |
| `assets/ice-cream.webm` | `吃冰淇淋融化.webm` | 玩耍 |
| `assets/crab.webm` | `吃大闸蟹.webm` | 玩耍 |
| `assets/candied-fruit.webm` | `吃糖葫芦.webm` | 玩耍 |
| `assets/noodles.webm` | `吃长寿面.webm` | 玩耍 |
| `assets/watermelon.webm` | `吃西瓜.webm` | 玩耍 |
| `assets/hotpot.webm` | `涮火锅.webm` | 玩耍 |
| `assets/leaves.webm` | `被落叶淹没.webm` | 玩耍 |
| `assets/mooncake.webm` | `中秋赏月吃月饼.webm` | 玩耍 |
| `assets/snowman.webm` | `堆雪人.webm` | 玩耍 |
| `assets/fireworks.webm` | `放烟花.webm` | 玩耍 |
| `assets/zongzi.webm` | `吃粽子.webm` | 玩耍 |
| `assets/rice-cake.webm` | `吃年糕.webm` | 玩耍 |
| `assets/qingtuan.webm` | `吃青团.webm` | 玩耍 |
| `assets/porridge.webm` | `吃腊八粥.webm` | 玩耍 |
| `assets/chongyang-cake.webm` | `吃重阳糕.webm` | 玩耍 |
| `assets/red-envelope.webm` | `收红包.webm` | 玩耍 |
| `assets/fu-char.webm` | `写福字.webm` | 玩耍 |
| `assets/needle.webm` | `穿针乞巧.webm` | 玩耍 |
| `assets/lion-dance.webm` | `舞狮头.webm` | 玩耍 |
| `assets/pumpkin.webm` | `讨糖南瓜灯.webm` | 玩耍 |
| `assets/chrysanthemum.webm` | `插茱萸赏菊.webm` | 玩耍 |
| `assets/river-lantern.webm` | `放河灯.webm` | 玩耍 |
| `assets/ghost.webm` | `萌化小幽灵.webm` | 玩耍 |
| `assets/christmas-tree.webm` | `装点圣诞树.webm` | 玩耍 |
| `assets/sky-lantern.webm` | `放孔明灯.webm` | 玩耍 |
| `assets/tangyuan.webm` | `吃汤圆.webm` | 玩耍 |
| `assets/dumpling.webm` | `吃饺子.webm` | 玩耍 |
| `assets/what-to-eat.webm` | `是啊，吃什么.webm` | 玩耍 |
| `assets/deep-think.webm` | `深度思考碎碎念.webm` | 玩耍 |
| `assets/wait-meal.webm` | `期待开饭.webm` | 玩耍 |
| `assets/eat-bowl.webm` | `吃饭·碗饭.webm` | 玩耍 |
| `assets/eat-ball.webm` | `吃饭团.webm` | 玩耍 |

### 点击回应（7 个）

| 本地文件 | 上游文件名 | 用途分类 |
| --- | --- | --- |
| `assets/wave.webm` | `点击回应-元气挥手.webm` | 点击回应 |
| `assets/click-joy.webm` | `点击回应-开心跃动.webm` | 点击回应 |
| `assets/click-shy.webm` | `点击回应-害羞惊讶.webm` | 点击回应 |
| `assets/click-pout.webm` | `点击回应-傲娇生气.webm` | 点击回应 |
| `assets/click-tickle.webm` | `点击回应-挠痒咯咯笑.webm` | 点击回应 |
| `assets/bump-dizzy.webm` | `碰撞回应-眩晕扶额.webm` | 点击回应 |
| `assets/drag-hold.webm` | `被鼠标拖拽悬空反馈.webm` | 点击回应 |

### 走动类（6 个）

| 本地文件 | 上游文件名 | 用途分类 |
| --- | --- | --- |
| `assets/turn.webm` | `东张西望.webm` | 走动类 |
| `assets/walk.webm` | `螃蟹走路.webm` | 走动类 |
| `assets/float-step.webm` | `原地漂浮踏步.webm` | 走动类 |
| `assets/turn-run.webm` | `原地左转奔跑.webm` | 走动类 |
| `assets/trot.webm` | `开心小跑.webm` | 走动类 |
| `assets/dash.webm` | `侧身急躁跑.webm` | 走动类 |

## 用途分类口径

| 分类 | 数量 | 口径 |
| --- | --- | --- |
| 业务 | 19 | 由业务事件或业务状态驱动的动作：待机、排查过程、完成庆祝、余额展示、碎碎念、睡觉。 |
| 玩耍 | 83 | 与业务无关的动作：随机小动作、玩耍、吃东西、节日、文字、吃白饭玩法。 |
| 点击回应 | 7 | 直接操作角色时的回应：点击、拖拽、碰撞。 |
| 走动类 | 6 | 实际走位和转身用的素材。 |

## 素材加载与朝向

- 素材按需加载：第一次播放时才给 `<video>` 换源，之后由浏览器缓存复用。
- 首屏只预热 `idle.webm` 与 `walk.webm` 两个素材。
- 素材原版朝左。角色朝右走时给视频加 CSS `scaleX(-1)` 做水平翻转。
- 只有待机和走动类保留镜像朝向；其余动作播放前回到原方向，避免文字被镜像。

## 说明

- 上游 WebM 素材为 640 × 360，角色本体在画面中央，周围是大面积透明区。
  智诊页面把视频舞台放大到 1320 × 742.5，使角色可见高度约 553 px。
- Chromium / Chrome 可正确解码 VP9-alpha。Safari / WKWebView 可能丢弃
  alpha 平面并显示黑底；上游通过同名 HEVC-alpha `.mov` 解决，本次未分发
  `.mov` 素材。本地试用建议使用 Chrome。
