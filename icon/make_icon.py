"""Draws the ArcadeGuns icon: a light-gun sight over a red target, on a night-blue card.

    python icon/make_icon.py

Writes ArcadeGuns-icon-1024.png and ArcadeGuns.ico (16-256 px) beside this file. Needs only pygame-ce."""
import io
import struct
from pathlib import Path

import pygame

HERE = Path(__file__).resolve().parent
N = 2048
C = N // 2
NIGHT, EDGE, WHITE, RED = (14, 17, 30), (64, 74, 104), (240, 243, 250), (240, 62, 44)


def draw() -> pygame.Surface:
    s = pygame.Surface((N, N), pygame.SRCALPHA)
    pygame.draw.rect(s, EDGE, (40, 40, N - 80, N - 80), border_radius=420)
    pygame.draw.rect(s, NIGHT, (68, 68, N - 136, N - 136), border_radius=396)
    for r, color in ((610, RED), (440, NIGHT), (330, WHITE), (210, RED)):
        pygame.draw.circle(s, color, (C, C), r)
    for a, b in ((190, 620), (N - 620, N - 190)):  # the sight's four arms, with a dark rim where they cross the rings
        for grow, color in ((26, NIGHT), (0, WHITE)):
            w = 92 + 2 * grow
            pygame.draw.rect(s, color, (C - w // 2, a - grow, w, b - a + 2 * grow), border_radius=24)
            pygame.draw.rect(s, color, (a - grow, C - w // 2, b - a + 2 * grow, w), border_radius=24)
    pygame.draw.circle(s, WHITE, (C, C), 62)
    return s


def png(s: pygame.Surface) -> bytes:
    f = io.BytesIO()
    pygame.image.save(s, f, "x.png")
    return f.getvalue()


big = draw()
(HERE / "ArcadeGuns-icon-1024.png").write_bytes(png(pygame.transform.smoothscale(big, (1024, 1024))))
sizes = (16, 24, 32, 48, 64, 128, 256)
pics = [png(pygame.transform.smoothscale(big, (n, n))) for n in sizes]
out, at = struct.pack("<HHH", 0, 1, len(sizes)), 6 + 16 * len(sizes)
for n, data in zip(sizes, pics):
    out += struct.pack("<BBBBHHII", n % 256, n % 256, 0, 0, 1, 32, len(data), at)
    at += len(data)
(HERE / "ArcadeGuns.ico").write_bytes(out + b"".join(pics))
