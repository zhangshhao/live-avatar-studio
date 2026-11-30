# Live Avatar Studio

映身 Live Avatar Studio 是一个支持本地 GPU 和 XMAX 云端的实时人物工作室，提供摄像头 / 视频输入、参考人物动作驱动、角色切换、实时预览、录制、快照和 OBS 浏览器源。

本地动作引擎在手部、快速动作和新视角下仍可能出现明显失真；XMAX 云端效果受模型、输入、参考图和网络影响。当前工程尚未完成长时间正式直播验收，截图中的帧率不能代表所有设备或场景。详细边界见 [验收记录](docs/ACCEPTANCE.md)。

## 界面与效果示例

以下两张截图由项目使用者提供，分别展示本地工作室和 XMAX 云端页面。截图是单次使用示例，不是性能或效果保证。

### 本地 GPU 工作室

人物预设、视频输入、生成预览与工作室设置。

![本地 GPU 工作室示例](docs/images/local-studio.png)

### XMAX 云端生成

左侧为输入原画，右侧为云端生成结果。原画与生成画面存在传输和生成延迟，未做逐帧时间对齐。

![XMAX 云端输入与生成结果示例](docs/images/xmax-studio.png)

## 获取项目

~~~powershell
git clone https://github.com/zhangshhao/live-avatar-studio.git
cd live-avatar-studio
~~~

首次使用先按下方“安装与诊断”完成安装和前端构建，再启动对应工作室。

## XMAX 云端

双击 `start-xmax.cmd` 或在顶部点击「XMAX 云端」。在页面保存 XMAX 永久 API Key 后选择输入和角色，默认 Flash、30 秒、15 积分限额。浏览器使用临时密钥，复用项目预览、录制和 OBS 输出。完整配置与测试边界见 [XMAX 接入说明](docs/XMAX.md)。

上方云端截图展示使用者的实际生成示例。代码包含参考图 HTTPS 上传、会话时长与积分限额、停止回收以及无帧 / 连续黑帧保护；额度不是人民币报价，准备与生成期间仍可能计费。长期稳定性和目标直播平台需单独验收。

## 本机直接启动

1. 双击 `start.cmd`，打开 `http://127.0.0.1:8765`。
2. 选择“动作驱动 · 灰衣人物”或“动作驱动 · 卡通素材”。动作模式可使用 256×384 输出、30 FPS 采集；参考人物需自行上传。
3. 选择摄像头，或导入 MP4。导入原始参考录屏会自动选择“下方真人区域”；其他视频可手动选择采集区域。
4. 加载本地引擎，等待“引擎已就绪”，再开始生成。模型首次加载会预热，加载时间与实时延迟分开计算。
5. 切换人物预设即可切换参考角色。同一引擎可以在线切换；不同引擎需要先停止。

模型和缓存不随源码分发，需在安装阶段下载；下载完成后可设置 `STUDIO_LOCAL_FILES_ONLY=true`。本地 GPU 模式的生成过程不调用收费云 API；XMAX 云端模式会使用付费接口。录像按浏览器提示保存在本机；声音由 OBS 单独采集。停止服务运行 `stop.cmd`。

## 三种引擎

| 引擎 | 输入与行为 | 已知边界 |
|---|---|---|
| 人物动作驱动 | TPS TED 动作模型，以固定参考图合成真人动作；每帧运行关键点、运动和图像网络 | 外观较稳定，但手部、遮挡、新视角可能畸变；提示词不参与这个模式 |
| 极速重绘 | SD-Turbo + TAESD，逐帧提示词重绘 | 不锁定参考人物身份，服装和脸可能跳变 |
| 参考人物重绘 | DreamShaper + LCM + IP-Adapter，可选 OpenPose | 本机有效生成速度较慢，身份和细节仍会变化 |

动作模式在 256×384 输出时内部为 256×256；其余输出尺寸内部为 384×384，再缩放输出。512×768 不是原生 512×768 推理。默认关闭实验时序注意力缓存，它不等同于训练过的视频模型。

参考图尽量包含完整的可见身体和双臂，使用正面、无遮挡、与输入人物相近的构图。相对动作模式要求开始时姿态接近参考图；自适应模式不需要手动选择初始动作，但仍有失真。丢失人体时暂时保留上一有效帧；连续 30 次无法生成会停止并清空输出。首次输入未检测到人体时不会开始生成。

## 接 OBS

