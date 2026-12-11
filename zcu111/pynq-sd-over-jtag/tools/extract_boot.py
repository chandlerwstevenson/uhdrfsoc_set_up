"""Extract what a JTAG boot needs from a PYNQ ZynqMP SD image, and the raw .img.

usage: python -I extract_boot.py <pynq.zip> <boot_out_dir> <img_out_path> [chunk_MiB]

Writes into <boot_out_dir>:
  pmufw.bin  fsbl.bin  bl31.bin  system.dtb  u-boot.bin  (raw load images)
  boot_parts.txt   name, load address, exec address, size, CRC32
  BOOT.BIN, boot.scr, image.ub (copied from the FAT partition, for reference)
Writes <img_out_path> (the full SD image) and <img_out_path>.chunks.txt
  (index, byte offset, length, CRC32 per chunk) for verifying writes on the board.
Reads only the zip; nothing touches hardware.
"""
import os
import struct
import sys
import zipfile
import zlib

zpath, outdir, imgpath = sys.argv[1], sys.argv[2], sys.argv[3]
chunk = int(sys.argv[4]) * 1024 * 1024 if len(sys.argv) > 4 else 256 * 1024 * 1024
os.makedirs(outdir, exist_ok=True)

z = zipfile.ZipFile(zpath)
member = [i for i in z.infolist() if i.filename.endswith(".img")][0]

# ---- pass 1: extract the image, CRC per chunk ----
if not (os.path.exists(imgpath) and os.path.getsize(imgpath) == member.file_size):
    with z.open(member) as src, open(imgpath + ".part", "wb") as dst:
        while True:
            buf = src.read(16 * 1024 * 1024)
            if not buf:
                break
            dst.write(buf)
    os.replace(imgpath + ".part", imgpath)
size = os.path.getsize(imgpath)
assert size == member.file_size, f"size mismatch {size} != {member.file_size}"
with open(imgpath, "rb") as f, open(imgpath + ".chunks.txt", "w") as out:
    out.write(f"# chunk_bytes={chunk} total_bytes={size}\n# idx offset length crc32\n")
    idx = 0
    while True:
        buf = f.read(chunk)
        if not buf:
            break
        out.write(f"{idx} {idx * chunk} {len(buf)} {zlib.crc32(buf) & 0xFFFFFFFF:08x}\n")
        idx += 1
print(f"image: {imgpath} ({size:,} B, {idx} chunks of {chunk // 2**20} MiB)")

# ---- pass 2: FAT boot partition -> BOOT.BIN etc ----
with open(imgpath, "rb") as f:
    mbr = f.read(512)
    lba, n = struct.unpack_from("<II", mbr, 446 + 8)
    f.seek(lba * 512)
    fat = f.read(n * 512)

bps, spc, rsv, nfats = struct.unpack_from("<HBHB", fat, 11)
root_ents = struct.unpack_from("<H", fat, 17)[0]
fatsz16 = struct.unpack_from("<H", fat, 22)[0]
is32 = fatsz16 == 0
fatsz = fatsz16 or struct.unpack_from("<I", fat, 36)[0]
first_data = rsv + nfats * fatsz + ((root_ents * 32 + bps - 1) // bps)
fat_tbl = fat[rsv * bps:(rsv + fatsz) * bps]


def read_chain(c, sz):
    end = 0x0FFFFFF8 if is32 else 0xFFF8
    parts = []
    while 2 <= c < end:
        parts.append(fat[(first_data + (c - 2) * spc) * bps:(first_data + (c - 1) * spc) * bps])
        c = (struct.unpack_from("<I", fat_tbl, c * 4)[0] & 0x0FFFFFFF) if is32 else struct.unpack_from("<H", fat_tbl, c * 2)[0]
    return b"".join(parts)[:sz]


if is32:
    rootdir = read_chain(struct.unpack_from("<I", fat, 44)[0], 1 << 20)
else:
    rs = (rsv + nfats * fatsz) * bps
    rootdir = fat[rs:rs + root_ents * 32]
files = {}
for off in range(0, len(rootdir), 32):
    d = rootdir[off:off + 32]
    if d[0] == 0:
        break
    if d[0] == 0xE5 or d[11] == 0x0F or d[11] & 0x18:
        continue
    name = d[0:8].decode("ascii").strip() + ("." + d[8:11].decode("ascii").strip() if d[8:11].strip() else "")
    clus = (struct.unpack_from("<H", d, 20)[0] << 16 | struct.unpack_from("<H", d, 26)[0]) if is32 else struct.unpack_from("<H", d, 26)[0]
    files[name] = read_chain(clus, struct.unpack_from("<I", d, 28)[0])
for want, outname in (("BOOT.BIN", "BOOT.BIN"), ("BOOT.SCR", "boot.scr"), ("IMAGE.UB", "image.ub")):
    with open(os.path.join(outdir, outname), "wb") as o:
        o.write(files[want])

# ---- pass 3: split BOOT.BIN ----
b = files["BOOT.BIN"]
w = lambda o: struct.unpack_from("<I", b, o)[0]
assert w(0x20) == 0xAA995566 and b[0x24:0x28] == b"XNLX", "not a ZynqMP boot image"
assert w(0x28) == 0, f"boot image is encrypted (key source 0x{w(0x28):08X}): cannot use for JTAG boot"
fsbl_off, pmu_len, pmu_total, fsbl_len, fsbl_total = w(0x30), w(0x34), w(0x38), w(0x3C), w(0x40)
assert pmu_len == pmu_total and fsbl_len == fsbl_total, "encrypted PMUFW/FSBL: cannot use for JTAG boot"
rows = []


def save(name, data, load, exe):
    with open(os.path.join(outdir, name), "wb") as o:
        o.write(data)
    rows.append(f"{name:<12} load=0x{load:X} exec=0x{exe:X} size={len(data)} crc32={zlib.crc32(data) & 0xFFFFFFFF:08x}")


save("pmufw.bin", b[fsbl_off:fsbl_off + pmu_len], 0xFFDC0000, 0xFFDC0000)
save("fsbl.bin", b[fsbl_off + pmu_len:fsbl_off + pmu_len + fsbl_len], 0xFFFC0000, w(0x2C))

iht = w(0x98)
ph = w(iht + 0x08) * 4
names = {"bl31.elf": "bl31.bin", "system.dtb": "system.dtb", "u-boot.elf": "u-boot.bin"}
while ph:
    enc, unenc, tot, nxt, exl, exh, ldl, ldh, doff, attr = struct.unpack_from("<10I", b, ph)
    ih = w(ph + 0x30) * 4
    raw = b[ih + 0x10: ih + 0x10 + 64]
    pname = b"".join(raw[i:i + 4][::-1] for i in range(0, 64, 4)).split(b"\x00")[0].decode("ascii", "replace")
    if pname in names:
        assert enc == unenc, f"{pname} is encrypted"
        save(names[pname], b[doff * 4: doff * 4 + unenc * 4], (ldh << 32) | ldl, (exh << 32) | exl)
    ph = nxt * 4

with open(os.path.join(outdir, "boot_parts.txt"), "w") as o:
    o.write("\n".join(rows) + "\n")
print("\n".join(rows))
