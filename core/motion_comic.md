# 本地动态漫流水线（/动态漫）

立绘+镜头推拉+表情差分+配音字幕的动态漫/Galgame 式短片制作（不是真漫剧，真漫剧后续另做；`/漫剧` 只指引到 `/动态漫`）。**默认锁定加动作之前形态（不翻车版）**：无肢体切层、无脸部叠加、无呼吸/眨眼/口型、无动作模板层；动作/Spine 只作可选开关默认关，后续叠加不许动默认。中间有结构化工程层（分镜 +
图层 + 时间轴），哪镜不对改哪镜重渲，不整条重抽。定位与 AI 视频
抽卡的取舍：默认静态立绘+镜头运动，换来的是成片率、
角色一致性和可再编辑；大动作场面靠 AI 视频补镜头，两者可混剪。

脚本已改名 `core/motion_comic.py`（旧 `core/manju.py` 为兼容转发入口，旧 `/manju` 指令别名、旧工程 `kind: manju-project`、旧环境变量 `MANJU_*` 仍可）。

## 用法

- `/动态漫 雨天借伞`（任意主题；无参追问主题）：像唱歌一样现编——按主题关键词选场景/道具/特效、现写台词拆 8 镜（成集名日常/放学小猫/墨镜小哥/校园走预置剧本）；现编保持成集版丰富度、场景按剧情需求切不乱跳：不硬锁一个场景，主题按顺序出现多个地点且之间有转场语义（去/到/回/进/出发/然后/接着/之后/最后，或回家/进教室这类目的地词）才切场景、切镜台词接上（来到X啦/到家啦），如「教室考试去夜市吃蛋糕」教室→街景、「放学去河边钓鱼回家睡觉」街景→河边→卧室；只是地点词凑一起没转场语义（教室里的雨伞）就一个主场景，拿不准不切；卧室收尾占最后 2 镜、目的地段占后半段；道具只留主题相关的（手机只在记录那镜、猫只在主题含猫时），无关道具不轮换凑丰富；雨/雪/花瓣只在室外、切室内换星星/闪光（夜市/学园祭有专属场景不被「夜」字带偏） → 立绘分层摆位 → 表情按台词切 → 镜头推拉 →
  TTS 配音 + 字幕 + 音效/环境音对齐 → ffmpeg 出 mp4（540×960，
  30 秒内），异步渲染好了另发。冷却 60 秒、单渲队列等待满 2 个
  婉拒（指定的人不受限）。
- `/动态漫 工程 雨天借伞`：只导出工程 JSON（分镜表），不渲染。
- `/动态漫 渲染` 带工程 JSON 文件：按工程文件渲染。改台词/镜头/
  图层后带回来即可，哪镜不对改哪镜。
- 四语别名等价：`/動態漫`、`/モーションコミック`、`/motion-comic`（旧 `/manju` 仍可）。`/漫剧`、`/漫劇` 只回指引说明，不渲染。

## 工程层（project.json）

```json
{
  "version": 1, "kind": "motion-comic-project", "title": "…",
  "width": 540, "height": 960, "fps": 24, "motion": false,
  "assets": {"characters": {"ruimiao": {
      "poses": {"front": {"path": "…"}, "side": {"path": "…"},
                "back": {"path": "…"}},
      "expressions": {"happy": {"path": ""}, "angry": {"path": ""}}}},
    "backgrounds": {"scene": {"path": "…"}}},
  "shots": [{
    "background": "classroom",
    "camera": {"from": {"scale": 1.05, "x": 0.42, "y": 0.5},
               "to":   {"scale": 1.22, "x": 0.5,  "y": 0.46}},
    "layers": [{"character": "ruimiao", "pose": "front", "x": 0.5,
                "scale": 0.88, "flip": false, "enter": "slide_left",
                "emotion": "happy"}],
    "dialogue": [{"speaker": "锐喵", "text": "…", "emotion": "happy",
                  "pitch": 1.0}],
    "sfx": [{"name": "ding", "at": 0.1}],
    "ambient": "forest", "min_duration": 2.2
  }]
}
```

- `layers.x/scale` 为相对坐标（scale = 占画布高比例），`enter`
  默认 fade/slide_left/slide_right/none（hop_in/spin_in/drop_in
  属动作层，motion 关时降级 fade）；`flip` 表朝向。
- **默认形态（锁定）**：立绘+镜头推拉+表情差分+配音字幕。
  `motion`（project 或 layer）默认 false：动作模板、idle 呼吸/
  飘动、眨眼口型一律不启用（镜头推拉/粒子/道具浮动/转场/视差/镜头震动属场景层，默认保留不降级），旧工程
  带 `action`/`idle`/`face_anim`/`limb_rig` 字段也忽略。需求叠加
  时显式 `motion: true` 才开动作层，`face_anim`/`limb_rig` 为其
  子开关（同样默认关）；不要改默认。
