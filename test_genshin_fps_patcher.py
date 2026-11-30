"""Self-check on a synthetic arm64 ELF (no game files needed): python test_genshin_fps_patcher.py"""

import struct

from genshin_fps_patcher import (PHDR, SHDR, PT_LOAD, adrp_target, encode_adrp, parse_elf, patch_lib,
                                 va_to_off)

SIZE = 0x8000
RODATA, EH_END, TEXT, DATA = 0x400, 0x1000 - 28, 0x1000, 0x6000
GLOBAL = DATA + 0x2D8
STRING = RODATA + 0x11


def ins(*words):
    return struct.pack(f'<{len(words)}I', *words)


def fake_lib(setters=(0x3000,), cave=True):
    data = bytearray(SIZE)
    data[:16] = bytes.fromhex('7f454c46020101000000000000000000')
    struct.pack_into('<HHI', data, 16, 3, 183, 1)
    shoff = SIZE - 6 * SHDR.size
    struct.pack_into('<QQ', data, 32, 64, shoff)
    struct.pack_into('<HHHHH', data, 54, PHDR.size, 1, SHDR.size, 6, 5)
    PHDR.pack_into(data, 64, PT_LOAD, 5, 0, 0, 0, SIZE, SIZE, 0x4000)
    data[STRING - 1:STRING + 18] = b'\0target_frame_rate\0'
    names = b'\0.rodata\0.eh_frame\0.text\0.data\0.shstrtab\0'
    data[0x7000:0x7000 + len(names)] = names
    eh_end = EH_END if cave else TEXT
    sections = [(0, 0, 0, 0, 0, 0), (1, 1, 2, RODATA, RODATA, 0x200), (9, 1, 2, 0x600, 0x600, eh_end - 0x600),
                (19, 1, 6, TEXT, TEXT, DATA - TEXT), (25, 1, 3, DATA, DATA, 0x800), (31, 3, 0, 0, 0x7000, len(names))]
    for k, (name, typ, flags, addr, off, size) in enumerate(sections):
        SHDR.pack_into(data, shoff + k * SHDR.size, name, typ, flags, addr, off, size, 0, 0, 8, 0)
    data[0x600:eh_end] = b'\x11' * (eh_end - 0x600)  # non-zero filler right up to the gap
    # Telemetry function: reads the global as int->float, then references the string.
    f = 0x2000
    data[f:f + 24] = ins(encode_adrp(8, f, GLOBAL), 0xBD400100 | (GLOBAL & 0xFFF) // 4 << 10,
                         0x5E21D800, 0xD503201F, encode_adrp(9, f + 16, STRING),
                         0x91000129 | (STRING & 0xFFF) << 10)
    for s in setters:
        data[s:s + 12] = ins(encode_adrp(8, s, GLOBAL), 0xB9000100 | (GLOBAL & 0xFFF) // 4 << 10, 0xD65F03C0)
    g = 0x3800  # getter (must not count as a setter)
    data[g:g + 12] = ins(encode_adrp(8, g, GLOBAL), 0xB9400100 | (GLOBAL & 0xFFF) // 4 << 10, 0xD65F03C0)
    return bytes(data)


def word(data, va):
    loads, _ = parse_elf(data)
    return struct.unpack_from('<I', data, va_to_off(loads, va, 4))[0]


def run_setter(data, setter, w0):
    """Execute the patched setter for one request and return the value stored in the global."""
    b = word(data, setter)
    assert b >> 26 == 0b000101, hex(b)
    imm = b & 0x3FFFFFF
    cave = setter + ((imm - (1 << 26) if imm >> 25 else imm) << 2)
    cmp_, mov, csel, adrp, str_, ret = (word(data, cave + 4 * i) for i in range(6))
    assert cmp_ & 0xFFC003FF == 0x7100001F and mov & 0xFFE0001F == 0x52800009 and csel == 0x1A80A120
    assert ret == 0xD65F03C0 and str_ & 0xFFC003E0 == 0xB9000100
    assert adrp_target(adrp, cave + 12) + ((str_ >> 10) & 0xFFF) * 4 == GLOBAL
    signed = w0 - (1 << 32) if w0 >> 31 else w0
    return (mov >> 5) & 0xFFFF if signed >= (cmp_ >> 10) & 0xFFF else w0


def test_patch():
    lib = fake_lib()
    for fps in (120, 90, 144):
        patched, info = patch_lib(lib, fps)
        assert info['global_va'] == hex(GLOBAL) and info['setter_va'] == '0x3000'
        assert info['cave_va'] == hex(EH_END)
        for request, expected in [(0, 0), (30, 30), (45, 45), (59, 59), (60, fps), (61, fps), (120, fps),
                                  (0xFFFFFFFF, 0xFFFFFFFF), (0x7FFFFFFF, fps)]:
            assert run_setter(patched, 0x3000, request) == expected, (fps, request)
        assert word(patched, 0x3004) == word(lib, 0x3004)  # rest of the setter untouched
        diff = [i for i, (a, b) in enumerate(zip(lib, patched)) if a != b]
        assert all(0x3000 <= i < 0x3004 or EH_END <= i < EH_END + 24 for i in diff)


def test_refuses():
    for bad in (fake_lib(()), fake_lib((0x3000, 0x3100)), fake_lib(cave=False), patch_lib(fake_lib())[0]):
        try:
            patch_lib(bad)
        except ValueError:
            continue
        raise AssertionError('patched an input without one setter and one cave')


if __name__ == '__main__':
    test_patch()
    test_refuses()
    print('ok')