在 OBS 添加浏览器源，填入以下本机地址：

- 纯生成：`http://127.0.0.1:8765/output?layout=generated`
- 上下对照：`http://127.0.0.1:8765/output?layout=split`

256×384 模式下，纯生成源设为 256×384，上下对照设为 256×768。OBS 可以缩放画布，但放大不会增加生成细节。

本机已用隔离的 OBS portable 配置实际接收并录制浏览器源。项目附带的测试 OBS 不会自动采集桌面、摄像头或麦克风。系统虚拟摄像头驱动和真实直播平台推流尚未验收。使用虚拟摄像头按钮前，需要自行安装官方 OBS 的驱动；该固定 30 FPS 输出会重复最新有效帧，真实生成 FPS 在工作室单独显示。

## 后台原生采集

浏览器后台可能被节流，长期运行可以使用原生采集端：

```powershell
.venv\Scripts\python.exe scripts\capture.py --list-presets
.venv\Scripts\python.exe scripts\capture.py --camera 0 --preset PRESET_ID
.venv\Scripts\python.exe scripts\capture.py --video "D:\path\input.mp4" --preset PRESET_ID --loop
```

每次只允许一个采集端，先停止网页生成。网页仍可监控和查看输出。参考录屏可加 `--crop-reference --offset 90`，普通视频不要加裁剪参数。

## 安装与诊断

要求 Windows 10/11、NVIDIA 驱动、Python 3.12 和 Node.js 22+。运行 `setup.cmd` 会安装隔离环境、构建前端并下载三种引擎模型；动作模型单独恢复可运行 `setup-motion.cmd`。只使用 XMAX 云端且无需下载本地模型时，可运行 `powershell -NoProfile -ExecutionPolicy Bypass -File scripts/setup.ps1`，不传 `-DownloadModels`。Python 依赖目前仍包含本地推理组件。动作模型下载需要代理时，下载脚本支持 `--proxy http://127.0.0.1:PORT`；作者源不可达时可使用 `--mirror`，下载文件仍必须匹配固定 SHA256。

依赖固定在 `uv.lock` 和 `frontend/package-lock.json`。扩散模型提交固定在 `models.lock.json`；动作模型来源、代码提交和校验值记录在 `motion-model.lock.json`。下载失败不会把未校验文件安装为正式权重。

运行 `diagnose.cmd` 检查 CUDA、模型完整性、前端构建及 OBS 可用性。详细运维见 [部署说明](docs/DEPLOYMENT.md)。

## 开发验证

```powershell
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\python.exe -m ruff check backend scripts tests
cd frontend
npm test
npm run build
npm audit --omit=dev
```

真实推理和浏览器验收使用：

```powershell
# 必须先停止其他采集会话
.venv\Scripts\python.exe scripts\verify_motion_guard.py --video "D:\path\reference.mp4"
$env:STUDIO_TEST_SECONDS='180'
node scripts\browser_acceptance.cjs "D:\path\source.mp4"
# 隔离 OBS 已启动、工作室正在生成时运行
.venv\Scripts\python.exe scripts\verify_obs.py --seconds 60
```

浏览器脚本使用已安装的 Microsoft Edge。它统计 canvas 实际呈现的有效生成帧、延迟、停止清屏和角色切换，并保存录像。GPU 单片段对比脚本为 `scripts/evaluate_render.py`，输出包含原始输入和生成结果；回放时间轴不代表推理吞吐。

## 数据、许可和验收边界

默认仅监听本机，单 GPU、单操作者、单发布端。SQLite、参考图、截图在 `data/`；轮转日志在 `logs/`。管理令牌、个人图像和本机配置不应公开。API 具有 Host/Origin 校验、上传限制和可选登录；对外部署方式见部署说明。

代码与模型分别遵守各自许可，见 [第三方说明](THIRD_PARTY_NOTICES.md)。README 两张示例截图按提供者要求随源码公开。个人视频、参考图库、模型权重、密钥与运行数据不随仓库提供；示例截图不附带人物形象或第三方内容的商用授权。

正式使用仍需通过人物细节、快速动作、遮挡、长时稳定、音画同步和目标平台验收。当前手部质量不足，尚不满足用户要求的成品标准。


## 联系方式

联系邮箱：[827939838@qq.com](mailto:827939838@qq.com)

问题反馈与使用交流也可以在本仓库提交 Issue。请勿在 Issue 中粘贴 API Key、工作站口令或其他凭据。
