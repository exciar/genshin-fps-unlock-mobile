#!/usr/bin/env python3
"""Genshin Impact (Android, arm64) FPS patcher.

Patches Unity's Application.targetFrameRate setter inside libyuanshen.so so the game's
60 FPS setting runs at --fps (default 120). Lower requests (30 FPS title/loading/cutscenes)
are left alone. Nothing is hard-coded to one game version: every run re-locates

  1. the `target_frame_rate` telemetry string and the engine function that reports it,
  2. the targetFrameRate global that function reads (adrp + ldr s + scvtf),
  3. the one-line setter `adrp x8,G; str w0,[x8,#G]; ret` that writes that global,
  4. a zero-filled gap between sections in the executable segment for a 6-instruction stub.

If any step is not found exactly once, nothing is written.

  python genshin_fps_patcher.py build   --apks IN --out OUT --build-tools BT --keystore my.p12 --ks-pass file:my.pass
  python genshin_fps_patcher.py install --out OUT [--serial SERIAL]
  python genshin_fps_patcher.py swap    --out OUT [--serial SERIAL]      (first time only)
  python genshin_fps_patcher.py lib     libyuanshen.so patched.so

IN may be a folder of split APKs (base.apk + split_*.apk) or an .apkm/.xapk/.apks bundle.
Output is signed with YOUR key. Keep using the same key: later versions then install
over the patched app with `install`, keeping all game data.
"""

from __future__ import annotations

import argparse
import array
import copy
import hashlib
import json
import shutil
import struct
import subprocess
import sys
import zipfile
from pathlib import Path

PACKAGE = 'com.miHoYo.GenshinImpact'
# Google Play app-signing certificate of the official Genshin APKs (verified on 7.2.0).
OFFICIAL_SIGNER = '68842530e0c7f9d42b021e148bee247fa741a063be39440cc8daecc9a05f669c'
LIB = 'lib/arm64-v8a/libyuanshen.so'
ANCHOR = b'\0target_frame_rate\0'
MIN_REQUEST = 60
PHDR = struct.Struct('<IIQQQQQQ')
SHDR = struct.Struct('<IIQQQQIIQQ')
PT_LOAD, PF_X = 1, 1
SHF_EXECINSTR = 4
RET = 0xD65F03C0
STUB_WORDS = 6
B_RANGE = 1 << 27


# ---------------------------------------------------------------- ELF helpers

def parse_elf(data):
    if data[:16] != bytes.fromhex('7f454c46020101000000000000000000'):
        raise ValueError('Expected a little-endian ELF64 library')
    if struct.unpack_from('<H', data, 18)[0] != 183:
        raise ValueError('Expected an arm64 (EM_AARCH64) library')
    phoff, = struct.unpack_from('<Q', data, 32)
    shoff, = struct.unpack_from('<Q', data, 40)
    phentsize, phnum, shentsize, shnum, shstrndx = struct.unpack_from('<HHHHH', data, 54)
    loads = [PHDR.unpack_from(data, phoff + phentsize * i) for i in range(phnum)]
    loads = [p for p in loads if p[0] == PT_LOAD]
    sections = []
    if shoff and shentsize == SHDR.size:
        raw = [SHDR.unpack_from(data, shoff + shentsize * i) for i in range(shnum)]
        strtab = raw[shstrndx][4] if shstrndx < shnum else 0
        for s in raw:
            end = data.find(b'\0', strtab + s[0])
            sections.append({'name': data[strtab + s[0]:end].decode(errors='replace'), 'type': s[1],
                             'flags': s[2], 'addr': s[3], 'offset': s[4], 'size': s[5]})
    return loads, sections


def va_to_off(loads, va, size=1):
    for typ, flags, off, vaddr, paddr, filesz, memsz, align in loads:
        if vaddr <= va and va + size <= vaddr + filesz:
            return off + va - vaddr
    raise ValueError(f'VA {va:#x} is not file-backed')


