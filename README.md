# DSH-Glide

<p align="center">
  <b>简体中文</b> · <a href="./README.en.md">English</a>
</p>

**受 Skydive 启发的 [DeepSeek Harness (DSH)](https://github.com/deepseek-ai) AI 桌面协作层：把 Skydive 风格的实时看屏、透明画布标注、平滑虚拟光标、目标窗口黄色贴边高亮与随时可接管的安全代操，原生带入 DeepSeek Harness。**

![DSH-Glide 跨窗口透明标注与虚拟光标实机演示](./docs/assets/demo.gif)

<details>
<summary>逐像素 Alpha 视觉引擎静态预览（虚拟光标、中英自适应悬浮胶囊与 Guardian 浮卡）</summary>

![DSH-Glide 逐像素 Alpha 视觉引擎预览](./docs/assets/visual-preview.png)

</details>

---

## 30 秒上手

1. 打开 **DSH 桌面端 → 设置 → 插件 → 安装插件**，输入：
   ```text
   github:1581691211/dsh-glide
   ```
   *(Web 版 CLI：`dsh plugin --profile web add github:1581691211/dsh-glide`；需 Windows 10/11 + Python 3.10+ + `pip install Pillow`)*
2. 点击对话输入框左侧的 **「Glide 桌面」** 胶囊开启本会话权限（首次开启可一次性选择默认模式，也可随时切换）。
3. 直接发送下面任意一句话即可立即体验：
   - **指导模式（只指给你看，不动鼠标）**：`「帮我观察当前窗口，用透明画布标出提交/保存按钮并写上说明，不要帮我点击」`
   - **协作模式（AI 预演，你点头放行）**：在菜单切到 **两阶段确认** 后说 `「切换到记事本，把这段会议纪要整理后贴进去」`
   - **自动模式（连续执行，双击 Esc 秒停）**：`「帮我切到记事本，先用青色框标出编辑区，再把这段待办清单粘贴进去」`

---

## 三种 AI 桌面协作模式

| 模式 | 用户体验 | 对应机制 |
|---|---|---|
| **指导模式** | AI 在透明画布上框出目标、写出步骤讲解，**绝不碰键鼠**，由你亲自操作 | `glide_annotate`（只读点击穿透覆层） |
| **协作模式** | AI 移动虚拟光标指向目标并弹出 **Guardian 确认卡片**，关键动作由你点头放行 | `guardian: "confirm"` + 300s 会话信任窗口 + 高危独立确认 |
| **自动模式** | AI 连续完成跨窗口任务，黄色发光边框标明当前操作窗口，实体鼠标自动归还，**双击 Esc 随时秒停** | `guardian: "auto"` + UIA 无鼠标优先 + `sessionController.cancel` 联动取消 |

---

## 为什么做 DSH-Glide？（受 Skydive 启发，专为 DSH 原生打造）

> **与 Skydive 的关系**：如果你喜欢 **Skydive** 那种“看得见的透明画布标注 + 平滑虚拟光标预演 + 随时接管”的现代桌面伴随体验，**DSH-Glide** 就是面向 **DeepSeek Harness (DSH)** 的 100% 开源洁净室 MIT 原生实现——零重型 Electron 壳，并进一步融合了 Windows UIA 语义定位、单回合混合 `/batch` 加速、DWM 像素贴边黄色目标框与 Guardian 安全护栏。

传统的 Computer Use 插件大多是“黑盒截图 → 悄悄抢鼠标 → 盲目点击”。**DSH-Glide** 将 Skydive 式的实时桌面伴随交互带入 DeepSeek Harness，同时保持零重型依赖和极速启动：

| 能力 | 传统 MCP 截图/点击 | **DSH-Glide** |
|---|---|---|
| 屏幕感知 | 整屏原图直传 | DPI 感知截屏 + Windows UIA 语义树（`@obsN:eM`）+ Chromium/Electron 自动 100px 标尺网格 |
| “指给你看，不动鼠标” | 不支持 | **全屏透明点击穿透画布**（UIA 像素级精准框注 + **操作中目标窗口黄色发光边框**） |
| 光标可见与安全感 | 毫无征兆抢占光标 | **平滑虚拟光标与点击涟漪** + **实体鼠标自动归还** + **全局双击 Esc 联动秒停** + 可选 **Guardian 两阶段确认** |
| 跨窗口操作速度 | 逐步往返延迟高 | **混合 `POST /batch`**：`activate` + `observeAfter` 同回合返回截图与 UIA `@obsN:eM`，支持标注与代操混排一次完成 |
| 中英双语原生体验 | 纯英文硬编码 | DSH 侧边面板、桌面 **TaskPill 悬浮胶囊**与 **Guardian 确认卡片**均按 DSH / Windows 系统语言自动切换中文或英文 |
| 急停与防卡键 | 异常中断易卡键 | **`InputGuard` 按下/抬起成对追踪** + 置顶 **TaskPill 急停** + 恢复机制 |
| 桌面端开销 | 重型 Electron 壳 | 轻量原生 **Python 3 + Win32 Layered Window**（零运行时 npm 依赖） |
| DSH 集成体验 | 手动配置外部服务 | 原生 **Cordis Bundle** + 输入框左侧胶囊开关与语音麦克风（`conversation.input.left`） |

---

## 系统架构

```mermaid
flowchart LR
    DSH["DeepSeek Harness (Cordis 宿主)"]
    UI["输入框胶囊与悬浮面板 (lib/client.js)"]
    Plugin["DSH-Glide 插件 (lib/index.js + lib/dsl.js)"]
    Bridge["伴随进程桥接 (Bearer Token HTTP)"]
    Comp["Windows 桌面覆层伴随进程 (Python 3 + Win32)"]
    Canvas["全屏透明点击穿透画布 & 虚拟光标"]
    Guard["Guardian 两阶段确认 & TaskPill 急停"]
    Input["Win32 SendInput + InputGuard"]

    UI <-->|/dsh-glide/state,toggle,stop,resume| Plugin
    DSH <-->|glide_observe / annotate / control / session| Plugin
    Plugin <--> Bridge
    Bridge <-->|127.0.0.1 + 32字节随机 Token| Comp
    Comp --> Canvas
    Comp --> Guard
    Guard -->|用户放行| Input
```

---

## 注册到 DSH 的原生工具

在 DSH 输入框左侧点击 **Glide 桌面** 胶囊开启本会话权限后，模型即可调用 4 个精简工具：

1. **`glide_observe`**：DPI 感知全屏/前台窗口截屏（默认 `jpeg` 质量 `82`、最长边 `1280`）+ 零依赖 **Windows UIA COM MTA 语义扫描**（默认 `uia: true`）。当 Chromium/Electron 窗口暴露的 UIA 控件 `<= 6` 个时自动叠加 100px 标尺网格（`grid: "auto"`），并支持 `includeWindows: true` 返回当前可见桌面窗口列表。输出 `observation_id`、`window` 身份、`frame`（`scale_x`/`scale_y`）及交互元素清单（`@obsN:eM`，自动屏蔽密码明文）。
2. **`glide_annotate`**：在透明点击穿透覆层上画像素级精准高亮框与标注文字。原生支持 UIA 语义元素引用（`box @obsN:eM #22d3ee`、`text @obsN:eM #22d3ee: 标签` —— 自动按精确 `rect_px` 严丝合缝贴齐，并在框上方/下方自动避让防截断），同时兼容物理像素坐标（`text X,Y` 左上角 `nw` 锚点）、移动虚拟光标或清空画布（不触发任何真实鼠标/键盘输入）。
3. **`glide_control`**：单写者本地 `POST /batch` 流水线（带 `command_id` 幂等与 `generation` 防漂移）。支持跨窗口 `activate`、UTF-16 剪贴板原子直贴 `paste`、UIA 语义指令（`invoke @obsN:eM`、`focus`、`set_value field="..." value="..."`，无 pattern 时自动安全回退坐标点击）、标注混排与坐标 DSL。默认采用免打扰 `guardian: "auto"` 模式（带 120ms 虚拟光标滑行与青色点击涟漪，随时可通过全局双击 `Esc` 或顶部胶囊 **急停** 立即中止并取消当前回合，也支持 `--takeover` 开启晃动鼠标暂停）；也可随时切换为 `guardian: "confirm"` 两阶段本地确认。传入 `observeAfter: true` 可同回合带回稳定结果截图与 UIA 元素清单。
4. **`glide_session`**：查询伴随服务健康状态与最近审计时间线（`state`）、运行环境自检（`doctor`）或触发全局急停（`stop`）；开启与恢复请在 DSH 前端胶囊菜单中操作。

---

## 紧凑 Glide DSL 语法

告别冗长的嵌套 JSON，模型可用极简可读指令控制画布与桌面：

```text
activate title="Antigravity"
box 420,260,320,64 #00d4ff
text 420,232 #00d4ff: 目标提交按钮
move 580,292 fast
click left 580,292
paste "支持多行与中文的长文本\n通过剪贴板 50ms 原子直贴！"
hotkey CTRL+ENTER
scroll -360
clear
```

---

## 安全与威胁模型

- **按会话默认关闭**：需用户在 DSH 输入框胶囊中显式开启，模型才可调用桌面控制工具。
- **首次开启二选一（永久记住，后续零打扰）**：
  - 首次点击 **Glide 桌面** 开启时，弹窗让你一次性选择默认执行模式（**丝滑免确认 `auto`** 或 **两阶段确认 `confirm`**），选择会持久化至 `~/.dsh/dsh-glide-prefs.json`（后续随时可在右侧菜单或 `cordis.patch.yml` 切换）。
- **丝滑免确认模式（`guardian: "auto"`）**：
  - 整批动作零弹窗连续执行，配合 120ms 虚拟光标滑行、青色点击涟漪与顶部 `TaskPill` 实时状态指示（中文系统/界面自动显示「执行中 / 急停 / 已急停 · 双击 Esc」，也可通过 `GLIDE_LANG=zh|en` 手动覆盖）。
  - **不抢鼠标 + 全局双击 `Esc` 联动秒停**：原生控件优先走无鼠标 Windows UIA；坐标点击后会短等约 25ms 让目标应用处理完消息，且仅在用户未挪动鼠标时自动归还实体指针。需要叫停时**全局双击 `Esc`**（`WH_KEYBOARD_LL`）或点击顶部 `TaskPill` **急停** 立即撤销伴随执行权、拦截所有后续伴随接口，并**通过 DSH 官方 `sessionController.cancel` 直接取消当前 Agent 回合**，同时隐藏虚拟光标与黄色边框并释放所有按键（也支持 `--takeover` 开启晃动鼠标自动暂停）。
  - **目标窗口绑定、坐标越界拦截与服务端超时预算**：每个 `/batch` 初始绑定至最近观察的目标窗口身份（`HWND + PID + 创建时间`，仅在显式 `activate` 时切换绑定）；若观察到执行间前台窗口漂移，或点击坐标落在目标窗口边界之外，均立即中止并报 `stale_target`。同时 `deadline_ms` 超时预算全程穿透至 Guardian 确认期与执行前校验，超期即撤权，绝不出现“超时后仍补打一枪”。
- **两阶段确认模式（`guardian: "confirm"`）**：
  - 虚拟光标滑至目标旁弹出 `确认 / 取消`（英文界面为 `Confirm / Cancel`）浮卡，底层通过 `GetCurrentInputMessageSource` 仅接受真实硬件点击，拒绝脚本伪造放行；
  - **会话信任窗口（`guardianTrustSeconds`，默认 `300` 秒）**：确认一次后窗口内低风险动作免重复弹窗，高危快捷键或高危 UIA 名称仍独立确认。
- **防卡键与密码脱敏**：`InputGuard` 追踪全部按下状态并在急停、TaskPill **急停** 或跨会话交接时逆序释放；UIA 树扫描自动屏蔽密码框明文。
- **抗 DNS 重绑定回环通信**：伴随进程仅监听 `127.0.0.1` 随机空闲端口，所有 `POST` 接口与 `GET /state` 均要求 32 字节随机 Bearer Token 恒定时间鉴权，限制 64 KiB 请求体上限，**强制校验 `Host` 并拒绝任何浏览器 `Origin` 请求头**，返回 `Cache-Control: no-store` / `X-Content-Type-Options: nosniff`。
- **隐私与数据流说明**：截屏与 Windows UIA 元素树仅发送给**你在 DSH 中自行配置的模型服务商**（无任何 DSH-Glide 第三方服务器）。开启可选实验性云端语音时，音频仅发送至你配置的 `GLIDE_STT_URL`。
- **已知限制**：
  - **系统要求**：仅支持 Windows 10（推荐 2004 及以上以支持 `WDA_EXCLUDEFROMCAPTURE` 截屏零污染）与 Windows 11。
  - **权限边界（UIPI / UAC）**：普通权限下 Windows 会拦截对管理员提权窗口与 UAC 安全桌面的 `SendInput`。
  - **悬停菜单与剪贴板**：坐标点击后自动归还鼠标可能导致依赖悬停的下拉子菜单收起；`paste` 会替换当前文本剪贴板内容（`CF_UNICODETEXT`）。
  - **语音输入**：当前标注为 **实验性（Experimental）**，需首次下载本地 `faster-whisper` 模型或配置 `GLIDE_STT_URL`。

---

## 快速上手

### 1. 运行环境自检（Doctor）与体验覆层 Demo

一键检查 Python（自动识别 Windows Store 占位程序）、`Pillow`、`tkinter`、DPI 感知与 UIA 状态（也可在 DSH 右侧菜单点击 **「环境自检」** 或调用 `glide_session({ action: "doctor" })`）：

```powershell
npm run doctor
# 或：python -m companion.doctor
```

立即在桌面体验安全 Dry-Run 覆层 Demo（不产生真实点击），或一键录制 README 演示动图：

```powershell
python scripts/demo_overlay.py
# 录制轻量 GIF 演示（默认安全展示模式；加 --mode live --duration 15 可录制你的真实操作）：
python scripts/record_demo_gif.py
```

### 2. 安装到 DeepSeek Harness

- **DSH Desktop（桌面客户端，推荐从 GitHub 安装）**：打开 **设置 → 插件 → 安装插件**，输入：
  - `github:1581691211/dsh-glide`
- **DSH Desktop（本地源码开发挂载）**：
  - `link:/path/to/dsh-glide` *（通过本地目录直接挂载源码，修改代码实时生效不产生副本）*
  *（注：`desktop` profile 由 Electron 桌面端独占管理，CLI 不允许直接操作 `--profile desktop`。）*
- **DSH Web 模式（CLI）**：

```powershell
dsh plugin --profile web add github:1581691211/dsh-glide
```

重载 DSH 后，点击对话输入框左侧的 **Glide 桌面** 胶囊即可开关及切换 Guardian 模式。

### 3. 运行自动化测试

```powershell
# Python 伴随服务单元测试与无头 HTTP 集成测试
python -m unittest discover -s tests -v

# Node.js DSL、Cordis 插件与真实伴随进程端到端测试
node --test tests/dsl.test.mjs tests/plugin.test.mjs
```

---

## 实时流式语音 & 桌面悬浮字幕（纯字幕静默回复）

点击 DSH 对话输入框左侧 **「Glide 桌面」** 旁的 **麦克风图标** 即可体验 Skydive 风格的**实时字幕交互**（默认开启 **桌面实时字幕**，AI 仅在桌面悬浮条实时出字、不发声打扰）：
- **AI 回复桌面实时字幕（零额外 Key，兼容 DSH 全模型）**：通过 DSH 官方 `agent/assistant-stream` 事件流，将 DeepSeek 等任意模型的流式回复实时投影到屏幕底部半透明点击穿透字幕条（`CaptionBar`，支持 `WDA_EXCLUDEFROMCAPTURE` 截屏零污染），切到记事本/浏览器也能边看回答边协作，回复结束后自动淡出。
- **三引擎实时流式语音转写（边说边出字幕）**：
  - **本地离线实时流式（默认）**：基于 Win32 `winmm.dll` 16 kHz 录音 + `faster-whisper` 滑动窗口 + 能量 VAD，说话过程中每 ~0.85s 在桌面字幕条与输入框实时更新识别文字（可通过 `GLIDE_WHISPER_MODEL` 指定模型，国内可配 `HF_ENDPOINT` 镜像）。
  - **阿里云百炼实时流式（国内极速）**：设置 `DASHSCOPE_API_KEY`（可选 `GLIDE_DASHSCOPE_MODEL=paraformer-realtime-v2`）自动启用 WebSocket 毫秒级流式转写。
  - **Gemini Live 纯字幕伴随模式（静默回答）**：设置 `GLIDE_GEMINI_LIVE_KEY`（或 `GLIDE_VOICE_ENGINE=gemini-live` + `GEMINI_API_KEY`）自动接入 Gemini Live `BidiGenerateContent` WebSocket，强制 `responseModalities: ["TEXT"]`（**只出实时文字字幕，AI 不开口播报**），同时在桌面字幕条实时流式显示你说的话和 AI 的回答。
  - **OpenAI 兼容 HTTP 回退**：也继续兼容 `GLIDE_STT_URL` + `GLIDE_STT_API_KEY`。
- **无缝回填与带屏直发 / 插话**：支持 DSH 原生 `inputActions.insertText()` 光标插入、**语音带屏直发**与 **Steer 插话模式**（1.5s 幂等防重）。

## 环境要求

- **系统**：Windows 10 / 11
- **Node.js**：`>= 22`（零运行时 npm 依赖）
- **Python**：`>= 3.10`（需自带 `tkinter` 与 `Pillow`）

## 路线图

- [x] **Phase 1**：Win32 全屏透明点击穿透覆层、虚拟光标、TaskPill 悬浮胶囊、Guardian 两阶段确认与信任窗口、`InputGuard` `SendInput`、DSH Cordis 插件与前端胶囊插槽
- [x] **Phase 2**：Skydive 级逐像素 Alpha 视觉引擎（极简协作光标、中英自适应磨砂玻璃胶囊与 Guardian 浮卡）+ Win32 原生录音与可插拔离线/云端语音转写回填
- [x] **Phase 3（v0.3.0–v0.3.1 极速与权限内核）**：常驻 Win32 GDI 复帧截屏 + `DisplayFrameFence`、单次 `/batch` 流水线、单写者 `ActionScheduler` + `generation`/`command_id` 幂等、全局双击 `Esc` 急停、物理鼠标接管暂停与本地输入源校验
- [x] **Phase 4A（v0.4.0–v0.4.6 语义定位、安全加固与双语打磨）**：`WindowIdentity`、64 MiB `FrameStore`、零依赖 `ctypes` COM MTA `UIAWorker`、语义 DSL、黄色目标窗口边框、观察-执行窗口绑定与坐标越界拦截、Guardian 截止时间撤权与全链路中英双语自适应
- [ ] **Phase 4B（v0.5.0）**：条件化 Batch（`wait_for`/`assert`）、WGC 窗口级隐私捕获与本地 OCR
- [ ] **Phase 5（v0.6.0）**：可复用桌面工作流（将成功验证的多步协作流程保存为可回放动作模板）

## 开源协议

[MIT](./LICENSE)
