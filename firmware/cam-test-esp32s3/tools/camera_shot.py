#!/usr/bin/env python3
"""Pede uma foto ao firmware esp32s3_cam_test (câmera OV2640) pela USB serial.

Uso: camera_shot.py [--port /dev/cu.usbmodemXXXX] [--cmd c|r|s|q] [-o saida.jpg] [--timeout 8]
Sem --port: usa a primeira porta /dev/cu.usbmodem* que existir.
'c' captura e salva JPEG; 'r'/'s' trocam a resolução para VGA/SVGA; 'q' baixa qualidade para 8.
Sai com código 0 se salvou o JPEG, 2 se a placa está em modo gravação ou não respondeu.
"""
import argparse
import glob
import re
import sys
import time

import serial


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port")
    ap.add_argument("--cmd", default="c", choices=["c", "r", "s", "q"])
    ap.add_argument("-o", "--out", default="foto.jpg")
    ap.add_argument("--timeout", type=float, default=8.0)
    a = ap.parse_args()

    port = a.port
    if not port:
        ports = sorted(glob.glob("/dev/cu.usbmodem*"))
        if not ports:
            print("ERRO: nenhuma porta /dev/cu.usbmodem* (placa desconectada?)")
            return 2
        port = ports[0]
    s = serial.Serial(port, 115200, timeout=0.2)
    try:
        time.sleep(0.4)
        s.reset_input_buffer()
        s.write(a.cmd.encode())
        s.flush()
        deadline = time.time() + a.timeout
        buf = b""
        if a.cmd != "c":
            while time.time() < deadline:
                buf += s.read(4096)
                if b"OK " in buf or b"CAM_INIT_FAIL" in buf:
                    break
            print(buf.decode("utf-8", "replace").strip())
            return 0 if b"OK " in buf else 2

        # captura: espera o cabeçalho IMG_BEGIN
        while time.time() < deadline and b"IMG_BEGIN " not in buf:
            buf += s.read(4096)
        if b"CAM_INIT_FAIL" in buf or b"CAP_FAIL" in buf:
            print(buf.decode("utf-8", "replace").strip())
            return 2
        if b"IMG_BEGIN " not in buf:
            print("ERRO: sem IMG_BEGIN. Recebido:", repr(buf[-200:]))
            return 2
        nl = buf.index(b"\n", buf.index(b"IMG_BEGIN "))
        header = buf[buf.index(b"IMG_BEGIN "):nl].decode()
        m = re.match(r"IMG_BEGIN (\d+) (\d+)x(\d+) fmt=(\d+) grab_ms=(\d+)", header)
        if not m:
            print("ERRO: cabeçalho inesperado:", header)
            return 2
        length, w, h, fmt, grab_ms = map(int, m.groups())
        jpg = buf[nl + 1:]
        while len(jpg) < length and time.time() < deadline + 5:
            jpg += s.read(length - len(jpg) + 1024)
        if len(jpg) < length:
            print(f"ERRO: recebeu {len(jpg)} de {length} bytes")
            return 2
        jpg = jpg[:length]
        with open(a.out, "wb") as f:
            f.write(jpg)
        print(f"OK {a.out}: {length} bytes, {w}x{h}, fmt={fmt}, captura {grab_ms} ms, inicio JPEG={jpg[:2].hex()} fim={jpg[-2:].hex()}")
        return 0
    finally:
        s.close()


if __name__ == "__main__":
    sys.exit(main())