def off_to_va(loads, offset):
    for typ, flags, off, vaddr, paddr, filesz, memsz, align in loads:
        if off <= offset < off + filesz:
            return vaddr + offset - off
    raise ValueError(f'File offset {offset:#x} is not mapped')


def exec_words(data, loads):
    """Yield (vaddr, words) for each executable LOAD segment."""
    for typ, flags, off, vaddr, paddr, filesz, memsz, align in loads:
        if flags & PF_X:
            words = array.array('I')
            words.frombytes(data[off:off + (filesz & ~3)])
            if sys.byteorder != 'little':
                words.byteswap()
            yield vaddr, words


# ------------------------------------------------------------ AArch64 helpers

def adrp_target(word, pc):
    imm = ((word >> 29) & 3) | (((word >> 5) & 0x7FFFF) << 2)
    imm = (imm ^ 0x100000) - 0x100000
    return (pc & ~0xFFF) + (imm << 12)


def is_adrp(word):
    return word & 0x9F000000 == 0x90000000


def encode_adrp(rd, pc, target):
    imm = ((target & ~0xFFF) - (pc & ~0xFFF)) >> 12
    if not -(1 << 20) <= imm < (1 << 20):
        raise ValueError('ADRP target out of range')
    return 0x90000000 | ((imm & 3) << 29) | (((imm >> 2) & 0x7FFFF) << 5) | rd


def encode_b(pc, target):
    distance = target - pc
    if distance % 4 or not -B_RANGE <= distance < B_RANGE:
        raise ValueError('AArch64 branch cannot reach destination')
    return 0x14000000 | ((distance >> 2) & 0x3FFFFFF)


# ------------------------------------------------------------------ locating

def find_global(data, loads):
    """targetFrameRate global, via the engine function that reports `target_frame_rate`."""
    hits = []
    start = 0
    while (i := data.find(ANCHOR, start)) != -1:
        hits.append(off_to_va(loads, i + 1))
        start = i + 1
    if len(hits) != 1:
        raise ValueError(f'Expected one "target_frame_rate" string, found {len(hits)}')
    string_va = hits[0]
    page, low = string_va & ~0xFFF, string_va & 0xFFF
    xrefs = []
    for base, w in exec_words(data, loads):
        n = len(w)
        for i in range(n):
            x = w[i]
            if x & 0x9F000000 != 0x90000000 or adrp_target(x, base + 4 * i) != page:
                continue
            reg = x & 31
            for j in range(i + 1, min(i + 9, n)):
                y = w[j]
                if y & 0xFF800000 == 0x91000000 and (y >> 5) & 31 == reg:  # add xN, xN, #imm
                    if (y >> 10) & 0xFFF == low:
                        xrefs.append((base, w, i))
                    break
    if len(xrefs) != 1:
        raise ValueError(f'Expected one reference to "target_frame_rate", found {len(xrefs)}')
    base, w, site = xrefs[0]
    # Nearest earlier `adrp xN,P ; ldr sM,[xN,#imm] ; ... scvtf sM,sM` (int global read as float).
    for i in range(site - 1, max(site - 0x400, 0), -1):
        x = w[i]
        if not is_adrp(x):
            continue
        reg = x & 31
        for j in range(i + 1, min(i + 5, site)):
            y = w[j]
            if y & 0xFFC00000 == 0xBD400000 and (y >> 5) & 31 == reg:  # ldr s, [xN, #imm]
                rt = y & 31
                scvtf = 0x5E21D800 | rt << 5 | rt
                if scvtf in w[j + 1:j + 3]:
                    return adrp_target(x, base + 4 * i) + ((y >> 10) & 0xFFF) * 4
    raise ValueError('targetFrameRate read not found before the telemetry reference')


