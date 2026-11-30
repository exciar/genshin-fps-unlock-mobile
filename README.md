# genshin-fps-unlock-mobile

Genshin Impact for Android caps the frame rate at 60 FPS. This rootless patcher changes Unity's `Application.targetFrameRate` setter inside `libyuanshen.so`. Any request of 60 FPS or more becomes 120 (or the value of `--fps`). Lower requests, such as the 30 FPS title screen, loading screens and cutscenes, are left alone. It then re-signs the full split-APK set with your own key.

Nothing is tied to one game version. Each build finds the setter again from scratch:

1. It finds the engine function that reports the `target_frame_rate` telemetry value.
2. It reads the frame-rate global from that function.
3. It finds the one-line setter that writes the global.
4. It finds a zero-filled gap between sections to hold a 6-instruction stub.

If any step finds anything other than exactly one match, the patcher stops without writing anything. In total it changes 26 bytes.

**Tested on:** POCO F8 Pro (SM8750), HyperOS 3, Android 17, Genshin 7.2.0.

| Scene | Result |
| --- | --- |
| Title screen | 30 FPS (the game asks for 30 there, so the patch leaves it) |
| Open world, display limited to 60 Hz | about 44 FPS |
| Open world, display at 120 Hz | **about 97 FPS average**. About three-quarters of frames are at 8 ms; the rest are performance-limited at 16 ms. |

Results were measured from SurfaceFlinger frame statistics.

> Modifying the game client may break HoYoverse's terms of service. Use at your own risk. This repo contains no game files.

## Requirements

- Python 3.10 or newer (standard library only)
- Java 17 or newer (the one bundled with Android Studio, `jbr`, works)
- Android SDK build-tools 35 or newer (`zipalign -P` and `apksigner`)
- `adb`, with USB debugging on. On Xiaomi phones also turn on **Install via USB** in Developer options.

## First install

1. **Get the official APKs.** Pull them from a phone that has the official game installed:
   ```bash
   adb shell pm path com.miHoYo.GenshinImpact
   ```
   Then run `adb pull <path>` into an empty folder for every line it prints. You need `base.apk` plus all the `split_*.apk` files. An `.apkm`, `.xapk` or `.apks` bundle from a mirror also works.

2. **Build:**
   ```bash
   python genshin_fps_patcher.py build --apks official --out out --build-tools <sdk>/build-tools/36.0.0 --keystore my-genshin.p12 --ks-pass file:my-genshin.password
   ```
   - The key is created if it doesn't exist. **Back it up.** Every future update must be signed with the same key.
   - Input APKs must carry the official signing certificate. This blocks tampered downloads.
   - The analysis takes about a minute, because `libyuanshen.so` is 360 MB.

3. **Swap the apps:**
   ```bash
   python genshin_fps_patcher.py swap --out out
   ```
   This command:
   1. Copies the 35 GB of downloaded game data to `/sdcard` and checks the copy.
   2. Uninstalls the official app.
   3. Installs the patched build. Unlock the phone and tap **Install** on the "Install via USB" prompt.
   4. Copies the data back and makes it readable by the game.

   You'll need to log in again afterwards. Once the game works, delete the backup it tells you about.

4. **In-game:** go to Settings → Graphics and set FPS to **60**. The patch runs it at 120.

## Game updates

Google Play can't update the patched app, because it's signed with a different key. Each new version goes through the patcher instead:

1. Get the new version's official APKs, either pulled from another device or downloaded from a mirror. The signer check rejects anything that isn't the official certificate.
2. Build with the **same** keystore:
   ```bash
   python genshin_fps_patcher.py build --apks genshin-7.3 --out out --build-tools ... --keystore my-genshin.p12 --ks-pass file:my-genshin.password
   ```
3. Install over the old version. It updates in place and keeps your data and login:
   ```bash
   python genshin_fps_patcher.py install --out out
   ```

If `build` stops with an error such as `Expected exactly one targetFrameRate setter`, the game's engine code changed and the search needs re-analysis. Nothing is written in that case.

## 120 Hz on HyperOS

HyperOS can hold the display at 60 Hz for games. If you get around 40–60 FPS with most frames at 16/33 ms, the screen is the limit, not the patch. Allow 120 Hz with:

```bash
adb shell settings put secure miui_refresh_rate 120
```

To undo it, put the value back to what `adb shell settings get secure miui_refresh_rate` printed before you changed it (usually `60`).

## Check the frame rate

```bash
adb shell dumpsys SurfaceFlinger --timestats -clear -enable
```

Play for 20 seconds, then run:

```bash
adb shell dumpsys SurfaceFlinger --timestats -dump
```

Find the `SurfaceView[com.miHoYo.GenshinImpact/...]` layer. 120 FPS shows as `totalFrames` of about 120 × seconds, with most `present2present` intervals at `8ms`. When you're done, turn collection off:

```bash
adb shell dumpsys SurfaceFlinger --timestats -disable
```

## Troubleshooting

- **`INSTALL_FAILED_USER_RESTRICTED`:** Xiaomi's "Install via USB" prompt was dismissed or timed out. Turn on Install via USB in Developer options, keep the phone unlocked, and tap Install when the prompt appears.
- **`INSTALL_FAILED_UPDATE_INCOMPATIBLE`:** the installed app is signed with a different key. Use `swap` the first time. After that, always build with the same keystore.
- **Flashing or endless loading after copying data by hand:** files copied with `adb` are owned by `shell`, and the game can't open them. `swap` and `install` fix this automatically. To fix it by hand:
  ```bash
  adb shell "find /sdcard/Android/data/com.miHoYo.GenshinImpact/files -user shell -exec chmod a+rwX {} +"
  ```

## Self-check

```bash
python test_genshin_fps_patcher.py
```

This patches a synthetic ELF laid out like the real library. It runs the injected stub for edge-case requests and confirms the patcher refuses inputs that have no setter, two setters, no code cave, or are already patched.

`python genshin_fps_patcher.py lib libyuanshen.so out.so` patches a bare library. On 7.2.0 it finds the global at `0x156732d8`, the setter at `0x4a804a0` and the cave at `0x43b04c4`, and produces SHA-256 `7e25b182…a199`.
