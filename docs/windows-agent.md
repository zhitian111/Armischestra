# Windows agent 交接提示词

请接手当前目录的 Armischestra 机械臂纸片剧场，协助我从 Windows 完成离线验收、手机视觉标定、MG400 实机预检和演出。我会负责摆台、手机取景、用 DobotStudio 手操测量 Z，并在设备旁配合。请直接做当前条件允许的工作，缺少现场读数时告诉我具体去哪里读。在我明确确认现场可以运动前，只执行离线或相机侧操作。缺少实测映射时，带 --lens 的 --preflight-only 也会让实机移动。

## 项目状态

本机新增[演出控制台](console.md)，从编辑器或根目录的「启动控制台.cmd」进入。前端实机配置保存到 `lab.local/console.local.json`，独立于旧版 CLI 文件。返场时先核对生效的配置。

当前优先验收单层分散摆放。已有现场原图、三段角点记录和镜头档案保存在本机 `lab.local/archive/`。先按[实拍离线回放和返场清单](acceptance.md)复跑。不要把回放中的单位映射、示例坐标或旧估计角点写入实机配置。

编辑器默认载入 [《修雷德的最后一串团子》原棋盘重排稿](schrade-lab.md)，工程路径为 examples/schrade-lab.armischestra.json。380 × 296 mm 棋盘、12 张纸卡，含自动归位的模拟时长约 3 分 58 秒。前端编辑和打印用本地 Python 服务，演出执行读取工程 JSON。请先读 README.md 和 docs/dobot.md。上次旧稿实演在第七合中断，未完成归位，停止时 DO9 吸气仍开、DO10 吹气已关。下次开机以现场状态为准，重新检查空载和气阀状态。新版已调整五个开场点，不能照旧坐标续演。

## 先完成离线验收

在项目根目录用 PowerShell 工作。使用带 Tk 的 64 位 Python 3.10 或以上版本。下面以 3.12 为例，可按本机可用版本选择。虚拟环境只需创建一次，直接调用其 Python 就无需修改 PowerShell 执行策略。

```powershell
py -3.12 -m venv .venv
$python = ".\.venv\Scripts\python.exe"
& $python -m pip install numpy "opencv-contrib-python-headless>=4.7,<5"
& $python -c "import tkinter, numpy, cv2; print(cv2.__version__, cv2.aruco.ArucoDetector)"
& $python -m unittest discover -s tests -v
& $python -m armischestra rehearse --project examples/schrade-lab.armischestra.json --replay "$env:TEMP\armischestra-rehearsal.html"
& $python -m armischestra editor --port 8765
```

服务在 http://127.0.0.1:8765/ 。把它留在独立终端。若已装近期 Node.js，可用 node --test tests/test_health.mjs tests/test_print.mjs 运行前端逻辑测试。使用原棋盘时，从「摆位与标定」分别打印摆位叠层和标定码，按 100% 核对校尺。

## 再接手机和机械臂

如果现场已有棋盘且手测发现死区，先按下节记录可达范围并重排剧本，再用新版剧本做相机标定和实机预检。

1. 在新 PowerShell 终端重新设置下面的变量。若我提供了新版导出剧本，把 $show 改为那份文件。保留已有本地配置。
   
   ```powershell
   $python = ".\.venv\Scripts\python.exe"
   $show = "examples/schrade-lab.armischestra.json"
   if (!(Test-Path dobot.local.json)) { Copy-Item examples/dobot.template.json dobot.local.json }
   if (!(Test-Path hardware.auto.local.json)) { Copy-Item examples/hardware.auto.template.json hardware.auto.local.json }
   ```

2. 手机通过局域网提供 RTSP/HTTP 视频流。将实际地址和画面分辨率填入 dobot.local.json。45、46、47、48 依次是左下、右下、右上、左上外侧的棋盘码，49 在吸盘轴线上方。首次建立镜头档案时按程序提示从不同角度取景。用 scan 检查手机抖动时吸点和角度能否稳定读出。这两条命令均不连接机械臂。保持棋盘与底座相对固定，改变镜头、焦距、分辨率、方向或裁剪后重建档案。

   ```powershell
   & $python -m armischestra lens --project $show --output lens.local.json --device dobot.local.json
   & $python -m armischestra scan --project $show --lens lens.local.json --device dobot.local.json
   ```