- 动作层（可选，motion 开时）：`layers.action` 单个动作名，或 `layers.actions`
  时间轴表 `[{"name":"walk","at":0,"dur":3,"from_x":0.18,
  "to_x":0.58},{"name":"wave","at":3.2}]`。模板：walk/run
  （位移+步频起伏+摆动+影子）、wave、nod、shake_head、turn
  （横向压缩翻面）、spin、jump（抛物线+挤压拉伸）、bow、
  bounce、sway、dance、crouch、stretch、recoil、peek、float、
  look_around、tiptoe、clap。motion 开时待机：呼吸缩放、重心微晃、
  头发/裙摆切片飘动（脚钉地）。眨眼/口型（`face_anim` 开时）
  随配音 RMS 波形张合。脸部锚点逐眼/逐嘴标定（`FACE_ANCHORS`，头倾斜两眼
  分开标），眨眼口型画在立绘层上随缩放/飘动/旋转一起动，
  不贴画布（贴画布会错位）；未标定立绘只做身体动作。脸部
  拆分：眼/嘴先抠成图层、底图同区域抹皮肤色空白，再按眨眼/
  口型纵向缩放图层叠回，避免双眼双嘴。
- 肢体分层 rig（`RIGS`）：每张立绘切 arm_l/arm_r/leg_l/leg_r
  多边形图层绕肩/髋枢轴旋转，腿层在裙摆下、臂层在躯干上，
  合成画布留白防摆出轮廓被裁。wave 真摆臂（已举臂绕肩摆、
  垂臂外展上举再摆）、walk 侧面双腿绕髋前后摆+远臂反相摆、
  正面踏步摆臂迈腿，dance/clap/jump/stretch 等模板都驱动
  肢体角度（`limb_angles`）。手在身前（叉腰/捂脸/托腮）的
  立绘只切腿不切臂，免得挖洞。切层时边缘洪泛清没抠净的
  浅灰背景（只清灰底不清白袖）。
- 视差（默认开，场景层）：远景放大微糊慢移、人物/道具按 depth、
  前景地面带快移；`camera.shake` 镜头震动。默认只有镜头推拉。
- 粒子 `effect`：petals/sparkles/hearts/stars/rain/snow/
  leaves/bubbles/confetti/fireflies/speedlines/dust。
- `camera.from/to` 为推拉摇移起止（scale>1 推近，x/y 为裁切窗
  中心相对坐标），smoothstep 插值。
- `dialogue.pitch` 变调分角色；每句配音实测时长决定分镜时长与
  字幕窗，字幕与配音天然对齐。
- `sfx.name` 走 `core/sfx.py` 本地合成（ding/levelup/coin/knock
  等），`ambient` 为环境音垫底（forest/crickets/wind 等）。
- 上限：12 镜、24 句台词、单句 80 字（防刷屏与 CPU 占用）。

## 资产层

- 角色素材只用透明立绘差分/定妆图（`data/motion_comic_assets/`
  下 `expr_*.png` 等）；带虚线/参考线的三视图人设图不作素材，
  也不从中抠图（参考线横穿身体），素材池按文件名与内容双重过滤。
  场景定妆图放 `data/reference/ruimiao-2d-manju.webp` 作开场背景。
- 表情差分：`assets.characters.<id>.expressions.<emotion>.path`
  给了透明差分图路径就整层替换立绘；没给时用表情符号层（汗/怒筋/
  问号/感叹号/心，矢量绘制）表达，
  不假装改了脸。情绪：neutral/happy/angry/surprised/sad/thinking/
  love/shy/proud，按当前台词自动切。
- 背景：classroom/street/sunset/night/plain 程序化生成（无素材
  依赖），scene 用场景定妆图。
- 已知边界：侧面姿势若肤色与背景同色，泛洪抠图会漏进脸部——
  预置剧本用正面（flip 表朝向）+ 背面；有透明立绘 PNG 直接填
  `poses.<pose>.path` 覆盖即可。新人物/新场景先建母版入库，
  复杂动作靠分层 + 可复用关键帧模板攒资产。

## 合成层与依赖

- Pillow 逐帧分层合成（背景 → 立绘 → 道具 → 粒子 → 字幕，
  镜头裁切窗推拉）管道喂 ffmpeg libx264，CPU 串行单渲；
  默认 540×960/24fps。
- 配音走本地 TTS 命令：环境变量 `TTS_CMD`（默认 `tts`，
  `speak --voice <id> --language zh --text-stdin --output <file>`
  接口）+ `TTS_VOICE` 声线 ID（私有配置填，不入仓）。TTS 缺失时
  静音 + 字幕，时长按字数估，成片说明里明说（纯本地诚实降级）。
- 三套模式：智能体可现场写新剧本分镜填进工程 JSON 再渲染；
  半智能体/纯本地用本地现编（主题关键词+台词变体）/预置成集 + 手改工程文件，渲染全本地。

## 直测

```bash
python3 core/motion_comic.py selfcheck
python3 core/motion_comic.py process --arg '雨天借伞'
python3 core/motion_comic.py process --arg '工程 雨天借伞'
python3 core/motion_comic.py process --arg '渲染 /path/to/project.json'
```


## Spine 式骨骼原型 (core/spine_proto.py，可选/实验，默认不启用)

自研骨骼 rig（非 Spine 官方运行时/格式）：分层素材+骨骼层级+
FK 绕枢轴旋转。walk rig（侧面素材）：ponytail/head/arm_far/
leg_far/leg_near/arm_near 绕颈/肩/髋旋转，双腿双臂反相走路、
马尾滞后；wave rig（正面素材）：举臂绕肩挥手；idle 整身呼吸。
`python3 core/spine_proto.py out.mp4` 渲染 9 秒样本（待机/挥手/
走路），`--skeleton` 输出骨骼 JSON。边界：单张立绘切分、无肘/
膝二级关节、切边近看有线、转身需另备侧面素材；素材图不入仓，
放 data/motion_comic_assets/ 本地建库。
