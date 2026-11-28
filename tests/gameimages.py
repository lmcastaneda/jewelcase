"""Tiny made-up disc images for tests: a few sectors of ISO 9660 holding the files given. No game data."""
import subprocess
from pathlib import Path

SECTOR = 2048
FRAME = 2448                            # one sector of a CD-type CHD: 2352 bytes of sector and 96 of subcode


def tiny_iso(files: dict[str, bytes]) -> bytes:
    """A volume descriptor at sector 16, a root folder at sector 18 and the files after it."""
    extents, at = {}, 19
    for name, body in files.items():
        extents[name] = at
        at += max(1, -(-len(body) // SECTOR))
    root = bytearray()
    records = [(b"\0", 18, SECTOR, 2)] + [(f"{n};1".encode(), extents[n], len(b), 0) for n, b in files.items()]
    for ident, extent, size, flags in records:
        record = bytearray(33 + len(ident))
        record[0] = len(record) + len(record) % 2
        record[2:6], record[6:10] = extent.to_bytes(4, "little"), extent.to_bytes(4, "big")
        record[10:14], record[14:18] = size.to_bytes(4, "little"), size.to_bytes(4, "big")
        record[25], record[32] = flags, len(ident)
        record[33:] = ident
        root += record.ljust(record[0], b"\0")
    image = bytearray(at * SECTOR)
    image[16 * SECTOR:16 * SECTOR + 7] = b"\x01CD001\x01"
    image[16 * SECTOR + 156:16 * SECTOR + 190] = bytes(root[:34])
    image[18 * SECTOR:18 * SECTOR + len(root)] = root
    for name, body in files.items():
        image[extents[name] * SECTOR:extents[name] * SECTOR + len(body)] = body
    return bytes(image)


def ps2_disc(boot: bytes = b"BOOT2 = cdrom0:\\SLUS_203.12;1\r\nVER = 1.00\r\n") -> bytes:
    return tiny_iso({"SYSTEM.CNF": boot})


def psp_disc(umd: bytes = b"ULUS-10509|0000|0001|G|\n") -> bytes:
    return tiny_iso({"UMD_DATA.BIN": umd})


def _bcd(n: int) -> int:
    return (n // 10) << 4 | n % 10


def cd_sectors(image: bytes, mode: int = 2) -> bytes:
    """An image of 2048-byte sectors as raw 2352-byte CD sectors: sync, address, mode, the data, zeros for the rest.

    Mode 2 is how a PlayStation or PS2 CD is dumped (with the 8-byte subheader of a data sector), mode 1 a PC CD."""
    out = bytearray()
    for n in range(len(image) // SECTOR):
        m, s, f = (n + 150) // 4500, (n + 150) // 75 % 60, (n + 150) % 75
        head = b"\x00" + b"\xff" * 10 + b"\x00" + bytes((_bcd(m), _bcd(s), _bcd(f), mode))
        sub = b"\x00\x00\x08\x00" * 2 if mode == 2 else b""
        out += (head + sub + image[n * SECTOR:(n + 1) * SECTOR]).ljust(2352, b"\0")
    return bytes(out)


def music(sectors: int = 300) -> bytes:
    """A made-up audio track: a plain repeating pattern, 2352 bytes a sector."""
    return bytes(i * 7 % 256 for i in range(2352)) * sectors


def cd_chd(folder: Path, image: bytes, track: str = "MODE2/2352", audio: bytes = b"") -> Path:
    """A CD-type CHD packed by the real chdman from a .cue: the image as a first track of the kind given, then the
    audio track. With no image the audio is the only track; `track="iso"` hands chdman the plain image instead."""
    folder.mkdir(parents=True, exist_ok=True)
    if track == "iso":
        source = folder / "disc.iso"
        source.write_bytes(image)
    else:
        tracks = []
        if image:
            tracks.append(("data.bin", track, image if track == "MODE1/2048" else cd_sectors(image, int(track[4]))))
        if audio:
            tracks.append(("audio.bin", "AUDIO", audio))
        for file, _, body in tracks:
            (folder / file).write_bytes(body)
        source = folder / "disc.cue"
        source.write_text("".join(f'FILE "{file}" BINARY\n  TRACK {n:02} {kind}\n    INDEX 01 00:00:00\n'
                                  for n, (file, kind, _) in enumerate(tracks, 1)))
    chd = folder / "disc.chd"
    subprocess.run(["chdman", "createcd", "-i", str(source), "-o", str(chd), "-f"], check=True, capture_output=True)
    return chd