def find_setter(data, loads, global_va):
    """Unique `adrp xN,G ; str w0,[xN,#G] ; ret`, plus every other writer of the global."""
    page, low = global_va & ~0xFFF, global_va & 0xFFF
    setters, writers = [], []
    for base, w in exec_words(data, loads):
        n = len(w)
        for i in range(n):
            x = w[i]
            if x & 0x9F000000 != 0x90000000 or adrp_target(x, base + 4 * i) != page:
                continue
            reg = x & 31
            for j in range(i + 1, min(i + 16, n)):
                y = w[j]
                # str wT, [xN, #imm] (32-bit, unsigned offset)
                if y & 0xFFC00000 == 0xB9000000 and (y >> 5) & 31 == reg and ((y >> 10) & 0xFFF) * 4 == low:
                    writers.append(base + 4 * j)
                    if j == i + 1 and y & 31 == 0 and i + 2 < n and w[i + 2] == RET:
                        setters.append((base + 4 * i, x, y))
                    break
                if (y & 31) == reg and not (y & 0xFFC00000 in (0xB9000000, 0xB9400000, 0xBD400000)):
                    break  # register redefined
    if len(setters) != 1:
        raise ValueError(f'Expected exactly one targetFrameRate setter, found {len(setters)}. '
                         'Already patched, or this version changed the setter and needs re-analysis.')
    return setters[0], writers


def find_cave(data, loads, sections, near):
    """Zero gap between sections inside an executable LOAD, within branch range of `near`."""
    need = STUB_WORDS * 4
    spans = sorted((s['addr'], s['addr'] + s['size']) for s in sections if s['addr'] and s['size'])
    exec_loads = [(p[3], p[3] + p[5]) for p in loads if p[1] & PF_X]
    best = None
    for (a0, a1), (b0, b1) in zip(spans, spans[1:]):
        start, end = (a1 + 3) & ~3, b0
        if end - start < need or not any(lo <= start and end <= hi for lo, hi in exec_loads):
            continue
        if abs(start - near) >= B_RANGE - need:
            continue
        off = va_to_off(loads, start, end - start)
        if data[off:off + end - start].strip(b'\0'):
            continue
        if best is None or abs(start - near) < abs(best - near):
            best = start
    if best is None:
        raise ValueError('No zero-filled gap of 24 bytes between sections within branch range of the setter')
    return best


# -------------------------------------------------------------------- patch

def patch_lib(raw: bytes, fps: int = 120) -> tuple[bytes, dict]:
    if not MIN_REQUEST < fps <= 240:
        raise ValueError(f'--fps must be between {MIN_REQUEST + 1} and 240')
    loads, sections = parse_elf(raw)
    global_va = find_global(raw, loads)
    (setter, adrp_word, str_word), writers = find_setter(raw, loads, global_va)
    cave = find_cave(raw, loads, sections, setter)
    reg = adrp_word & 31
    stub = [
        0x7100001F | MIN_REQUEST << 10,          # cmp  w0, #60
        0x52800009 | fps << 5,                    # mov  w9, #fps
        0x1A80A120,                               # csel w0, w9, w0, ge   (signed)
        encode_adrp(reg, cave + 12, global_va),   # adrp xN, global page  (re-encoded for new pc)
        str_word,                                 # str  w0, [xN, #lo]    (copied from the setter)
        RET,
    ]
    patched = bytearray(raw)
    cave_off = va_to_off(loads, cave, 4 * STUB_WORDS)
    setter_off = va_to_off(loads, setter, 4)
    patched[cave_off:cave_off + 4 * STUB_WORDS] = struct.pack(f'<{STUB_WORDS}I', *stub)
    patched[setter_off:setter_off + 4] = struct.pack('<I', encode_b(setter, cave))
    changed = [i for i in (*range(cave_off, cave_off + 4 * STUB_WORDS), *range(setter_off, setter_off + 4))
               if raw[i] != patched[i]]
    if (raw[:min(cave_off, setter_off)] != patched[:min(cave_off, setter_off)]
            or raw[max(cave_off, setter_off) + 4 * STUB_WORDS:] != patched[max(cave_off, setter_off) + 4 * STUB_WORDS:]):
        raise AssertionError('Unexpected modification outside the setter and cave')
    info = {'global_va': hex(global_va), 'setter_va': hex(setter), 'cave_va': hex(cave), 'fps': fps,
            'other_writers': [hex(a) for a in writers if a != setter + 4], 'changed_bytes': len(changed),
            'source_sha256': hashlib.sha256(raw).hexdigest(),
            'patched_sha256': hashlib.sha256(patched).hexdigest()}
    return bytes(patched), info