3. 厂商 SDK 使用以下固定提交，另存到项目旁边。下载 Git SDK 和安装依赖需要联网。DobotStudio 客户端需使用现场设备对应的厂家版本。核对 MG400 控制器版本、TCP/IP 控制模式、用户及工具坐标系、气阀接线与极性，确认电脑可达控制器的 29999、30003 端口。

   ```powershell
   $sdk = "..\TCP-IP-4Axis-Python"
   if (!(Test-Path $sdk)) { git clone https://github.com/Dobot-Arm/TCP-IP-4Axis-Python.git $sdk }
   git -C $sdk checkout b5f95647cfc44a60f92babf5a464d38dd1e4f72c
   ```

4. 由我手操测量高低 Z，测量低位时 49 号码面距棋盘码面的高度，确认吸放等待时间和沿用户坐标 +X、+Y 的空旷采样边长。填写 hardware.auto.local.json。按现场约定，单张厚度 arm.stack_card_thickness_mm 暂估 0.5 mm。新版团子使用吸移。高位平移速度可用 transit_speed_l_percent 单独设置。

5. 在现场确认可运动后，让吸盘空载停在指定高位。把纸卡正面朝上分开放到已测可达区域，保留一块周转空位。以下命令预检摆位和剧本路线。配置中缺少实测 arm.pairs 时，预检会先实走高位采样方形建立 XY 映射。现场仍需检查气管、支架和道具间隙。预检通过后，可将 --preflight-only 换成 --initialize-only，只摆纸卡并复核。移除这两个参数会在复核通过后接着按固定坐标演出。每个新 PowerShell 会话都需要重设 $python、$show 和 $sdk。

   ```powershell
   & $python -m armischestra perform $show --device dobot.local.json --calibration hardware.auto.local.json --lens lens.local.json --sdk-dir $sdk --preflight-only
   ```

交付时请说明实际完成到了哪一步，分别记录模拟结果、相机实测与实机结果。把现场配置保存在本机的 *.local.json 中。

## 在现有棋盘上测绘和重排

按实物摆好棋盘和机械臂，以棋盘左下角为原点，X 向右、Y 向上。默认工程为 380 × 296 mm，每格 20 mm。先导出空白测绘图作为现场记录底图。图中的数字是开场吸取点对应的纸卡标记 ID。

```powershell
$python = ".\.venv\Scripts\python.exe"
$show = "examples/schrade-lab.armischestra.json"
& $python -m armischestra reach --project $show --map "$env:TEMP\armischestra-survey.svg"
if (!(Test-Path reach.local.json)) { Copy-Item examples/reach.template.json reach.local.json }
```

在俯拍照片或测绘图上标出底座方向和高、低位的可达区域及死区。可在 JSON 中用多个矩形顺着格线或实测边界记录，矩形格式为 `[[左下 X, 左下 Y], [右上 X, 右上 Y]]`，单位为毫米。矩形内整片都已验证的范围才填入 `reachable`，死区填入 `blocked`。边界不清楚时保留一条未确认带。仅测到单个点时先保留点位记录，补测后再圈区域。两层分别填写，空白代表未确认，重叠处按死区处理。

```powershell
& $python -m armischestra reach --project $show --survey reach.local.json --map "$env:TEMP\armischestra-survey.svg"
```

按报告移动开场卡片、候场区、血槽和弃血位置，再修改各步终点、途经点与备用停靠点。报告覆盖连续走位的高位空程、搬运路线、吸放高度端点及低位推移接触路径。每次导出后用同一份测绘表重查。开场实际 TCP 到首个点的路线、遮挡后的动态避让、两档之间的整段升降及实体碰撞仍由现场预检确认。

在编辑器「打印素材 → 摆位叠层（用于现有棋盘）」生成带吸取点、候场区和血槽的等比例标线。可用透明介质叠在原棋盘上，也可从普通纸剪下局部区域后按标注的 XY 贴放。用 100% 实际尺寸打印并核对 50 mm 校尺。若旧棋盘已经印有候场区或血槽，局部使用不透明贴片遮住作废的标线。
