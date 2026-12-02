# Genshin Impact FPS Unlocker (Android)
 - This tool unlocks the 60 FPS limit of Genshin Impact on Android, without root
 - It patches Unity's `Application.targetFrameRate` setter inside `libyuanshen.so`: any request of 60 FPS or more becomes 120 (or the value of `--fps`)
 - Lower requests, such as the 30 FPS title screen, loading screens and cutscenes, are left alone
 - The full split-APK set is then re-signed with **your own** key
 - Nothing is tied to one game version. Each build finds the setter again from scratch:
   1. It finds the engine function that reports the `target_frame_rate` telemetry value
   2. It reads the frame-rate global from that function
   3. It finds the one-line setter that writes the global
   4. It finds a zero-filled gap between sections to hold a 6-instruction stub
 - If any step finds anything other than exactly one match, the patcher stops without writing anything. In total it changes 26 bytes
 - Should work for future updates: build the new version with the same key and it installs over the old one, keeping your data
 - This repo contains no game files
 > Modifying the game client may break HoYoverse's terms of service. Use at your own risk.

 ## Tested
 - POCO F8 Pro (SM8750), HyperOS 3, Android 17, Genshin 7.2.0
 - Measured from SurfaceFlinger frame statistics:

| Scene | Result |
| --- | --- |
| Title screen | 30 FPS (the game asks for 30 there, so the patch leaves it) |
| Open world, display limited to 60 Hz | about 44 FPS |
| Open world, display at 120 Hz | **about 97 FPS average**. About three-quarters of frames are at 8 ms; the rest are performance-limited at 16 ms. |

 ## Compiling
 - Nothing to compile. It is a single Python script
 - Python 3.10 or newer (standard library only)
 - Java 17 or newer (the one bundled with Android Studio, `jbr`, works)
 - Android SDK build-tools 35 or newer (`zipalign -P` and `apksigner`)
 - `adb`, with USB debugging on. On Xiaomi phones also turn on **Install via USB** in Developer options

 ## Usage
 ### First install
 - **Get the official APKs.** Pull them from a phone that has the official game installed:
   ```bash
   adb shell pm path com.miHoYo.GenshinImpact
   ```
   Then run `adb pull <path>` into an empty folder for every line it prints. You need `base.apk` plus all the `split_*.apk` files. An `.apkm`, `.xapk` or `.apks` bundle from a mirror also works
 - **Build:**
   ```bash
   python genshin_fps_patcher.py build --apks official --out out --build-tools <sdk>/build-tools/36.0.0 --keystore my-genshin.p12 --ks-pass file:my-genshin.password
   ```
 - The key is created if it doesn't exist. **Back it up.** Every future update must be signed with the same key
 - Input APKs must carry the official signing certificate. This blocks tampered downloads
 - The analysis takes about a minute, because `libyuanshen.so` is 360 MB
 - **Swap the apps:**
   ```bash
   python genshin_fps_patcher.py swap --out out
   ```
   This command:
   1. Copies the 35 GB of downloaded game data to `/sdcard` and checks the copy
   2. Uninstalls the official app
   3. Installs the patched build. Unlock the phone and tap **Install** on the "Install via USB" prompt
   4. Copies the data back and makes it readable by the game
 - You'll need to log in again afterwards. Once the game works, delete the backup it tells you about
 - **In-game:** go to Settings → Graphics and set FPS to **60**. The patch runs it at 120

 ### Game updates
 - Google Play can't update the patched app, because it's signed with a different key. Each new version goes through the patcher instead
 - **One command:** `update.py` does the whole update. On Windows you can double-click `Update.cmd` instead
   ```bash
   python update.py
   ```
 - One-time setup: copy `update-config.example.json` to `update-config.json` and fill in:
   - the paths to `adb`, `java` and the build-tools folder
   - the keystore and password file you used for the first install
   - optionally, your phone's ADB `serial`
 - It checks that the installed game is signed with your saved key and reads its version
 - It downloads the latest official bundle (XAPK from APKPure). Every APK inside must carry the official Genshin certificate, so the download host doesn't have to be trusted
 - It refuses a bundle that is older than or the same as the installed version
 - It patches and re-signs with your key. A build of the same bundle prepared earlier is reused
 - It installs over the game with `adb install-multiple -r`. On Xiaomi phones, tap **Install** on the USB prompt
 - It checks that the app ID and first-install time are unchanged, so your data was kept, then opens the game so it can download the new content
 - Options:
   - `--source FILE` uses an official `.xapk`/`.apkm`/`.apks` bundle, APK or folder you downloaded yourself. You can also drag the file onto `Update.cmd`
   - `--check` only checks the phone, the installed version and the key
   - `--prepare-only` builds and verifies without touching the phone
   - `--download-only` only downloads the latest bundle
   - `--no-launch` leaves the game closed afterwards
 >`update.py` never uninstalls or clears the game. If anything fails, the old version stays installed.
 - **By hand:** get the new version's official APKs, either pulled from another device or downloaded from a mirror. The signer check rejects anything that isn't the official certificate
 - Build with the **same** keystore:
   ```bash
   python genshin_fps_patcher.py build --apks genshin-7.3 --out out --build-tools ... --keystore my-genshin.p12 --ks-pass file:my-genshin.password
   ```
 - Install over the old version. It updates in place and keeps your data and login:
   ```bash
   python genshin_fps_patcher.py install --out out
   ```
 >If `build` stops with an error such as `Expected exactly one targetFrameRate setter`, the game's engine code changed and the search needs re-analysis. Nothing is written in that case.

 ### 120 Hz on HyperOS
 - HyperOS can hold the display at 60 Hz for games. If you get around 40–60 FPS with most frames at 16/33 ms, the screen is the limit, not the patch
 - Allow 120 Hz with:
   ```bash
   adb shell settings put secure miui_refresh_rate 120
   ```
 - To undo it, put the value back to what `adb shell settings get secure miui_refresh_rate` printed before you changed it (usually `60`)

 ### Check the frame rate
 - Start collecting:
   ```bash
   adb shell dumpsys SurfaceFlinger --timestats -clear -enable
   ```
 - Play for 20 seconds, then dump:
   ```bash
   adb shell dumpsys SurfaceFlinger --timestats -dump
   ```
 - Find the `SurfaceView[com.miHoYo.GenshinImpact/...]` layer. 120 FPS shows as `totalFrames` of about 120 × seconds, with most `present2present` intervals at `8ms`
 - When you're done, turn collection off:
   ```bash
   adb shell dumpsys SurfaceFlinger --timestats -disable
   ```

 ### Self-check
 - `python test_genshin_fps_patcher.py` patches a synthetic ELF laid out like the real library. It runs the injected stub for edge-case requests and confirms the patcher refuses inputs that have no setter, two setters, no code cave, or are already patched
 - `python genshin_fps_patcher.py lib libyuanshen.so out.so` patches a bare library. On 7.2.0 it finds the global at `0x156732d8`, the setter at `0x4a804a0` and the cave at `0x43b04c4`, and produces SHA-256 `7e25b182…a199`

 ## Notes
 - **`INSTALL_FAILED_USER_RESTRICTED`:** Xiaomi's "Install via USB" prompt was dismissed or timed out. Turn on Install via USB in Developer options, keep the phone unlocked, and tap Install when the prompt appears
 - **`INSTALL_FAILED_UPDATE_INCOMPATIBLE`:** the installed app is signed with a different key. Use `swap` the first time. After that, always build with the same keystore
 - **Flashing or endless loading after copying data by hand:** files copied with `adb` are owned by `shell`, and the game can't open them. `swap` and `install` fix this automatically. To fix it by hand:
   ```bash
   adb shell "find /sdcard/Android/data/com.miHoYo.GenshinImpact/files -user shell -exec chmod a+rwX {} +"
   ```
 - Any artifacts from unlocking FPS (e.g. stuttering, or frames at 16 ms in heavy scenes) come from device performance and are **NOT** a bug of the patcher