# -------------------------------------------------------------------- build

def run(cmd, check=True):
    result = subprocess.run([str(c) for c in cmd], capture_output=True, text=True)
    if check and result.returncode:
        raise RuntimeError(f'{Path(str(cmd[0])).name} failed:\n{result.stdout}{result.stderr}')
    return result.stdout


def keytool_pass(ks_pass: str) -> list[str]:
    kind, _, value = ks_pass.partition(':')
    return {'pass': ['-storepass', value], 'env': ['-storepass:env', value], 'file': ['-storepass:file', value]}[kind]


def collect_apks(source: Path, work: Path) -> list[Path]:
    if source.is_dir():
        return sorted(source.glob('*.apk'))
    if source.suffix.lower() in ('.apkm', '.xapk', '.apks', '.zip'):
        dest = work / 'bundle'
        shutil.rmtree(dest, ignore_errors=True)
        dest.mkdir(parents=True)
        with zipfile.ZipFile(source) as bundle:
            for name in bundle.namelist():
                if name.lower().endswith('.apk') and '/' not in name.strip('/'):
                    (dest / Path(name).name).write_bytes(bundle.read(name))
        apks = sorted(dest.glob('*.apk'))
        # Bundles name the base APK after the package; installers need it as base.apk.
        if apks and not (dest / 'base.apk').exists():
            base = next((a for a in apks if not a.name.startswith(('split_', 'config.'))), None)
            if base:
                base.rename(dest / 'base.apk')
        return sorted(dest.glob('*.apk'))
    raise SystemExit(f'{source}: pass a folder of split APKs or an .apkm/.xapk/.apks bundle')


def build(args):
    bt = args.build_tools
    apksigner = [args.java, '-jar', bt / 'lib' / 'apksigner.jar']
    zipalign = next(p for p in (bt / 'zipalign.exe', bt / 'zipalign') if p.exists())
    args.out.mkdir(parents=True, exist_ok=True)
    work = args.out / '.work'
    work.mkdir(exist_ok=True)
    apks = collect_apks(args.apks, work)
    if not any(a.name == 'base.apk' for a in apks):
        raise SystemExit(f'No base.apk in {args.apks}; pass the full split set (base.apk + split_*.apk).')
    for apk in apks:
        certs = run(apksigner + ['verify', '--print-certs', apk])
        if f'Signer #1 certificate SHA-256 digest: {OFFICIAL_SIGNER}' not in certs and not args.allow_any_signer:
            raise SystemExit(f'{apk.name} is not signed by the official Genshin certificate. '
                             'Use unmodified official APKs (or --allow-any-signer if you know why).')
    with_lib = [a for a in apks if LIB in zipfile.ZipFile(a).namelist()]
    if len(with_lib) != 1:
        raise SystemExit(f'Expected exactly one APK containing {LIB}, found {len(with_lib)}')
    print(f'Analysing {LIB} from {with_lib[0].name} (this takes about a minute)...', flush=True)
    patched_lib, info = patch_lib(zipfile.ZipFile(with_lib[0]).read(LIB), args.fps)
    print(json.dumps(info, indent=2), flush=True)

    if not args.keystore.exists():
        keytool = Path(shutil.which('keytool') or Path(args.java).with_name('keytool'))
        run([keytool, '-genkeypair', '-keystore', args.keystore, '-storetype', 'PKCS12',
             *keytool_pass(args.ks_pass), '-alias', args.alias, '-keyalg', 'RSA', '-keysize', '3072',
             '-validity', '10000', '-dname', 'CN=Genshin FPS Patcher'])
        print(f'Created new signing key {args.keystore}; back it up, future updates need it.', flush=True)

    for old in args.out.glob('*.apk'):
        old.unlink()
    report = {'package': PACKAGE, 'patch': info, 'apks': []}
    for apk in apks:
        unsigned, aligned, target = work / f'{apk.stem}-unsigned.apk', work / f'{apk.stem}-aligned.apk', args.out / apk.name
        with zipfile.ZipFile(apk) as src, zipfile.ZipFile(unsigned, 'w') as dst:
            for item in src.infolist():
                name = item.filename
                if name.startswith('META-INF/') and (name == 'META-INF/MANIFEST.MF' or
                                                     name.upper().endswith(('.SF', '.RSA', '.DSA', '.EC'))):
                    continue  # old signature; re-signed below
                dst.writestr(copy.copy(item), patched_lib if name == LIB else src.read(name))
        run([zipalign, '-P', '16', '-f', '4', unsigned, aligned])
        unsigned.unlink()
        run(apksigner + ['sign', '--ks', args.keystore, '--ks-key-alias', args.alias, '--ks-pass', args.ks_pass,
                         '--v1-signing-enabled', 'true', '--v2-signing-enabled', 'true',
                         '--v3-signing-enabled', 'true', '--v4-signing-enabled', 'false', '--out', target, aligned])
        aligned.unlink()
        run(apksigner + ['verify', target])
        run([zipalign, '-c', '-P', '16', '4', target])
        if apk in with_lib and hashlib.sha256(zipfile.ZipFile(target).read(LIB)).hexdigest() != info['patched_sha256']:
            raise AssertionError('Signed APK does not contain the patched library')
        report['apks'].append({'file': target.name, 'sha256': hashlib.sha256(target.read_bytes()).hexdigest()})
        print(f'signed {target.name}', flush=True)
    shutil.rmtree(work)
    (args.out / 'patch-manifest.json').write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
    print(f'\nNext: python {Path(__file__).name} install --out "{args.out}"   '
          '(first time ever: use `swap` instead)')


# --------------------------------------------------------------- device side

class Device:
    def __init__(self, adb: str, serial: str | None):
        self.base = [adb] + (['-s', serial] if serial else [])

    def run(self, *args, check=True):
        return run(self.base + list(args), check).strip()

    def sh(self, command, check=True):
        return self.run('shell', command, check=check)


def install_apks(dev: Device, out: Path):
    apks = sorted(out.glob('*.apk'))
    if not any(a.name == 'base.apk' for a in apks):
        raise SystemExit(f'No built APKs in {out}; run `build` first.')
    print('Installing. On Xiaomi/HyperOS, unlock the phone and tap Install on the "Install via USB" prompt.',
          flush=True)
    result = subprocess.run(dev.base + ['install-multiple', '-r', *map(str, apks)], capture_output=True, text=True)
    print((result.stdout + result.stderr).strip())
    if result.returncode or 'Success' not in result.stdout:
        if 'INSTALL_FAILED_UPDATE_INCOMPATIBLE' in result.stdout + result.stderr:
            raise SystemExit('The installed app has a different signature. First time? Use `swap`. '
                             'Otherwise build with the same keystore as last time.')
        raise SystemExit('Install failed.')


def data_stats(dev: Device, path: str) -> tuple[int, int]:
    files = dev.sh(f'find {path} -type f | wc -l')
    size = dev.sh(f'du -sk {path} | cut -f1')
    return int(files), int(size)


def fix_permissions(dev: Device, files: str):
    # Files copied by adb are owned by `shell`; the game runs as its own uid and could not
    # open them (symptom: endless loading / flashing screen). Make them app-accessible.
    dev.sh(f'find {files} -user shell -exec chmod a+rwX {{}} +')