# 原神安卓版解锁FPS限制

 - 无需root，修改 `libyuanshen.so` 中 Unity 的 `Application.targetFrameRate` 设置函数：60 FPS 及以上的请求改为 120（或 `--fps` 指定的值）
 - 低于 60 的请求（标题画面、加载画面、过场动画的 30 FPS）保持不变
 - 用**你自己的**密钥重新签名整套分包 APK
 - 每次构建都会重新定位：`target_frame_rate` 统计函数 → 帧率全局变量 → 唯一的设置函数 → 节区之间的空白区域（存放 6 条指令）
 - 任何一步找到的结果不是恰好一个时，不会写入任何内容。共修改 26 字节
 - 理论上支持后续版本：用同一个密钥构建新版本即可覆盖安装，保留游戏数据
 - 本仓库不包含任何游戏文件
 > 修改游戏客户端可能违反米哈游的服务条款，风险自负。

## 编译
 - 无需编译，只有一个 Python 脚本
 - 需要 Python 3.10+、Java 17+、Android SDK build-tools 35+（`zipalign -P` 和 `apksigner`）、`adb`
 - 小米手机还需在开发者选项中开启 **USB安装**

## 食用指南
 - 从装有官方游戏的手机上 `adb pull` 出 `base.apk` 和全部 `split_*.apk`，或使用镜像站的 `.apkm`/`.xapk`/`.apks` 安装包
 - 构建：`python genshin_fps_patcher.py build --apks official --out out --build-tools <sdk>/build-tools/36.0.0 --keystore my-genshin.p12 --ks-pass file:my-genshin.password`
 - 密钥不存在时会自动生成，**务必备份**，以后的更新必须用同一个密钥
 - 首次安装：`python genshin_fps_patcher.py swap --out out`（备份约 35 GB 游戏数据 → 卸载官方版 → 安装修改版 → 恢复数据并修复权限）。弹出"USB安装"提示时请在手机上点击安装
 - 之后需要重新登录。确认游戏正常后删除备份
 - 游戏内：设置 → 图像 → 帧率设为 **60**，实际运行为 120
 - 游戏更新（一条命令）：把 `update-config.example.json` 复制为 `update-config.json` 并填好路径和密钥，之后连接手机执行 `python update.py`（Windows 可双击 `Update.cmd`）。脚本会下载最新官方安装包、校验官方签名、拒绝降级、打补丁、用你的密钥签名并覆盖安装，保留数据和登录。已下载的安装包可用 `--source 文件` 或拖到 `Update.cmd` 上
 - 手动更新：获取新版官方 APK，用**同一个**密钥执行 `build`，再执行 `python genshin_fps_patcher.py install --out out`
 >HyperOS 可能把游戏的屏幕刷新率锁在 60 Hz，可用 `adb shell settings put secure miui_refresh_rate 120` 解除。