def swap(args):
    """First install: back up game data, replace official app with the patched build, restore data."""
    dev = Device(args.adb, args.serial)
    root = f'/sdcard/Android/data/{PACKAGE}'
    files, backup = f'{root}/files', f'/sdcard/{PACKAGE}-files-backup'
    if not dev.sh(f'pm path {PACKAGE}', check=False).startswith('package:'):
        raise SystemExit(f'{PACKAGE} is not installed; use `install`.')
    dev.sh(f'am force-stop {PACKAGE}')
    if dev.sh(f'[ -e {backup} ] && echo yes || echo no') == 'yes':
        raise SystemExit(f'{backup} already exists. Move or delete it first so nothing gets mixed up.')
    print(f'Backing up game data to {backup} (about 35 GB, several minutes)...', flush=True)
    dev.sh(f'cp -R {files} {backup}')
    src, dst = data_stats(dev, files), data_stats(dev, backup)
    if src[0] != dst[0] or abs(src[1] - dst[1]) > src[1] // 100:
        raise SystemExit(f'Backup check failed (files/KB {src} vs {dst}); official app left untouched.')
    print(f'Backup verified: {dst[0]} files, {dst[1] // 1024 // 1024} GB.')
    if not args.yes and input('Uninstall the official app now? Your login will need re-entering. [y/N] ') != 'y':
        raise SystemExit('Stopped. Official app untouched; backup kept.')
    print(dev.run('uninstall', PACKAGE))
    install_apks(dev, args.out)
    print('Restoring game data...', flush=True)
    dev.sh(f'mkdir -p {files} && cp -R {backup}/. {files}/')
    fix_permissions(dev, files)
    restored = data_stats(dev, files)
    if restored[0] < dst[0]:
        raise SystemExit(f'Restore incomplete ({restored[0]} of {dst[0]} files). Backup kept at {backup}.')
    print(f'Done. Data restored ({restored[0]} files). Backup kept at {backup}; delete it once the game works:\n'
          f'  adb shell rm -r {backup}')
    print('In-game: Settings > Graphics > FPS = 60 (runs at the patched rate).')


def install(args):
    dev = Device(args.adb, args.serial)
    install_apks(dev, args.out)
    fix_permissions(dev, f'/sdcard/Android/data/{PACKAGE}/files')
    print('Updated in place; game data kept.')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    b = sub.add_parser('build', help='patch + re-sign a full official split-APK set')
    b.add_argument('--apks', type=Path, required=True, help='folder with base.apk + split_*.apk, or .apkm/.xapk/.apks')
    b.add_argument('--out', type=Path, required=True)
    b.add_argument('--build-tools', type=Path, required=True, help='Android SDK build-tools dir (35+)')
    b.add_argument('--keystore', type=Path, required=True, help='PKCS12 key; created if missing')
    b.add_argument('--ks-pass', required=True, help='apksigner format: pass:..., env:VAR or file:PATH')
    b.add_argument('--alias', default='fps-lab')
    b.add_argument('--java', default='java')
    b.add_argument('--fps', type=int, default=120)
    b.add_argument('--allow-any-signer', action='store_true')
    for name, helptext in (('install', 'install a build over an already-patched game (updates)'),
                           ('swap', 'first time: back up data, replace the official app, restore data')):
        p = sub.add_parser(name, help=helptext)
        p.add_argument('--out', type=Path, required=True, help='folder produced by `build`')
        p.add_argument('--serial')
        p.add_argument('--adb', default='adb')
        if name == 'swap':
            p.add_argument('--yes', action='store_true', help='do not ask before uninstalling')
    lib = sub.add_parser('lib', help='patch a bare libyuanshen.so')
    lib.add_argument('source', type=Path)
    lib.add_argument('output', type=Path)
    lib.add_argument('--fps', type=int, default=120)
    args = parser.parse_args()
    if args.command == 'build':
        build(args)
    elif args.command == 'install':
        install(args)
    elif args.command == 'swap':
        swap(args)
    else:
        if args.source.resolve() == args.output.resolve():
            raise SystemExit('Refusing to overwrite the source library')
        patched, info = patch_lib(args.source.read_bytes(), args.fps)
        args.output.write_bytes(patched)
        print(json.dumps(info, indent=2))


if __name__ == '__main__':
    main()
